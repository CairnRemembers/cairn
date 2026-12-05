"""Candidate event entry. Enrollment and cutover are separate from invocation."""
import json
import copy
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from uuid import uuid4
from contextlib import closing
from datetime import datetime, timezone
from .capture_fence import CaptureFence, canonical, normalize_windows_path
from .codex_native import (Hold, Position, MAX_LINE, MAX_BATCH, admit, anchor_at, parse,
                           require, sha, stop_rows, uuid_text, admitted_origin)
from .codex_event_store import REDACTOR, field, save_message, save_tool
from . import redact
from . import codex_event_diag
from . import codex_stop_review
from .codex_source import locate, open_source

EVENTS = {"Stop","PostToolUse","SessionStart","UserPromptSubmit"}


MAX_POLICIES = 1024


def transcript_path(payload):
    value = payload.get("transcript_path")
    require(type(value) is str and value.strip() and "\x00" not in value, "invalid_transcript_path")
    path = Path(normalize_windows_path(value))
    require(path.is_absolute(), "invalid_transcript_path")
    return path


def policy_roots(policy):
    root = canonical(policy["root"])
    roots = [root]
    # Archival is a native sibling relocation, never an arbitrary parent root.
    archive = root.parent / "archived_sessions"
    if root.name.lower() == "sessions" and archive.is_dir():
        roots.append(canonical(archive))
    return roots


def policies_for(db):
    rows = list(db.execute("SELECT * FROM codex_hook_policy LIMIT ?", (MAX_POLICIES + 1,)))
    require(len(rows) <= MAX_POLICIES, "enrollment_policy_limit")
    return rows


def select_policy(db, path):
    matches = []
    for row in policies_for(db):
        for root in policy_roots(row):
            if path.is_relative_to(root):
                matches.append({**dict(row), "root": str(root)})
    require(len(matches) == 1, "no_unique_enrollment_policy")
    return matches[0]



def read_frontier(db, enrollment):
    row = db.execute("SELECT offset,line,anchor,turn,model FROM codex_hook_frontier WHERE session=?",
                     (enrollment["session"],)).fetchone()
    if row:
        require(row[0]>=enrollment["start_offset"], "frontier_before_cutover")
        return Position(*row)
    return Position(*(enrollment["start_"+key] for key in ("offset","line","anchor","turn","model")))


def advance(db, session, pos):
    db.execute("""INSERT INTO codex_hook_frontier VALUES(?,?,?,?,?,?)
        ON CONFLICT(session) DO UPDATE SET offset=excluded.offset,line=excluded.line,
        anchor=excluded.anchor,turn=excluded.turn,model=excluded.model""",
        (session,pos.offset,pos.line,pos.anchor,pos.turn,pos.model))


def record(home, outcome, reason, invocation=None):
    # Same bounded metadata vocabulary on every exit. A missing/unreadable log
    # makes the on-demand counts unknown. Never print payloads or exceptions.
    codex_event_diag.append(home, outcome, reason, invocation)
    if outcome in ("failure","partial"):
        print(f"Codex capture {outcome}: {reason}",file=sys.stderr,flush=True)


def check_owner(home, fence):
    fence.assert_active(home)
    require(os.environ.get("CAIRN_CAPTURE") != "0" and not (home/"CAPTURE_OFF").exists(),
            "capture_muted")
    require(not (home/"CODEX_CAPTURE_WORKER").exists(), "worker_owns_capture")
    require((home/"CODEX_EVENT_CAPTURE").is_file(), "event_capture_not_enabled")
    require(os.environ.get("CAIRN_NO_REDACT") != "1", "redaction_disabled")


def check_source(stream, path, enrollment, start):
    if hasattr(stream, "verify"):
        stream.verify()
    else:
        stat = os.fstat(stream.fileno())
        require(os.path.samestat(stat, canonical(path).stat()) and
                (str(stat.st_dev),str(stat.st_ino)) == (enrollment["device"],enrollment["inode"]), "source_replaced")
    require(anchor_at(stream,enrollment["start_offset"])==enrollment["start_anchor"] and
            anchor_at(stream,start.offset)==start.anchor, "source_boundary_changed")


