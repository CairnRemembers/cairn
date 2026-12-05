"""Controlled review startup. Only a bounded SQLite reader exists in this process."""
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import threading

from public_view import View
from snapshot_read import Reader


def plain(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected an absolute local path")
    for part in (path, *path.parents):
        st = part.lstat()
        if part.is_symlink() or getattr(st, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked review source")
    return path


def config_bytes(path):
    with plain(path).open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("configuration exceeds limit")
    return raw


def display(field):
    if field["type"] == "blob":
        return "Binary content"
    if field["state"] != "COMPLETE":
        return "Longer than display limit"
    return "" if field["value"] is None else str(field["value"])


def delivery_cells(view, rows):
    result = []
    reader = view.reader
    limit = reader.limits.field_bytes
    with reader.transaction(view.token):
        for row in rows:
            fields = row["fields"]
            cells = [display(fields[col]) for col in ("message_id", "recipient", "state")]
            details = ["", ""]
            if cells[2] in {"SAVED", "INTERRUPTED", "DELIVERY_UNKNOWN"}:
                mid = fields["message_id"].get("value")
                record = reader.c.execute(
                    "SELECT typeof(created),substr(CAST(created AS BLOB),1,?),"
                    "typeof(body),substr(CAST(body AS BLOB),1,?) FROM messages WHERE id=? LIMIT 2",
                    (limit+1, limit+1, mid)).fetchall()
                if len(record) != 1:
                    details = ["", "Original message unavailable"]
                else:
                    details = []
                    for kind, raw in zip(record[0][::2], record[0][1::2]):
                        if kind == "blob":
                            details.append("Binary content")
                        elif raw and len(raw) > limit:
                            details.append("Longer than display limit")
                        else:
                            details.append((raw or b"").decode("utf-8"))
            result.append("<tr><td>" + "</td><td>".join(escape(c) for c in cells + details) + "</td></tr>")
    return result


class Outbox:
    def __init__(self, config, revision):
        self.config = config
        raw = config_bytes(config)
        if hashlib.sha256(raw).hexdigest() != revision:
            raise ValueError("review configuration changed")
        self.revision = revision
        cfg = json.loads(raw)
        root = config.parent / "messaging-state"
        if cfg.get("schema") != "ade-local-messaging/1" or Path(cfg["store_directory"]) != root:
            raise ValueError("review outbox binding mismatch")
        self.db = plain(root / "messages.sqlite3")
        st = self.db.stat()
        self.identity = (st.st_dev, st.st_ino)
        self.views = {}

    def verify(self):
        st = plain(self.db).stat()
        if (st.st_dev, st.st_ino) != self.identity or hashlib.sha256(config_bytes(self.config)).hexdigest() != self.revision:
            raise ValueError("review binding changed")

    def expire(self):
        for key, view in list(self.views.items()):
            if time.monotonic() >= view.deadline:
                self.views.pop(key).close()

    def page(self, key):
        self.expire()
        self.verify()
        if key:
            view = self.views.pop(key, None)
            if view is None:
                raise ValueError("review expired")
        else:
            if len(self.views) >= 4:
                raise ValueError("review limit reached")
            view = View(Reader.open(self.db), self.revision)
        try:
            page = view.page("deliveries", generation=view.generation, current_revision=self.revision)
            self.verify()
            if page["state"] != "PAGE":
                raise ValueError("queue changed or exceeded the read budget")
            values = delivery_cells(view, page["rows"])
            self.verify()
            token = secrets.token_urlsafe(24) if page["has_more"] else ""
            more = f'<p><a href="/next/{token}">Next deliveries</a></p>' if token else ""
            html = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>ADE outbox</title>'
                    '<link rel="stylesheet" href="/release.css"><main><h1>Saved outbox</h1>'
                    '<p>Dispatch is off.</p><table><thead><tr><th>Message</th><th>Recipient</th>'
                    '<th>Delivery state</th><th>Created</th><th>Message preview</th></tr></thead><tbody>' + "".join(values) + '</tbody></table>'
                    + ('' if values else '<p>No saved deliveries.</p>') + more
                    + '<p><a href="/">Refresh outbox</a></p></main></html>').encode()
            if len(html) > view.reader.limits.response_bytes:
                raise ValueError("outbox response exceeds limit")
            if token:
                self.views[token] = view
                view = None
            return html
        finally:
            if view is not None:
                view.close()

    def close(self):
        for view in self.views.values():
            view.close()
        self.views.clear()


class Handler(BaseHTTPRequestHandler):
    timeout = 2
    def do_GET(self):
        hosts = [f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost")]
        host = self.headers.get("Host")
        if (self.headers.get_all("Host") != [host] or host not in hosts or
                self.headers.get_all("Origin", []) not in ([], ["http://" + host])):
            self.send_error(403)
            return
        if self.path == "/release.css":
            try:
                self.server.review.verify()
            except (OSError, ValueError):
                self.send_error(409, "Review binding changed")
                return
            data, mime = self.server.css, "text/css"
        else:
            next_page = re.fullmatch(r"/next/([A-Za-z0-9_-]{32})", self.path)
            if self.path != "/" and not next_page:
                self.send_error(404)
                return
            try:
                data = self.server.review.page(next_page[1] if next_page else None)
            except (OSError, ValueError, sqlite3.Error):
                self.send_error(409, "Review unavailable. Refresh the outbox.")
                return
            mime = "text/html; charset=utf-8"
        self.send_response(200)
        if hasattr(self.server, "instance"):
            self.send_header("X-ADE-Review-Instance", self.server.instance)
        for k, v in {"Content-Type": mime, "Content-Length": str(len(data)), "Cache-Control": "no-store",
                     "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff",
                     "Content-Security-Policy":self.server.csp}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ReviewServer(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def service_actions(self):
        self.review.expire()


def run(config, revision, port, csp, *, controlled=False):
    def startup(operation, reason):
        try:
            return operation()
        except (OSError, ValueError, KeyError, TypeError):
            if controlled:
                print(json.dumps({"startup_error": reason}), flush=True)
            raise

    review = startup(lambda: Outbox(Path(config), revision), "outbox_binding_unavailable")
    try:
        css = startup(Path(__file__).with_name("release.css").read_bytes, "stylesheet_unavailable")
        with startup(lambda: ReviewServer(("127.0.0.1", port), Handler), "listener_unavailable") as server:
            server.review, server.css, server.csp = review, css, csp
            ready = {"url": f"http://127.0.0.1:{server.server_port}/", "dispatch": False,
                     "release_css_sha256": hashlib.sha256(css).hexdigest()}
            if controlled:
                server.instance = secrets.token_hex(32)
                ready.update(pid=os.getpid(), instance=server.instance, revision=revision)
                # Bounds even a blocked socket request after the launcher exits.
                timer = threading.Timer(1800, os._exit, args=(0,))
                timer.daemon = True
                timer.start()
            print(json.dumps(ready), flush=True)
            server.serve_forever()
    finally:
        review.close()
