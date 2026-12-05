"""Private revision evidence. Content and native identifiers stay out of shape logs."""
import json
import os
import re
import sqlite3
import time

from .codex_native import Hold, MAX_BATCH, MAX_LINE, Position, anchor_at, parse, require, sha


ID_FIELDS = {"id", "session_id", "turn_id", "thread_id", "tool_use_id", "call_id",
             "item_id", "agent_id", "subagent_id", "parent_tool_use_id"}
ENVELOPE = ID_FIELDS | {"hook_event_name", "transcript_path", "cwd", "model",
                        "tool_name", "tool_input", "tool_response", "permission_mode",
                        "status", "error", "is_error", "isError", "timestamp"}
UUID_SHAPE = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


def lock_error(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return str(exc) in ("database is locked", "database table is locked", "database schema is locked")


def interrupt_error(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return code & 255 == sqlite3.SQLITE_INTERRUPT
    return str(exc) == "interrupted"


def remaining_timeout(db, deadline):
    remaining = deadline - time.monotonic()
    require(remaining > 0, "time_budget")
    db.execute("PRAGMA busy_timeout=" + str(min(50, max(0, int(remaining * 1000)))))


def transaction(db, deadline, action):
    """Retry only uncommitted lock failures; action revalidates on every attempt."""
    for attempt in range(8):
        remaining_timeout(db, deadline)
        require(not db.in_transaction, "unexpected_open_transaction")
        try:
            db.execute("BEGIN IMMEDIATE")
            result = action()
            remaining_timeout(db, deadline)
            db.commit()
            return result
        except BaseException as exc:
            if isinstance(exc, sqlite3.OperationalError) and interrupt_error(exc):
                # Cleanup must not itself be interrupted by the expired handler.
                db.set_progress_handler(None, 0)
            if db.in_transaction:
                db.rollback()
            if not isinstance(exc, sqlite3.OperationalError) or not lock_error(exc):
                raise
            if attempt == 7 or time.monotonic() >= deadline:
                raise
            time.sleep(min(.01 * (attempt + 1), max(0, deadline-time.monotonic())))



def id_shape(value):
    if not isinstance(value, str):
        return "non-string"
    for prefix in ("exec-", "call_", "msg_", "fc_", "ctc_", ""):
        if value.startswith(prefix):
            tail = value[len(prefix):]
            if re.fullmatch(UUID_SHAPE, tail):
                return prefix + "uuid"
            if prefix and re.fullmatch("[0-9a-fA-F]{12,128}", tail):
                return prefix + "hex"
    return "other-string"


def log_shape(db, payload):
    name = payload.get("tool_name")
    name = name.lower() if isinstance(name, str) else ""
    family = ("mcp" if name.startswith(("mcp__", "mcp.")) or name == "mcp_tool_call"
              else "command" if name in ("exec_command", "functions.exec_command", "shell",
                                         "shell_command", "command_execution", "commandexecution", "bash")
              else "other")
    # Tool inputs and responses can contain arbitrary user-controlled keys and values.
    # Only the top-level protocol envelope is in scope. Never traverse tool content.
    unknown = payload.keys() - ENVELOPE
    names = sorted(k for k in unknown if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", k))[:64]
    ids = ID_FIELDS.intersection(payload) | {k for k in names if k.endswith("_id")}
    shape = {"fields": sorted(ENVELOPE.intersection(payload)), "other_names": names,
             "withheld_name_count": len(unknown)-len(names),
             "ids": {k: id_shape(payload[k]) for k in sorted(ids)}}
    db.execute("INSERT OR IGNORE INTO codex_post_tool_shapes VALUES(?,?)",
               (family, json.dumps(shape, sort_keys=True)))


def reconcile(db, stream, enrollment, start, deadline, verify, advance):
    session = enrollment["session"]
    receipt = db.execute("""SELECT c.turn,c.begin_offset,c.end_offset,c.raw_sha256,r.outcome
        FROM codex_hook_completed c LEFT JOIN codex_stop_continuity r
        ON r.session=c.session AND r.turn=c.turn WHERE c.session=?
        AND c.outcome IN ('completed_at_stop','completed_at_stop_coverage_partial')
        AND NOT EXISTS (SELECT 1 FROM codex_hook_gaps g WHERE g.session=c.session AND g.turn=c.turn AND g.reason='stop_continuity_accounted') AND c.end_offset >= ? AND (r.outcome IS NULL OR r.outcome!='confirmed')
        ORDER BY c.end_offset LIMIT 1""", (session, start.offset)).fetchone()
    if not receipt:
        return
    turn, begin, end, original_hash, existing = receipt
    if existing is not None:
        correction = db.execute("SELECT byte_offset,byte_length,raw_sha256 FROM codex_stop_continuity WHERE session=? AND turn=?", (session,turn)).fetchone()
        offset, length, digest = correction
        stream.seek(offset)
        raw = stream.read(length)
        require(offset == start.offset and sha(raw) == digest and (not raw or raw.endswith(b"\n")), "changed_correction")
        def account():
            verify(start)
            stream.seek(offset)
            require(sha(stream.read(length)) == digest, "changed_correction")
            advance(Position(offset+length,start.line+raw.count(b"\n"),anchor_at(stream,offset+length),None,None))
            db.execute("INSERT OR IGNORE INTO codex_hook_gaps VALUES(?,?,?,?,?,?,?)",
                       (session,turn,"stop_continuity_accounted",offset,length,digest,1))
        transaction(db, deadline, account)
        return
    require(end == start.offset and 0 < end-begin <= MAX_BATCH, "stop_receipt_range_conflict")
    stream.seek(begin)
    require(sha(stream.read(end-begin)) == original_hash, "completed_turn_changed")
    from .codex_source import size as source_size
    size = source_size(stream)
    line = start.line
    while stream.tell() < size:
        require(time.monotonic() < deadline, "time_budget")
        offset = stream.tell()
        raw = stream.readline(min(size-offset, MAX_LINE+1))
        reason = "unexpected_row"
        row,p={},{}
        if len(raw) <= MAX_LINE and offset+len(raw)-end <= MAX_BATCH:
            require(raw.endswith(b"\n"), "partial_stop_continuity_pending")
            try:
                row = parse(raw)
                p = row.get("payload")
                if isinstance(p, dict) and p.get("turn_id", turn) == turn:
                    if row.get("type") == "token_usage_record" or (
                            row.get("type") == "event_msg" and p.get("type") == "token_count"):
                        line += 1
                        continue
                    if row.get("type") == "event_msg" and p.get("turn_id") == turn:
                        reason = {"task_complete": "confirmed", "turn_aborted": "aborted"}.get(
                            p.get("type"), reason)
            except (Hold, ValueError, TypeError):
                pass
        stop = stream.tell()
        if isinstance(p,dict) and row.get("type")=="event_msg" and p.get("type")=="task_started":
            stop = offset
            line -= 1
        stream.seek(end)
        suffix = stream.read(stop-end)
        digest = sha(suffix)
        def account():
            verify(start)
            stream.seek(end)
            require(sha(stream.read(stop-end)) == digest, "stop_suffix_changed")
            db.execute("INSERT INTO codex_stop_continuity VALUES(?,?,?,?,?,?)",
                       (session, turn, reason, end, stop-end, digest))
            if reason != "confirmed":
                db.execute("INSERT OR IGNORE INTO codex_hook_gaps VALUES(?,?,?,?,?,?,?)",
                           (session,turn,"stop_continuity_"+reason,end,stop-end,digest,1))
                db.execute("INSERT OR IGNORE INTO codex_hook_gaps VALUES(?,?,?,?,?,?,?)",
                           (session,turn,"stop_continuity_accounted",end,stop-end,digest,1))
            advance(Position(stop, line+1, anchor_at(stream,stop), None, None))
        transaction(db, deadline, account)
        # The immutable correction accounts for this suffix; later turns can proceed.
        return
    raise Hold("partial_stop_continuity_pending")