def enroll(db, stream, path, thread, policy, *, home, fence, seed=None, seed_sha256=None):
    """Called under the owner fence and transaction. Historical chats require a reviewed seed."""
    from .codex_native import timestamp
    fence.assert_active(home)
    require(db.in_transaction,"enrollment_requires_transaction")
    require(path==canonical(path),"noncanonical_enrollment_source")
    origin = canonical(policy["root"])
    require(path.is_relative_to(origin) and path.name.endswith("-"+thread+".jsonl"), "source_outside_root")
    stream.seek(0)
    row = parse(stream.readline(MAX_LINE+1))
    p = row.get("payload", {})
    stat = os.fstat(stream.fileno())
    require(isinstance(p,dict) and row.get("type")=="session_meta" and p.get("id")==thread and
            p.get("creator_account_id")==policy["creator_account"] and
            p.get("creator_user_id")==policy["creator_user"] and admitted_origin(p), "enrollment_identity_mismatch")
    session = "codex-"+thread
    if seed is None:
        require(timestamp(row["timestamp"])>=timestamp(policy["since"]) and
                datetime.fromtimestamp(getattr(stat,"st_birthtime",stat.st_ctime),timezone.utc)>=datetime.fromisoformat(policy["since"]),
                "historical_session_needs_seed")
        offset, line = stream.tell(), 1
        require(not db.execute("SELECT 1 FROM nodes WHERE session=? LIMIT 1",(session,)).fetchone(),
                "existing_session_needs_seed")
    else:
        # Offline seed comes from an independently reconciled completed-turn
        # worker frontier. Never infer coverage from the current file length.
        # A separate cutover operator must first reconcile the protected worker
        # receipts. Its approved pin is supplied independently of the seed bytes.
        require(isinstance(seed,bytes) and len(seed)<=16384 and sha(seed)==seed_sha256,
                "untrusted_cutover_seed")
        evidence=parse(seed)
        expected={"session":session,"path":str(path),"device":str(stat.st_dev),"inode":str(stat.st_ino),
                  "creator_account":policy["creator_account"],"creator_user":policy["creator_user"],
                  "galaxy":policy["galaxy"],"coverage":"worker_reconciled_through_completed_turn"}
        require(all(evidence.get(k)==v for k,v in expected.items()),"cutover_seed_identity")
        offset,line=evidence["offset"],evidence["line"]
        require(type(line) is int and type(offset) is int and line>=2 and stream.tell()<offset<=stat.st_size,
                "invalid_seed_frontier")
        stream.seek(max(0,offset-MAX_LINE-1))
        tail=stream.read(min(offset,MAX_LINE+1)).splitlines(keepends=True)
        require(len(tail)>=2,"cutover_terminal_not_visible")
        terminal=parse(tail[-1])
        last=terminal.get("payload",{})
        require(terminal.get("type")=="event_msg" and last.get("type")=="task_complete"
                and uuid_text(last.get("turn_id"))==evidence["completed_turn"], "cutover_not_completed_turn")
        stream.seek(0)
        digest=hashlib.sha256()
        remaining=offset
        lines=0
        while remaining:
            chunk=stream.read(min(1024*1024,remaining))
            require(chunk,"cutover_source_truncated")
            digest.update(chunk)
            lines+=chunk.count(b"\n")
            remaining-=len(chunk)
        require(lines==line and digest.hexdigest()==evidence["prefix_sha256"] and
                evidence["anchor"]==anchor_at(stream,offset), "unverified_cutover_boundary")
    anchor = anchor_at(stream,offset)
    require(os.path.samestat(stat, path.stat()), "source_replaced")
    db.execute("INSERT OR IGNORE INTO sessions(id,started_at,node_count,account,harness,account_locked) "
               "VALUES(?,?,0,?,'codex',1)",(session,row["timestamp"],policy["galaxy"]))
    require(db.execute("SELECT 1 FROM sessions WHERE id=? AND account=? AND account_locked=1",
                       (session,policy["galaxy"])).fetchone(), "galaxy_binding_conflict")
    fence.assert_active(home)
    db.execute("INSERT INTO codex_hook_enrollment VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (session,str(path),str(stat.st_dev),str(stat.st_ino),policy["creator_account"],
                policy["creator_user"],policy["galaxy"],offset,line,anchor,None,None,seed_sha256))


