"""Bounded read-only native capture evidence for orient and doctor."""
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from . import codex_event_diag

WINDOW = timedelta(hours=24)
TAIL_BYTES = 512 * 1024


def diagnostics(path, now):
    """Count complete retained records. Gaps and incomplete calls remain visible."""
    totals = {"failure": 0, "partial": 0, "excluded": 0, "unreviewed_redactor": 0, "post_tool_oversized": 0, "diagnostic_skipped": 0}
    active = set()
    start = now - WINDOW
    spans = False
    ordered = True
    previous = None
    deadline = time.monotonic() + 0.3
    raw = codex_event_diag.retained(path)
    for line in raw.splitlines(keepends=True):
        if time.monotonic() > deadline:
            ordered = False
            break
        try:
            if not line.endswith(b"\n"):
                raise ValueError
            row = json.loads(line)
            if row.get("source") != "codex-event-v1":
                continue
            stamp = datetime.fromisoformat(row["ts"])
            if stamp > now or (previous and stamp < previous):
                ordered = False
            previous = stamp
            if stamp <= start:
                spans = True
            if not start <= stamp <= now:
                continue
            outcome, ident = row["outcome"], row.get("invocation")
            if outcome == "started" and isinstance(ident, str):
                if ident in active:
                    ordered = False
                active.add(ident)
            elif outcome in ("ok", "partial", "failure", "excluded", "skipped"):
                if ident:
                    active.discard(ident)
                if outcome in totals:
                    totals[outcome] += 1
                if outcome == "skipped":
                    totals["post_tool_oversized" if row.get("reason") == "post_tool_oversized" else "diagnostic_skipped"] += 1
                if row.get("reason")=="unreviewed_redactor":
                    totals["unreviewed_redactor"] += 1
            else:
                ordered = False
        except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
            ordered = False
    return totals, len(active), spans and ordered


def summary(home=None):
    home = Path(home) if home else Path.home()/".cairn"
    parts = ["Codex native capture"]
    worker_owns = (home/"CODEX_CAPTURE_WORKER").is_file()
    if worker_owns:
        parts.append("event hook NOT ENABLED — worker owns capture")
    latest_hook = latest_binding = None
    known = False
    try:
        path = (home/"cairn.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(path, uri=True, timeout=0.15)) as db:
            deadline = time.monotonic() + 0.45
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('codex_hook_writes','turn_bindings','nodes')")}
            if "codex_hook_writes" in tables:
                latest_hook = db.execute("""SELECT w.native_id,w.written FROM codex_hook_writes w
                    JOIN nodes n ON n.id=w.node_id AND n.session=w.session AND n.status='active'
                    WHERE EXISTS(SELECT 1 FROM json_each(n.tags) WHERE value='writer:codex-hook')
                    ORDER BY w.written DESC,w.node_id DESC LIMIT 1""").fetchone()
            if "turn_bindings" in tables:
                # A protected worker can bind an existing row. bound_at is evidence
                # of binding, never exclusive proof of the original node writer.
                latest_binding = db.execute("""SELECT b.msg_id,b.bound_at FROM turn_bindings b
                    JOIN nodes n ON n.id=b.node_id AND n.session=b.session AND n.status='active'
                    WHERE b.id_namespace='codex_item'
                    ORDER BY b.bound_at DESC,b.node_id DESC LIMIT 1""").fetchone()
            known = "nodes" in tables and "turn_bindings" in tables
    except (sqlite3.Error, OSError, ValueError):
        pass
    if latest_hook:
        parts.append(f"last evidenced hook write {latest_hook[0]} at {latest_hook[1]}")
    else:
        parts.append("no verified hook write in available receipts")
    if latest_binding:
        parts.append(f"latest native binding {latest_binding[0]} at {latest_binding[1]}")
        if not latest_hook or latest_binding[0] != latest_hook[0]:
            parts.append("binding alone leaves writer UNKNOWN")
    if not known:
        parts.append("binding inventory UNKNOWN")
    observed_ok = False
    try:
        totals, open_calls, spans = diagnostics(home/codex_event_diag.NAME, datetime.now(timezone.utc))
        parts.append(f"retained 24h evidence: at least {totals['failure']} failures and "
                     f"{totals['partial']} partials, {open_calls} starts without observed finish")
        parts.append("exact totals UNKNOWN (rotation, absent hooks or diagnostic loss)")
        parts.append(f"excluded child sessions (events): {totals['excluded']}")
        parts.append(f"oversized PostToolUse diagnostics skipped: {totals['post_tool_oversized']}; "
                     f"other diagnostic skips: {totals['diagnostic_skipped']}")
        if not spans:
            parts.append("less than 24h of usable evidence or discontinuous log")
        if totals["unreviewed_redactor"]:
            parts.append("unreviewed_redactor")
        observed_ok = spans and not open_calls and not (totals["failure"] or totals["partial"])
    except (OSError, ValueError):
        parts.append("24h failure and partial counts UNKNOWN")
    healthy=bool(known and latest_hook and observed_ok and not worker_owns)
    return healthy, ("" if healthy or worker_owns else "WARNING: ")+" · ".join(parts)
