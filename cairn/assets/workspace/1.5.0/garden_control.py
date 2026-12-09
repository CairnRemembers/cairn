"""Garden-side Windows process containment for Everyday ADE.

Importing this module has no launch, recovery, vault or filesystem effect.
Controller owns the explicit-click protocol. Its trusted installed backend
must supply setup admission, the process owner lock and durable lifecycle.
There is deliberately no default backend, CLI launch or automatic recovery.
"""
from pathlib import Path
import subprocess
import threading
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import time
import uuid
import asyncio
import io
from email.message import Message
from types import SimpleNamespace
from urllib.parse import urlsplit

platform_api = globals().get('_ADE_PLATFORM')


class ControlRefused(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class PrelaunchOwnerRefused(ControlRefused):
    """Only the backend's ParentOwner acquisition may raise this refusal."""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def public_held(exc):
    """Closed reason mapping: never publish arbitrary exception text or paths."""
    generic = 'The workspace needs attention; no automatic restart was attempted.'
    unsupported = 'This ADE release supports Windows only; Mac/Linux support is pending.'
    if type(exc) is ValueError and exc.args == (unsupported,):
        return unsupported
    owner_busy = 'Another workspace dashboard already owns this setup.'
    if (type(exc) is ValueError or type(exc).__name__ in ('Held', 'OwnerLeaseRefused')) and exc.args == (owner_busy,):
        return owner_busy + ' Exit the other Garden dashboard before starting here; closing a browser tab is not enough.'
    if type(exc).__name__ not in {'AdoptionHeld', 'InspectionHeld', 'Held'}:
        return generic
    if len(exc.args) != 1 or type(exc.args[0]) is not str:
        return generic
    reasons = {
        'operator_binding_incomplete': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_binding_shape': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_protected_inventory_required': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_native_binding_changed': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_cwd_changed': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_transcript_path_changed': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_inbox_changed': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_account_changed': 'The Claude operator setup is incomplete or does not match this chat. Have the setup reviewed before Start.',
        'operator_is_protected_seat': 'That chat is protected and cannot be the Claude operator. Have the dedicated operator selection reviewed before Start.',
        'operator_title_or_archive_changed': "The Claude operator chat's name or archive status couldn't be confirmed. Check that it has the approved name and isn't archived, then Review Start again.",
        'operator_not_detached': "The Claude operator chat isn't confirmed as detached. Check its detach state in the Claude app, then Review Start again.",
        'operator_not_activated': 'The Claude operator chat has no verified completed reply. Send it one message in the Claude app, wait for the reply, then Review Start again.',
        'operator_record_changed_while_reading': "The Claude operator chat's details changed while it was being checked. Review Start again.",
        'Native source exceeds byte bound.': "A chat's retained history exceeds ADE's 32 MiB inspection limit. Have the chat setup reviewed before Start; replacing a chat needs separate approval.",
        'Native record count exceeds bound.': "A chat's retained history exceeds ADE's 100,000-record inspection limit. Have the chat setup reviewed before Start; replacing a chat needs separate approval.",
        'Claude transcript reached the 32 MiB retention limit.': "A Claude chat's retained history exceeds ADE's 32 MiB inspection limit. Have the chat setup reviewed before Start; replacing a chat needs separate approval.",
        'ADOPTION_REQUIRED': 'The retained history needs an approved upgrade receipt. Complete the reviewed store adoption and approve the new setup before Start.',
        'ADOPTION_MISSING': 'An approved upgrade receipt or reader is missing. Restore the reviewed files and review the setup before Start.',
        'ADOPTION_INVALID': 'The store upgrade receipt does not match this setup. Have the receipt and setup reviewed before Start.',
        'The message store belongs to a different configuration.': 'The retained history needs an approved upgrade receipt. Complete the reviewed store adoption and approve the new setup before Start.',
        'This setup has not been approved or has been revoked.': 'This setup needs approval. Complete a fresh setup review before Start.',
        'The store adoption input changed; restart and review approval.': 'The store adoption selection changed. Review the new setup and restart the dashboard after approval.',
        'The store adoption input changed.': 'The store adoption selection changed. Review the new setup and restart the dashboard after approval.',
        'The reviewer setup input changed; restart and review approval.': 'The approval chat selection changed. Review the new setup and restart the dashboard after approval.',
        'The message store schema changed or is incomplete.': 'The retained message store needs a schema review. Stop and have it inspected before Start.',
        'This message store has no matching boot history.': 'The retained message store has no matching start history. Have the retained records reviewed before Start.',
        'Another workspace owns the message store.': 'Another workspace owns this history. Stop that workspace before reviewing Start again.',
        'The queue or setup changed; review it again.': 'The queue or setup changed. Review Start again.',
        'The queue changed; review it again.': 'The queue changed. Review Start again.',
        'The capture writer, redactor or reply reader binding changed.': 'A capture or reply-reader binding changed. Review the installed package and new setup before Start.'}
    return reasons.get(exc.args[0], generic)


def revision(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def strict_object(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ControlRefused("Duplicate request field.", 400)
            result[key] = value
        return result
    def constant(_):
        raise ControlRefused("Invalid request number.", 400)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ControlRefused("Invalid JSON request.", 400) from exc
    if type(value) is not dict:
        raise ControlRefused("A JSON object is required.", 400)
    return value


class RequestBoundary:
    """Shared Garden/ADE transport rules; no route itself grants effects.

    Reads allow an absent Origin for top-level navigation. Writes require one
    exact Origin and one CSRF header. Reject ambiguous framing before reading
    a body. Callers close refused connections, including pipelined leftovers.
    """
    def __init__(self, origin, csrf, *, header="X-ADE-CSRF", max_bytes=32768):
        if not isinstance(origin, str) or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", origin):
            raise ValueError("Exact loopback origin required")
        port = int(origin.rsplit(":", 1)[1])
        if not 1 <= port <= 65535 or origin != "http://127.0.0.1:" + str(port):
            raise ValueError("Canonical loopback port required")
        if not isinstance(csrf, str) or len(csrf) < 32:
            raise ValueError("Per-process CSRF secret required")
        if type(max_bytes) is not int or not 1 <= max_bytes <= 327680:
            raise ValueError("Invalid request size limit")
        self.origin, self.host, self.csrf = origin, origin[7:], csrf
        self.header, self.max_bytes = header, max_bytes

    @staticmethod
    def single(headers, name, required=False):
        values = headers.get_all(name, [])
        if len(values) > 1 or (required and len(values) != 1):
            raise ControlRefused("Ambiguous or missing request header.", 403)
        return values[0] if values else None

    def check(self, handler, *, write, frame_document=False, image_message=False):
        # Only the trusted admitted M2B send route may select this larger body.
        if image_message and (not write or handler.command!='POST' or handler.path!='/api/messages/send'):
            raise ControlRefused('Image bodies require the admitted message route.',403)
        limit=14*1024*1024+32768 if image_message else self.max_bytes
        try:
            peer = ipaddress.ip_address(handler.client_address[0])
        except ValueError as exc:
            raise ControlRefused("Loopback requests only.", 403) from exc
        if str(peer) != "127.0.0.1":
            raise ControlRefused("Loopback requests only.", 403)
        h = handler.headers
        if self.single(h, "Host", True) != self.host:
            raise ControlRefused("The local host does not match.", 403)
        origin = self.single(h, "Origin", write)
        if origin is not None and origin != self.origin:
            raise ControlRefused("Same-origin requests only.", 403)
        site = self.single(h, "Sec-Fetch-Site")
        # Only the trusted everyday static-route allowlist can opt into framing.
        # APIs and POSTs keep their original same-origin boundary.
        frame = (frame_document is True and not write and handler.command == 'GET'
                 and site == 'same-site' and self.single(h, 'Sec-Fetch-Dest') == 'iframe'
                 and self.single(h, 'Sec-Fetch-Mode') == 'navigate')
        if not frame and site not in ((None, "same-origin") if write else (None, "none", "same-origin")):
            raise ControlRefused("Same-origin requests only.", 403)
        for name in ("Transfer-Encoding", "Content-Encoding", "Expect"):
            if h.get_all(name, []):
                raise ControlRefused("Unsupported request framing.", 400)
        size = self.single(h, "Content-Length", write)
        if not write:
            if size not in (None, "0"):
                raise ControlRefused("A read request cannot contain a body.", 400)
            return 0
        token = self.single(h, self.header, True)
        if not hmac.compare_digest(token.encode("utf-8"), self.csrf.encode("utf-8")):
            raise ControlRefused("Refresh the dashboard before trying again.", 403)
        if self.single(h, "Content-Type", True) != "application/json":
            raise ControlRefused("JSON content type required.", 415)
        if not isinstance(size, str) or not re.fullmatch(r"[1-9][0-9]{0,7}" if image_message else r"[1-9][0-9]{0,5}", size):
            raise ControlRefused("Invalid request length.", 400)
        size = int(size)
        if size > limit:
            raise ControlRefused("Request exceeds its size limit.", 413)
        return size

    def body(self, handler):
        size = self.check(handler, write=True)
        handler.connection.settimeout(5)
        try:
            raw = handler.rfile.read(size)
        except (TimeoutError, OSError) as exc:
            raise ControlRefused("Request body was not received.", 408) from exc
        if len(raw) != size:
            raise ControlRefused("Incomplete request body.", 400)
        return strict_object(raw)


def quick_start(value, *, stopped=True):
    """Fail closed over server evidence; missing native state is not idle."""
    if value.get('mode') == 'everyday':
        eligible = stopped and value.get('state') == 'INSPECTED' and value.get('everyday_ready') is True
        return {'eligible': eligible, 'reasons': [] if eligible else ['Review Everyday setup before Start.']}
    reasons = []
    checks = value.get('quick_start_checks') or {}
    previous = value.get('previous') or {}
    history = value.get('boot_index') or {}
    if not stopped or value.get('mode') == 'practice':
        reasons.append('Workspace is not normally stopped.')
    if value.get('state') != 'INSPECTED':
        reasons.append('Workspace needs inspection.')
    if (previous.get('state') != 'CLEAN' or not history.get('tip')
            or previous.get('boot') != history.get('tip')
            or history.get('previous') != previous):
        reasons.append('A unique clean shutdown is not verified.')
    for key, reason in (
            ('pins_current', 'Setup or approval needs review.'),
            ('previous_matches', 'Previous start belongs to a different setup or approval.'),
            ('no_child', 'Child process state needs review.'),
            ('no_transfer', 'Seat transfer state needs review.')):
        if checks.get(key) is not True:
            reasons.append(reason)
    if type(value.get('queue_count')) is not int or value['queue_count'] != 0:
        reasons.append('Messages need attention.')
    if type(value.get('capture_backlog')) is not int or value['capture_backlog'] != 0:
        reasons.append('Capture needs attention.')
    if any(value.get(k) for k in ('queued', 'actions', 'pause', 'pause_by_recipient', 'native_evidence')):
        reasons.append('Recovery or delivery needs attention.')
    targets, native = value.get('targets'), checks.get('native_idle')
    if (not isinstance(targets, dict) or not targets or not isinstance(native, dict)
            or set(native) != set(targets)
            or any(not isinstance(native[k], dict) or native[k].get('identity') != targets[k]
                   or native[k].get('known') is not True or native[k].get('state') != 'IDLE'
                   or type(native[k].get('queued')) is not int or native[k]['queued'] != 0
                   for k in targets)):
        reasons.append('Native chat activity or queue state is unknown or busy.')
    return {'eligible': not reasons, 'reasons': reasons}


def one_click(value):
    """Compatibility display alias; confirmation enforces the same predicate."""
    return quick_start(value)['eligible']


class Controller:
    """One dashboard generation, one explicit preview and one owned child.

    backend is internal code loaded from the sealed installation, never an
    HTTP/JSON object. Its owner() context locks across processes and creates no
    outbox during preview. preview() is read-only and returns a stable digest;
    native source tail growth is evidence in that digest, not an implicit yes.
    start() must reserve and recheck before its contained launch. recover() is
    recovery-only and must never create Messaging or dispatch. stop() must use
    the supplied single deadline, close the listener/workers, prove child exit
    through the original process handle and fsync the terminal receipt.

    This coordinator is NOT an implementation of that backend contract. Until
    an installed backend is provided the Garden integration must stay disabled.
    """
    def __init__(self, backend, origin, *, clock=time.monotonic, everyday_setup=None):
        required = ("owner", "preview", "guard", "start", "recover", "status", "stop")
        if backend is None or any(not callable(getattr(backend, name, None)) for name in required):
            raise ValueError("A complete trusted controller backend is required")
        self.backend, self.clock = backend, clock
        self.generation = uuid.uuid4().hex
        self.csrf = secrets.token_urlsafe(32)
        self.boundary = RequestBoundary(origin, self.csrf, max_bytes=4096)
        self.setup_boundary = RequestBoundary(origin, self.csrf, header='X-Cairn-CSRF', max_bytes=65536)
        self.everyday_setup = (everyday_setup if everyday_setup is not None
                               else getattr(backend, 'everyday_setup', None))
        self.lock = threading.RLock()
        self.ticket = None
        self.phase = "STOPPED"
        self.stopping = False
        self.boot = None
        self.accepted_nonce = None
        self.last_stop = None
        self.stop_deadline = None
        self.stop_done = threading.Event()

    def _now(self):
        value = self.clock()
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ControlRefused("The dashboard clock is unavailable.")
        return value

    def _preview(self):
        self.backend.guard()
        value = self.backend.preview(self.generation)
        self.backend.guard()
        if (type(value) is not dict or value.get("dashboard_generation") != self.generation
                or not re.fullmatch(r"[0-9a-f]{64}", value.get("revision", ""))
                or value.get("state") not in ("FIRST_RUN", "INSPECTED", "RECOVERY_REQUIRED")):
            raise ControlRefused("The Start preview is unavailable.")
        # Clone to detach caller data, and cap the view before serving it.
        raw = canonical(value)
        if len(raw) > 65536:
            raise ControlRefused("The Start preview exceeds its display limit.")
        return json.loads(raw)

    def _offer(self, value):
        nonce = secrets.token_urlsafe(32)
        self.ticket = (nonce, revision(value), self._now())
        quick = quick_start(value, stopped=self.phase == 'STOPPED' and not self.stopping)
        return {"state": "PREVIEW", "preview": value, "nonce": nonce,
                "one_click": quick['eligible'], "quick_start": quick,
                "generation": self.generation, "expires_in_seconds": 120,
                "confirmation": "Recover local transaction and review again"
                if value["state"] == "RECOVERY_REQUIRED" else "Start workspace"}

    def preview(self):
        with self.lock:
            if self.stopping:
                raise ControlRefused("The dashboard is stopping.")
            if self.phase not in ("STOPPED", "UNCLEAN"):
                return self.status()
            with self.backend.owner():
                return self._offer(self._preview())

    def confirm(self, payload):
        if (type(payload) is not dict or set(payload) not in ({"generation", "nonce"}, {"generation", "nonce", "intent"})
                or not all(type(v) is str for v in payload.values())
                or payload.get('intent', 'reviewed') not in ('quick', 'reviewed')):
            raise ControlRefused("Review Start before confirming.", 400)
        with self.lock:
            if self.stopping:
                raise ControlRefused("The dashboard is stopping.")
            nonce = payload["nonce"]
            if payload["generation"] != self.generation:
                raise ControlRefused("This dashboard changed; review Start again.")
            if self.accepted_nonce == nonce and self.phase in ("STARTING", "RUNNING"):
                return self.status()  # duplicate HTTP completion, never relaunch
            if self.phase not in ("STOPPED", "UNCLEAN"):
                raise ControlRefused("Another workspace is already running.")
            ticket, self.ticket = self.ticket, None
            if ticket is None or not hmac.compare_digest(nonce, ticket[0]):
                raise ControlRefused("Review Start again before confirming.")
            elapsed = self._now() - ticket[2]
            if not 0 <= elapsed <= 120:
                raise ControlRefused("The Start preview expired; review it again.")
            with self.backend.owner():
                value = self._preview()
                if revision(value) != ticket[1]:
                    return {**self._offer(value), "state": "REVIEW_AGAIN",
                            "error": "The queue or setup changed; review it again."}
                if payload.get('intent') == 'quick' and not quick_start(
                        value, stopped=self.phase == 'STOPPED' and not self.stopping)['eligible']:
                    return {**self._offer(value), 'state': 'REVIEW_AGAIN',
                            'error': 'Quick Start needs review. Nothing was started or recovered.'}
                self.backend.guard()
                try:
                    if value["state"] == "RECOVERY_REQUIRED":
                        self.phase = "RECOVERING"
                        self.backend.recover(value)
                        self.phase = "STOPPED"
                        # Recovery never consumes the fresh execution click.
                        return {**self._offer(self._preview()), "state": "REVIEW_AGAIN",
                                "detail": "Local recovery finished. Review the fresh preview before Start."}
                    self.phase = "STARTING"
                    self.stop_deadline = None
                    self.stop_done.clear()
                    self.boot = self.backend.start(value)
                    if not isinstance(self.boot, str) or not re.fullmatch(r"[0-9a-f]{32}", self.boot):
                        raise ControlRefused("The workspace start could not be verified.")
                    self.accepted_nonce = nonce
                except BaseException as exc:
                    self.phase = "STOPPED" if isinstance(exc, PrelaunchOwnerRefused) else "UNCLEAN"
                    # The backend owns containment cleanup even if start raised.
                    raise
            return self.status()

    def status(self):
        with self.lock:
            child = self.backend.status()  # read-only; must never recover/start
            if type(child) is not dict:
                raise ControlRefused("The workspace status is unavailable.")
            if self.phase in ("STARTING", "RUNNING"):
                if child.get("boot") != self.boot:
                    self.phase = "UNCLEAN"
                elif child.get("state") == "RUNNING":
                    self.phase = "RUNNING"
                elif child.get("state") in ("EXITED", "UNCLEAN", "STOPPED"):
                    self.phase = "UNCLEAN"  # no auto restart and no clean inference
            return {"schema": "ade-garden-control/1", "state": self.phase,
                    "generation": self.generation, "csrf": self.csrf,
                    "boot": self.boot, "dashboard_stopping": self.stopping,
                    "child": child, "last_stop": self.last_stop,
                    "detail": "Closing a browser tab does not stop ADE. Use Stop. "
                              "ADE also stops when the dashboard server process exits."}

    def stop(self, *, dashboard=False):
        # Include time waiting behind a serialized health read/grace. A Stop
        # cannot obtain a fresh forty seconds after that wait has elapsed.
        requested = self._now()
        with self.lock:
            self.stopping |= dashboard
            self.ticket = None
            if self.phase == "STOPPED":
                return self.status()
            if self.stop_deadline is not None:
                deadline = self.stop_deadline
                if not dashboard or self.stop_done.is_set():
                    return self.status()
                duplicate = True
            else:
                self.phase = "DRAINING"
                deadline = self.stop_deadline = requested + 40
                duplicate = False
        if duplicate:
            # Dashboard exit may join an existing Stop, without extending it.
            self.stop_done.wait(max(0, deadline - self._now()))
            return self.status()
        try:
            result = self.backend.stop(deadline)
            with self.lock:
                clean = (type(result) is dict and result.get("state") == "CLEAN"
                         and result.get("boot") == self.boot
                         and result.get("child_exited") is True
                         and result.get("listener_closed") is True
                         and result.get("workers_closed") is True
                         and re.fullmatch(r"[0-9a-f]{64}", result.get("receipt_sha256", ""))
                         and result.get("receipt_durable") is True
                         and re.fullmatch(r"[0-9a-f]{64}", result.get("commit_sha256", ""))
                         and self._now() <= deadline)
                self.last_stop = result
                self.phase = "STOPPED" if clean else "UNCLEAN"
        except BaseException:
            with self.lock:
                self.phase = "UNCLEAN"
            raise
        finally:
            with self.lock:
                self.accepted_nonce = None
                self.stop_done.set()
        return self.status()

    def handle(self, handler):
        """Garden adapter; return None only for paths outside this namespace.

        Return (status, JSON bytes); framework integration supplies no-store,
        nosniff and same-origin headers and closes connections on refusals.
        """
        parsed = urlsplit(handler.path)
        if not parsed.path.startswith("/api/ade/"):
            return None
        try:
            if parsed.query or parsed.fragment or parsed.netloc or parsed.scheme:
                raise ControlRefused("Invalid control route.", 400)
            if parsed.path in ('/api/ade/setup-status', '/api/ade/everyday-setup'):
                write = parsed.path.endswith('/everyday-setup')
                if handler.command != ('POST' if write else 'GET'):
                    raise ControlRefused('Method not supported.', 405)
                self.setup_boundary.check(handler, write=write)
                if self.everyday_setup is None:
                    raise ControlRefused('Everyday setup is not enabled by this runtime.', 503)
                try:
                    with self.lock:
                        if write:
                            if self.phase != 'STOPPED':
                                raise ControlRefused('Stop the workspace before changing setup.', 409)
                            result = self.everyday_setup.save(self.setup_boundary.body(handler), self.csrf)
                            self.ticket = None
                        else:
                            result = self.everyday_setup.status(self.csrf)
                    return 200, canonical(result)
                except ValueError as exc:
                    status = getattr(exc, 'status', 400)
                    raise ControlRefused(str(exc), status if status in (400, 403, 409, 413, 503) else 400) from exc
            if handler.command == "GET" and parsed.path == "/api/ade/status":
                self.boundary.check(handler, write=False)
                return 200, canonical(self.status())
            routes = {"/api/ade/preview", "/api/ade/start", "/api/ade/stop"}
            if handler.command != "POST" or parsed.path not in routes:
                raise ControlRefused("Control route is not enabled.", 405)
            payload = self.boundary.body(handler)
            if parsed.path == "/api/ade/start":
                value = self.confirm(payload)
                return (409 if value.get("state") == "REVIEW_AGAIN" else 200), canonical(value)
            if payload != {}:
                raise ControlRefused("Unexpected control fields.", 400)
            return 200, canonical(self.preview() if parsed.path.endswith("/preview") else self.stop())
        except ControlRefused as exc:
            handler.close_connection = True
            return exc.status, canonical({"error": str(exc), "state": "REFUSED"})
        except Exception as exc:
            handler.close_connection = True
            # Source exceptions can contain private paths or transcript text.
            return 503, canonical({"error": public_held(exc),
                                   "state": "UNCONFIRMED"})


class ASGIControl:
    """Bounded framework adapter; an already trusted Controller is mandatory.

    Registration and passive GET never launch/recover. Accepted explicit work
    continues if its browser disconnects; the single-use nonce prevents replay.
    Canceled HTTP tasks retain their slot until the controller call finishes.
    """
    def __init__(self, controller):
        if type(controller) is not Controller:
            raise ValueError('An exact trusted controller is required')
        self.controller=controller
        self.slots=threading.BoundedSemaphore(8)

    def handler(self, scope):
        if scope.get('type')!='http' or scope.get('scheme')!='http':
            raise ControlRefused('Only local HTTP controls are enabled.',403)
        path=scope.get('path','')
        raw=scope.get('raw_path',path.encode('ascii',errors='replace'))
        if raw!=path.encode('ascii',errors='replace') or scope.get('query_string',b''):
            raise ControlRefused('Invalid control route.',400)
        headers=Message()
        for key,value in scope.get('headers',[]):
            key,value=key.decode('latin1'),value.decode('latin1')
            if not re.fullmatch(r'[A-Za-z0-9-]+',key) or any(c in value for c in '\r\n\0'):
                raise ControlRefused('Invalid request header.',400)
            headers[key]=value
        return SimpleNamespace(command=scope.get('method'),path=path,headers=headers,
            client_address=scope.get('client') or ('',0),close_connection=False,
            connection=SimpleNamespace(settimeout=lambda seconds:None),rfile=io.BytesIO())

    async def _body(self, receive, expected):
        data=bytearray()
        while True:
            message=await receive()
            if message.get('type')!='http.request':
                raise ControlRefused('The request body was interrupted.',400)
            chunk=message.get('body',b'')
            if not isinstance(chunk,bytes) or len(data)+len(chunk)>expected:
                raise ControlRefused('The request length changed.',400)
            data.extend(chunk)
            if not message.get('more_body',False):break
        if len(data)!=expected:raise ControlRefused('Incomplete request body.',400)
        return bytes(data)

    async def respond(self,send,status,body):
        await send({'type':'http.response.start','status':status,'headers':[
            (b'content-type',b'application/json; charset=utf-8'),
            (b'content-length',str(len(body)).encode()),(b'cache-control',b'no-store'),
            (b'x-content-type-options',b'nosniff'),(b'referrer-policy',b'no-referrer')]})
        await send({'type':'http.response.body','body':body})

    async def __call__(self,scope,receive,send):
        if not self.slots.acquire(blocking=False):
            await self.respond(send,503,canonical({'state':'BUSY','error':'Workspace controls are busy.'}))
            return
        task=None
        try:
            try:
                handler=self.handler(scope)
                if not (handler.command=='GET' and handler.path in ('/api/ade/status','/api/ade/setup-status')
                        or handler.command=='POST' and handler.path in ('/api/ade/preview','/api/ade/start','/api/ade/stop','/api/ade/everyday-setup')):
                    raise ControlRefused('Control route is not enabled.',405)
                boundary = (self.controller.setup_boundary if handler.path in
                    ('/api/ade/setup-status', '/api/ade/everyday-setup') else self.controller.boundary)
                size=boundary.check(handler,write=handler.command=='POST')
                if size:
                    raw=await asyncio.wait_for(self._body(receive,size),timeout=5)
                    handler.rfile=io.BytesIO(raw)
                task=asyncio.create_task(asyncio.to_thread(self.controller.handle,handler))
                result=await asyncio.shield(task)
                if result is None:raise ControlRefused('Control route is not enabled.',404)
                status,body=result
            except ControlRefused as exc:
                status,body=exc.status,canonical({'state':'REFUSED','error':str(exc)})
            except TimeoutError:
                status,body=408,canonical({'state':'REFUSED','error':'Request body was not received.'})
            except Exception:
                status,body=503,canonical({'state':'UNCONFIRMED','error':'Workspace controls need attention.'})
            await self.respond(send,status,body)
        finally:
            if task is None or task.done():self.slots.release()
            else:
                def completed(future):
                    try:future.exception()
                    finally:self.slots.release()
                task.add_done_callback(completed)

    async def shutdown(self):
        # Framework lifespan must await this hook before exiting the process.
        # The Controller supplies its original single40s deadline.
        try:
            return await asyncio.to_thread(self.controller.stop,dashboard=True)
        finally:
            close=getattr(self.controller.backend,'close_owner',None)
            if callable(close):
                # Zero-wait cleanup of a retained handle; never a new drain budget.
                await asyncio.to_thread(close)

    def mount(self, app):
        # Starlette/FastAPI accepts an ASGI callable instance as the endpoint.
        # No framework import, startup callback, default backend or implicit Start.
        from contextlib import asynccontextmanager
        router=getattr(app,'router',None)
        previous=getattr(router,'lifespan_context',None)
        if not callable(previous) or not callable(getattr(app,'add_route',None)):
            raise ValueError('The dashboard lifespan interface is unavailable.')
        @asynccontextmanager
        async def lifespan(application):
            async with previous(application) as state:
                try:
                    yield state
                finally:
                    await self.shutdown()
        app.add_route('/api/ade/{path:path}',self,
                      methods=['GET','POST','PUT','DELETE','PATCH','OPTIONS','HEAD'])
        # Preserve the dashboard's existing startup/shutdown context. ADE drains
        # inside it before the server's other resources are released.
        router.lifespan_context=lifespan
        return self


def ContainedProcess(*args, **kwargs):
    if platform_api is None:
        raise ValueError('The verified platform bootstrap is required.')
    return platform_api.ContainedProcess(*args, **kwargs)


def installed_backend(app_root,manifest_sha256,entry_sha256,freeze_sha256,*,practice=False):
    """Only the installed Garden pin calls this; no public path/mode parameter.

    Verify entry bytes before executing its bootstrap. A failure is caught by
    Garden's fail-soft integration; importing this module never calls it.
    """
    import os
    import stat
    import types
    root=Path(app_root)
    if (root!=Path(__file__).resolve().parent
            or not re.fullmatch('[0-9a-f]{64}',entry_sha256)):
        raise ControlRefused('The installed application binding changed.')
    path=root/'preview/everyday_entry.py'
    for p in (path,*path.parents):
        value=p.lstat()
        if stat.S_ISLNK(value.st_mode):
            raise ControlRefused('The installed application path changed.')
    with path.open('rb') as stream:
        before=os.fstat(stream.fileno()); raw=stream.read(262145); after=os.fstat(stream.fileno())
    key=lambda v:(v.st_dev,v.st_ino,v.st_size,v.st_mtime_ns)
    if (len(raw)>262144 or key(before)!=key(after) or key(after)!=key(path.stat())
            or hashlib.sha256(raw).hexdigest()!=entry_sha256):
        raise ControlRefused('The installed application entry changed.')
    module=types.ModuleType('_ade_installed_entry'); module.__file__=str(path)
    exec(compile(raw,str(path),'exec'),module.__dict__)
    seal=module.InstalledSeal(root,manifest_sha256,freeze_sha256)
    seal.platform.plain(path)
    if module.read_file(path)!=raw:
        raise ControlRefused('The installed application entry changed.')
    if seal.package['preview/everyday_entry.py']!=entry_sha256:
        raise ControlRefused('The installation and entry pins differ.')
    # A module-like view preserves the exact Controller/containment classes.
    control=types.SimpleNamespace(ContainedProcess=seal.platform.ContainedProcess,RequestBoundary=RequestBoundary)
    return module.InstalledBackend(seal,control,practice=practice)


def everyday_backend(directory, origin, **kwargs):
    """Default source/local mode; installed_backend remains the sealed path."""
    from preview.m2d_entry import bootstrap
    bootstrap()
    from m2d_entry import Backend
    return Backend(directory, origin, **kwargs)


if __name__ == '__main__':
    from preview.m2d_entry import main
    main()