def stop_capture(db, stream, path, enrollment, turn, thread, deadline, home, fence, last_assistant=None, at_stop=True):
    session = enrollment["session"]
    start = read_frontier(db,enrollment)
    check_source(stream,path,enrollment,start)
    prior = db.execute("SELECT outcome,begin_offset,end_offset,raw_sha256 FROM codex_hook_completed WHERE session=? AND turn=?",
                       (session,turn)).fetchone()
    if prior:
        length=prior[2]-prior[1]
        require(enrollment["start_offset"]<=prior[1]<prior[2]<=start.offset and length<=MAX_BATCH,
                "invalid_completed_range")
        stream.seek(prior[1])
        require(sha(stream.read(length))==prior[3], "completed_turn_changed")
        return ("ok" if prior[0] in ("completed","completed_at_stop") else "partial", prior[0])
    batches = stop_rows(stream,start,turn,thread,deadline,at_stop=at_stop,last_assistant=last_assistant)
    for tid,begin,end,digest,messages,outcome,calls,outputs,gaps,items in batches:
        original_messages, original_items, original_gaps, original_outcome = messages, items, gaps, outcome
        def save_batch():
            messages, items, gaps = copy.deepcopy((original_messages, original_items, original_gaps))
            outcome = original_outcome
            require(read_frontier(db,enrollment)==begin, "concurrent_frontier")
            check_source(stream,path,enrollment,begin)
            require(sha(stream.read(end.offset-begin.offset))==digest, "source_batch_changed")
            db.execute("INSERT INTO codex_hook_turn_start VALUES(?,?,?,?,?,?,?)",
                       (session,tid,begin.offset,begin.line,begin.anchor,None,None))
            for call_id in calls.keys() & outputs.keys():
                call,call_pos=calls[call_id]
                output,output_pos=outputs[call_id]
                if (not call or not output or "output" not in output or output_pos[0]<=call_pos[0]
                        or call.get("turn_id",tid)!=tid or output.get("turn_id",tid)!=tid):
                    gaps.append(("unverified_tool_pair",*call_pos))
                    continue
                key="arguments" if call["type"]=="function_call" else "input"
                wrapper={"type":"Wrapper","id":call_id,"name":call.get("name"),
                         "input":call.get(key),"output":output["output"]}
                items.append((wrapper,call_pos))
            from .codex_turn_summary import summary
            agents=[m for m in messages if m["speaker"]=="agent"]
            target=max(agents,key=lambda m:m["line"]) if agents else None
            if target is not None:
                target["tool_summary"]=summary(items)
            for msg in sorted(messages,key=lambda m:(m["event_time"],m["full_ordinal"])):
                db.execute("SAVEPOINT message")
                try:
                    save_message(db,session,msg)
                except Hold:
                    db.execute("ROLLBACK TO message")
                    gaps.append(("message_binding_held",*msg["bytes"]))
                db.execute("RELEASE message")
            from .codex_native_items import save_items
            save_items(db,session,tid,items,gaps)
            if gaps:
                db.executemany("INSERT OR IGNORE INTO codex_hook_gaps VALUES(?,?,?,?,?,?,?)",
                               ((session,tid,*gap) for gap in gaps))
                outcome += "_coverage_partial"
            advance(db,session,end)
            db.execute("INSERT INTO codex_hook_completed VALUES(?,?,?,?,?,?)",
                       (session,tid,outcome,begin.offset,end.offset,digest))
            check_owner(home,fence)
            check_source(stream,path,enrollment,end)
            return outcome
        outcome = codex_stop_review.transaction(db, deadline, save_batch)
        if tid==turn:
            return ("ok" if outcome in ("completed","completed_at_stop") else "partial",outcome)
        if outcome!="completed":
            record(home,"partial",outcome)
    return "partial","stop_boundary_not_visible"


def capture(home, p, event, deadline):
    require(isinstance(p, dict), "malformed_event")
    require(p.get("hook_event_name") == event and event in EVENTS, "event_mismatch")
    if event == "PostToolUse":
        try:
            uuid_text(p.get("session_id"))
        except Hold:
            return "skipped", "post_tool_identity_missing"
    else:
        uuid_text(p.get("session_id"))
        transcript_path(p)
    for attempt in range(8):
        try:
            return _capture(home, p, event, deadline)
        except sqlite3.OperationalError as exc:
            if not codex_stop_review.lock_error(exc) or attempt == 7 or time.monotonic() >= deadline:
                raise
            time.sleep(min(.01 * (attempt + 1), max(0, deadline-time.monotonic())))


def _capture(home, p, event, deadline):
    require(p.get("hook_event_name")==event and event in EVENTS, "event_mismatch")
    thread = uuid_text(p.get("session_id"))
    session = "codex-"+thread
    db_path = canonical(home/"cairn.db")
    with CaptureFence(home,deadline=deadline) as fence, closing(sqlite3.connect(db_path.as_uri()+"?mode=rw",
               uri=True,timeout=max(0, deadline-time.monotonic()),isolation_level=None)) as db:
        db.row_factory=sqlite3.Row
        fixture = os.environ.get("CAIRN_CODEX_EVENT_FIXTURE")
        if fixture and canonical(Path(fixture)/"vault") == home and (Path(fixture)/"CODEX_EVENT_FIXTURE").is_file():
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            maximum = 2 * 1024 * 1024 // page_size
            require(db.execute(f"PRAGMA max_page_count={maximum}").fetchone()[0] <= maximum,
                    "private_db_size_limit")
        codex_stop_review.remaining_timeout(db, deadline)
        db.execute("PRAGMA temp_store=MEMORY")
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline),1000)
        check_owner(home,fence)
        require(sha(Path(redact.__file__).read_bytes())==REDACTOR, "unreviewed_redactor")
        enrollment=db.execute("SELECT e.* FROM codex_hook_enrollment e JOIN sessions s ON s.id=e.session "
                "AND s.account_locked=1 AND s.account=e.galaxy WHERE e.session=?",(session,)).fetchone()
        if event == "PostToolUse":
            if enrollment is None:
                return "skipped", "post_tool_unenrolled"
            codex_stop_review.transaction(db, deadline, lambda: codex_stop_review.log_shape(db,p))
            return "ok", "diagnostic_only"
        path=transcript_path(p)
        require(path.name.endswith(("-"+thread+".jsonl", "-"+thread+".jsonl.zst")), "transcript_path_mismatch")
        if enrollment is None:
            path=canonical(path)
            policy=select_policy(db, path)
            with path.open("rb") as new_stream:
                header=parse(new_stream.readline(MAX_LINE+1))
                meta=header.get("payload",{})
                require(isinstance(meta,dict), "invalid_session_meta")
                origin=meta.get("source")
                if (header.get("type")=="session_meta" and meta.get("id")==thread and
                        isinstance(origin,dict) and "subagent" in origin):
                    return "excluded","child_session_not_enrolled"
                def bind():
                    enroll(db,new_stream,path,thread,policy,home=home,fence=fence)
                    check_owner(home,fence)
                codex_stop_review.transaction(db, deadline, bind)
            enrollment=db.execute("SELECT * FROM codex_hook_enrollment WHERE session=?",(session,)).fetchone()
        roots = list(dict.fromkeys(root for policy in policies_for(db) for root in policy_roots(policy)))
        path=locate(enrollment["path"],thread,roots,deadline)
        with open_source(path,deadline,read_frontier(db,enrollment).offset, enrollment["start_offset"]) as stream:
            admit(stream,enrollment,thread)
            start=read_frontier(db,enrollment)
            check_source(stream,path,enrollment,start)
            def verify(pos):
                check_owner(home,fence)
                require(read_frontier(db,enrollment)==pos,"concurrent_frontier")
                check_source(stream,path,enrollment,pos)
            codex_stop_review.reconcile(db,stream,enrollment,start,deadline,verify,
                                        lambda pos: advance(db,session,pos))
            if event in ("SessionStart","UserPromptSubmit"):
                return "ok","binding_only"
            turn=uuid_text(p.get("turn_id"))
            start=read_frontier(db,enrollment)
            result=stop_capture(db,stream,path,enrollment,turn,thread,deadline,home,fence,
                                p.get("last_assistant_message"))
        if event == "Stop":
            catch_up(db,session,roots,deadline,home,fence)
        return result


def catch_up(db, own_session, roots, deadline, home, fence):
    try:
        return _catch_up(db, own_session, roots, deadline, home, fence)
    except sqlite3.OperationalError as exc:
        interrupted = codex_stop_review.interrupt_error(exc)
        if interrupted:
            db.set_progress_handler(None, 0)
        if db.in_transaction:
            db.rollback()
        if interrupted:
            record(home, "partial", "catch_up_time_budget", own_session)
        elif codex_stop_review.lock_error(exc):
            record(home, "partial", "catch_up_sqlite_locked", own_session)
        else:
            raise
    except Hold as exc:
        if str(exc) != "time_budget":
            raise
        record(home, "partial", "catch_up_time_budget", own_session)


def _catch_up(db, own_session, roots, deadline, home, fence):
    if time.monotonic() >= deadline:
        record(home, "partial", "catch_up_time_budget", own_session)
        return
    codex_stop_review.remaining_timeout(db, deadline)
    cursor=db.execute("SELECT session FROM codex_hook_catchup WHERE id=1").fetchone()
    after=cursor[0] if cursor else ""
    rows=list(db.execute("SELECT * FROM codex_hook_enrollment WHERE session!=? ORDER BY session<=?,session LIMIT 16",
                         (own_session,after)))
    for enrollment in rows:
        if time.monotonic() >= deadline:
            record(home, "partial", "catch_up_time_budget", own_session)
            return
        session=enrollment["session"]
        db.execute("INSERT OR REPLACE INTO codex_hook_catchup VALUES(1,?)",(session,))
        thread=session.removeprefix("codex-")
        try:
            path=locate(enrollment["path"],thread,roots,deadline)
            start=read_frontier(db,enrollment)
            stat=path.stat()
            cached=db.execute("SELECT path,size,mtime_ns,offset FROM codex_hook_drained WHERE session=?",(session,)).fetchone()
            if path.suffix == ".zst" and cached and tuple(cached)==(str(path),stat.st_size,stat.st_mtime_ns,start.offset):
                continue
            if path.suffix != ".zst" and stat.st_size == start.offset:
                continue
            with open_source(path,deadline,read_frontier(db,enrollment).offset, enrollment["start_offset"]) as stream:
                admit(stream,enrollment,thread)
                def verify(pos):
                    check_owner(home,fence)
                    require(read_frontier(db,enrollment)==pos,"concurrent_frontier")
                    check_source(stream,path,enrollment,pos)
                codex_stop_review.reconcile(db,stream,enrollment,start,deadline,verify,
                                            lambda pos: advance(db,session,pos))
                start=read_frontier(db,enrollment)
                # An impossible target processes closed turns only; no synthetic Stop completion.
                stop_capture(db,stream,path,enrollment,"00000000-0000-0000-0000-000000000000",
                             thread,deadline,home,fence,at_stop=False)
                if path.suffix == ".zst" and stream.at_eof and read_frontier(db,enrollment).offset==stream.logical_size:
                    stream.verify()
                    db.execute("INSERT OR REPLACE INTO codex_hook_drained VALUES(?,?,?,?,?)",
                               (session,str(path),stat.st_size,stat.st_mtime_ns,stream.logical_size))
        except (Hold,OSError,ValueError) as exc:
            if db.in_transaction:
                db.rollback()
            # Hold reasons are fixed vocabulary; never persist exception payloads.
            reason = str(exc) if isinstance(exc,Hold) else type(exc).__name__
            record(home,"partial" if reason == "time_budget" or reason.startswith("partial_") else "failure",
                   "catch_up_"+reason,session)
        return


def main(event, *, private_transcript=None, private_session=None):
    from .codex_hook import CAIRN_HOME
    home = CAIRN_HOME
    # This isolated candidate can only start its event hook with an explicit
    # private fixture. Refuse before even writing a diagnostic to the real home.
    candidate = Path(__file__).resolve().parents[1].name == "track-a-candidate"
    fixture = os.environ.get("CAIRN_CODEX_EVENT_FIXTURE")
    if candidate or fixture:
        if not fixture:
            print("Codex candidate requires an isolated fixture",file=sys.stderr)
            return 0
        root=canonical(fixture)
        home=canonical(root/"vault")
        fixture_sources=canonical(root/"sessions")
        live=(Path.home()/".cairn", Path.home()/".codex")
        require(all(not root.is_relative_to(p) and not p.is_relative_to(root) for p in live)
                and home.parent==root and fixture_sources.parent==root, "unsafe_fixture_root")
        require((root/"CODEX_EVENT_FIXTURE").is_file(),"missing_fixture_marker")
    invocation = str(uuid4())
    # An independent hard timer also bounds blocked stderr and diagnostic I/O.
    # The start receipt makes an absent terminal record visible to health.
    deadline=time.monotonic()+3.4
    guard=threading.Timer(4,os._exit,args=(0,))
    guard.daemon=True
    guard.start()
    try:
        record(home,"started","entered",invocation)
        raw=sys.stdin.buffer.read(MAX_LINE+1)
        if len(raw)>MAX_LINE and event == "PostToolUse":
            outcome,reason="skipped","post_tool_oversized"
        else:
            require(len(raw)<=MAX_LINE,"event_size_limit")
            p=parse(raw.rstrip(b"\r\n")+b"\n")
            require(p.get("hook_event_name")==event and event in EVENTS,"event_mismatch")
            if event != "PostToolUse":
                uuid_text(p.get("session_id"))
                path=transcript_path(p)
                if private_transcript is not None:
                    require(fixture and p.get("session_id")==private_session and
                            canonical(path)==canonical(private_transcript), "private_source_mismatch")
                elif fixture:
                    require(canonical(path).is_relative_to(fixture_sources),"fixture_source_outside_root")
            outcome,reason=capture(home,p,event,deadline)
    except Hold as exc:
        reason=str(exc)
        outcome="partial" if reason == "time_budget" or reason.startswith("partial_") else "failure"
    except sqlite3.OperationalError as exc:
        if codex_stop_review.interrupt_error(exc):
            outcome,reason="partial","time_budget"
        else:
            outcome,reason="failure","sqlite_locked" if codex_stop_review.lock_error(exc) else "sqlite_operational_error"
    except Exception as exc:
        outcome,reason="failure",type(exc).__name__
    try:
        record(home,outcome,reason,invocation)
    except Exception:
        print("Codex capture diagnostic unavailable: "+outcome+" "+reason,file=sys.stderr,flush=True)
    finally:
        guard.cancel()
    return 0
