
"""Owner-approved capture repair regressions; all databases and sources are synthetic."""
import io
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cairn import codex_events as ev, codex_native as native
from cairn import codex_stop_review as review, codex_event_health as health
from cairn import vault as vm

THREAD = "11111111-2222-4333-8444-555555555555"
TURN = "22222222-3333-4444-8555-666666666666"
STAMP = "2026-12-01T12:00:00+00:00"
ROOT = Path(__file__).resolve().parents[1]


def write_source(path, origin="Codex Desktop", source="vscode", **overrides):
    meta = dict(id=THREAD, originator=origin, source=source,
                creator_account_id="fixture-account", creator_user_id="fixture-user")
    meta.update(overrides)
    rows = [dict(type="session_meta", payload=meta),
            dict(type="event_msg", payload=dict(type="task_started", turn_id=TURN)),
            dict(type="turn_context", payload=dict(turn_id=TURN, model="fixture-model"))]
    for i, (role, phase, text) in enumerate([
        ("user", None, "User words " * 1500),
        ("assistant", "commentary", "Commentary words " * 1000),
        ("assistant", "final_answer", "Final words " * 1500),
    ]):
        mid = "msg_" + str(i + 1) * 32
        msg = dict(type="message", id=mid, role=role,
                   content=[dict(type="input_text" if role == "user" else "output_text", text=text)])
        item = dict(type="UserMessage" if role == "user" else "AgentMessage",
                    id=mid, content=[dict(type="text", text=text)])
        if phase:
            msg["phase"] = item["phase"] = phase
        rows.extend([dict(type="response_item", payload=msg),
                     dict(type="event_msg", payload=dict(type="item_completed",
                          thread_id=THREAD, turn_id=TURN, item=item))])
    rows.extend([
        dict(type="response_item", payload=dict(type="function_call", call_id="call_"+"a"*32,
              name="fixture_read", arguments='{"file":"fixture.txt"}')),
        dict(type="response_item", payload=dict(type="function_call_output", call_id="call_"+"a"*32,
              output="Complete synthetic result")),
        dict(type="event_msg", payload=dict(type="task_complete", turn_id=TURN)),
    ])
    path.write_bytes(b"".join((json.dumps(dict(r, timestamp=STAMP, ordinal=i))+"\n").encode()
                             for i,r in enumerate(rows)))
    return rows


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    home = tmp_path/"vault"; home.mkdir()
    sources = tmp_path/"sessions"; sources.mkdir()
    monkeypatch.setattr(vm, "VAULT_ROOT", home)
    for key in ("CAIRN_CAPTURE","CAIRN_NO_REDACT","CAIRN_CODEX_EVENT_FIXTURE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CAIRN_ACCOUNT", "fixture-account")
    vault = vm.Vault(home/"cairn.db")
    db = vault.conn
    db.executescript("""
    CREATE TABLE turn_bindings(
      node_id TEXT PRIMARY KEY, session TEXT, id_namespace TEXT, msg_id TEXT,
      turn_id TEXT, speaker TEXT, text_repr_sha256 TEXT, event_time TEXT,
      source_line INTEGER, bound_at TEXT, redactor_sha256 TEXT, source_model TEXT,
      source_phase TEXT, source_speaker TEXT, provenance TEXT, full_ordinal INTEGER,
      UNIQUE(session,id_namespace,msg_id));
    """)
    # Minimal synthetic legacy capture schema; no private root fixture dependency.
    db.executescript("""
CREATE TABLE codex_hook_enrollment(
    session TEXT PRIMARY KEY, path TEXT NOT NULL, device TEXT NOT NULL, inode TEXT NOT NULL,
    creator_account TEXT NOT NULL, creator_user TEXT NOT NULL, galaxy TEXT NOT NULL,
    start_offset INTEGER NOT NULL CHECK(start_offset>=0), start_line INTEGER NOT NULL,
    start_anchor TEXT NOT NULL, start_turn TEXT, start_model TEXT, seed_sha256 TEXT
);
CREATE TRIGGER codex_hook_enrollment_no_update BEFORE UPDATE ON codex_hook_enrollment
BEGIN SELECT RAISE(ABORT,'immutable hook enrollment'); END;
CREATE TRIGGER codex_hook_enrollment_no_delete BEFORE DELETE ON codex_hook_enrollment
BEGIN SELECT RAISE(ABORT,'immutable hook enrollment'); END;
CREATE TABLE codex_hook_frontier(
    session TEXT PRIMARY KEY REFERENCES codex_hook_enrollment(session),
    offset INTEGER NOT NULL, line INTEGER NOT NULL, anchor TEXT NOT NULL, turn TEXT, model TEXT
);
CREATE TABLE codex_hook_turn_start(
    session TEXT NOT NULL, target_turn TEXT NOT NULL, offset INTEGER NOT NULL, line INTEGER NOT NULL,
    anchor TEXT NOT NULL, turn TEXT, model TEXT, PRIMARY KEY(session,target_turn)
);
CREATE TABLE codex_hook_completed(session TEXT NOT NULL, turn TEXT NOT NULL, outcome TEXT NOT NULL, begin_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL,
    raw_sha256 TEXT NOT NULL, PRIMARY KEY(session,turn));

CREATE TABLE codex_hook_policy(root TEXT PRIMARY KEY, since TEXT NOT NULL,
    creator_account TEXT NOT NULL, creator_user TEXT NOT NULL, galaxy TEXT NOT NULL);
CREATE TABLE codex_hook_writes(node_id TEXT PRIMARY KEY, session TEXT NOT NULL,
    native_id TEXT NOT NULL, written TEXT NOT NULL);
CREATE INDEX codex_hook_write_time ON codex_hook_writes(written DESC);
CREATE TABLE codex_hook_gaps(session TEXT NOT NULL,turn TEXT NOT NULL,reason TEXT NOT NULL,
    byte_offset INTEGER NOT NULL,byte_length INTEGER NOT NULL,raw_sha256 TEXT NOT NULL,
    item_count INTEGER NOT NULL,PRIMARY KEY(session,turn,reason,byte_offset));
CREATE TABLE codex_hook_projection(session TEXT NOT NULL, outer_id TEXT NOT NULL,
    canonical_id TEXT NOT NULL, turn TEXT NOT NULL, outer_time TEXT NOT NULL,
    PRIMARY KEY(session,outer_id), UNIQUE(session,canonical_id));
CREATE TABLE codex_stop_continuity(
    session TEXT NOT NULL, turn TEXT NOT NULL, outcome TEXT NOT NULL,
    byte_offset INTEGER NOT NULL, byte_length INTEGER NOT NULL, raw_sha256 TEXT NOT NULL,
    PRIMARY KEY(session, turn),
    FOREIGN KEY(session, turn) REFERENCES codex_hook_completed(session, turn)
);
CREATE TRIGGER codex_stop_continuity_no_update BEFORE UPDATE ON codex_stop_continuity
BEGIN SELECT RAISE(ABORT,'immutable continuity receipt'); END;
CREATE TRIGGER codex_stop_continuity_no_delete BEFORE DELETE ON codex_stop_continuity
BEGIN SELECT RAISE(ABORT,'immutable continuity receipt'); END;
CREATE TABLE codex_post_tool_shapes(
    family TEXT NOT NULL, shape TEXT NOT NULL, PRIMARY KEY(family, shape)
);

CREATE TABLE codex_hook_catchup(id INTEGER PRIMARY KEY CHECK(id=1),session TEXT NOT NULL);
CREATE TABLE codex_hook_drained(session TEXT PRIMARY KEY, path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, offset INTEGER NOT NULL);
    """)
    db.execute("INSERT INTO codex_hook_policy VALUES(?,?,?,?,?)",
               (str(sources.resolve()),"2000-01-01T00:00:00+00:00","fixture-account","fixture-user","fixture-account"))
    db.commit()
    (home/"CODEX_EVENT_CAPTURE").touch()
    path = sources/("rollout-"+THREAD+".jsonl")
    write_source(path)
    obj = SimpleNamespace(home=home, sources=sources, path=path, db=db, vault=vault)
    yield obj
    db.close()


def payload(f, event="Stop"):
    return dict(hook_event_name=event, session_id=THREAD, turn_id=TURN, transcript_path=str(f.path))


def run(f, event="Stop", value=None):
    return ev.capture(f.home.resolve(), value or payload(f,event), event, time.monotonic()+3)


@pytest.mark.parametrize("value", [None, "", 123, [], {}, "relative.jsonl", "bad\0path"])
def test_capture_path_validation(fixture, value):
    p=payload(fixture);p["transcript_path"]=value
    with pytest.raises(native.Hold, match="invalid_transcript_path"):
        run(fixture,value=p)
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0] == 0


def test_missing_path_and_bad_envelopes(fixture):
    p=payload(fixture);del p["transcript_path"]
    with pytest.raises(native.Hold,match="invalid_transcript_path"):
        run(fixture,value=p)
    for bad in (None, [], 3):
        with pytest.raises(native.Hold,match="malformed_event"):
            ev.capture(fixture.home,bad,"Stop",time.monotonic()+1)
    p=payload(fixture);p["hook_event_name"]="PostToolUse"
    with pytest.raises(native.Hold,match="event_mismatch"):
        run(fixture,value=p)


@pytest.mark.parametrize("value", [None, "", [], {}, 5, "relative.jsonl"])
def test_enrolled_post_tool_does_not_need_transcript(fixture, value):
    assert run(fixture,"SessionStart") == ("ok","binding_only")
    p=payload(fixture,"PostToolUse");p["transcript_path"]=value
    p.update(tool_name="exec_command",tool_input={"secret":"never copied"},tool_response="never copied")
    assert run(fixture,"PostToolUse",p) == ("ok","diagnostic_only")
    shapes=[r[0] for r in fixture.db.execute("SELECT shape FROM codex_post_tool_shapes")]
    assert shapes and "never copied" not in "".join(shapes)
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0] == 0
    del p["transcript_path"]
    assert run(fixture,"PostToolUse",p) == ("ok","diagnostic_only")


def test_post_unenrolled_or_missing_identity_never_enrolls(fixture):
    p=payload(fixture,"PostToolUse");p.pop("transcript_path")
    assert run(fixture,"PostToolUse",p)==("skipped","post_tool_unenrolled")
    for invalid in (None,"bad",123):
        p["session_id"]=invalid
        assert run(fixture,"PostToolUse",p)==("skipped","post_tool_identity_missing")
    assert fixture.db.execute("SELECT count(*) FROM codex_hook_enrollment").fetchone()[0]==0


@pytest.mark.parametrize("event,outcome,reason",[
    ("PostToolUse","skipped","post_tool_oversized"),("Stop","failure","event_size_limit")])
def test_oversized_main_is_bounded(event,outcome,reason,monkeypatch,tmp_path):
    from cairn import codex_hook
    monkeypatch.setattr(codex_hook,"CAIRN_HOME",tmp_path)
    monkeypatch.delenv("CAIRN_CODEX_EVENT_FIXTURE",raising=False)
    stream=io.BytesIO(b"x"*(native.MAX_LINE+50))
    monkeypatch.setattr(ev.sys,"stdin",SimpleNamespace(buffer=stream))
    receipts=[]
    monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    monkeypatch.setattr(ev,"capture",lambda *a:pytest.fail("oversized stdin reached capture"))
    assert ev.main(event)==0
    assert stream.tell()==native.MAX_LINE+1
    assert receipts[-1][:2]==(outcome,reason)


def test_diagnostic_skip_separate_health_counter(monkeypatch):
    now=datetime.now(timezone.utc)
    events=[("started","entered"),("skipped","post_tool_oversized"),
            ("excluded","child_session_not_enrolled"),("skipped","post_tool_unenrolled")]
    raw=b"".join((json.dumps(dict(source="codex-event-v1",ts=(now-timedelta(seconds=1)).isoformat(),
                  outcome=o,reason=r,invocation="fixture"))+"\n").encode() for o,r in events)
    monkeypatch.setattr(health.codex_event_diag,"retained",lambda path:raw)
    counts,active,_=health.diagnostics(Path("unused"),now)
    assert counts["post_tool_oversized"]==counts["diagnostic_skipped"]==counts["excluded"]==1
    assert counts["failure"]==active==0


@pytest.mark.parametrize("origin,source",[("Codex Desktop","vscode"),("codex_exec","exec"),("codex-tui","cli")])
def test_full_stop_enrolls_and_admits_both_origins(fixture,origin,source):
    write_source(fixture.path,origin,source)
    assert run(fixture)==("ok","completed")
    rows=fixture.db.execute("SELECT speaker,episodic_text,tool_calls FROM nodes ORDER BY rowid").fetchall()
    assert [r[0] for r in rows]==["user","agent","agent","tool"]
    for row,phrase,n in zip(rows,["User words ","Commentary words ","Final words "],[1500,1000,1500]):
        assert phrase*n in row[1]
    assert "Complete synthetic result" in rows[3][2]
    assert run(fixture)==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4
    assert fixture.db.execute("SELECT count(*) FROM turn_bindings").fetchone()[0]==3


@pytest.mark.parametrize("patch",[
    {"creator_account_id":"wrong"},{"creator_user_id":"wrong"},
    {"originator":"codex_cli_rs","source":"cli"},
    {"originator":"codex_exec","source":"vscode"},
    {"parent_thread_id":TURN},{"source":{"subagent":{"parent_thread_id":TURN}}},
    {"originator":[]},{"payload_invalid":True},
])
def test_enrollment_rejects_unproved_identity(fixture,patch):
    invalid=patch.pop("payload_invalid",False)
    write_source(fixture.path,**patch)
    if invalid:
        lines=fixture.path.read_text().splitlines()
        row=json.loads(lines[0]);row["payload"]=[]
        lines[0]=json.dumps(row);fixture.path.write_text("\n".join(lines)+"\n")
    if isinstance(patch.get("source"),dict):
        assert run(fixture)==("excluded","child_session_not_enrolled")
    else:
        with pytest.raises(native.Hold):
            run(fixture)
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==0


def test_admit_preserves_identity_and_inode(fixture):
    run(fixture,"SessionStart")
    enrollment=dict(fixture.db.execute("SELECT * FROM codex_hook_enrollment").fetchone())
    for key in ("creator_account","creator_user","device","inode"):
        bad=dict(enrollment);bad[key]="wrong"
        with fixture.path.open("rb") as stream,pytest.raises(native.Hold):
            native.admit(stream,bad,THREAD)


def test_policy_complete_scan_archive_and_ambiguity(fixture,tmp_path):
    db=fixture.db
    original=dict(db.execute("SELECT * FROM codex_hook_policy").fetchone())
    db.execute("DELETE FROM codex_hook_policy")
    for i in range(5):
        other=tmp_path/("unrelated"+str(i));other.mkdir()
        db.execute("INSERT INTO codex_hook_policy VALUES(?,?,?,?,?)",
                   (str(other),original["since"],"fixture-account","fixture-user","fixture-account"))
    db.execute("INSERT INTO codex_hook_policy VALUES(?,?,?,?,?)",tuple(original.values()));db.commit()
    assert ev.select_policy(db,fixture.path.resolve())["root"]==str(fixture.sources.resolve())
    archive=tmp_path/"archived_sessions";archive.mkdir()
    archived=archive/fixture.path.name;fixture.path.replace(archived)
    fixture.path=archived
    assert run(fixture)==("ok","completed")
    with pytest.raises(native.Hold,match="no_unique"):
        ev.select_policy(db,tmp_path/"outside.jsonl")
    db.execute("INSERT INTO codex_hook_policy VALUES(?,?,?,?,?)",
               (str(archive),original["since"],"fixture-account","fixture-user","fixture-account"));db.commit()
    with pytest.raises(native.Hold,match="no_unique"):
        ev.select_policy(db,archived)


def test_policy_limit_fails_closed(fixture,monkeypatch):
    monkeypatch.setattr(ev,"MAX_POLICIES",0)
    with pytest.raises(native.Hold,match="enrollment_policy_limit"):
        ev.select_policy(fixture.db,fixture.path)


@pytest.mark.skipif(os.name!="nt",reason="Windows case-normalization contract")
def test_windows_policy_case(fixture):
    fixture.db.execute("UPDATE codex_hook_policy SET root=upper(root)");fixture.db.commit()
    assert run(fixture,"SessionStart")==("ok","binding_only")


@pytest.mark.parametrize("code,want",[(sqlite3.SQLITE_BUSY,True),(sqlite3.SQLITE_LOCKED,True),
    (sqlite3.SQLITE_BUSY | 512,True),(sqlite3.SQLITE_IOERR,False),(sqlite3.SQLITE_CORRUPT,False)])
def test_sqlite_error_classification(code,want):
    exc=sqlite3.OperationalError("opaque");exc.sqlite_errorcode=code
    assert review.lock_error(exc)==want


def test_whole_stop_retry_rolls_back_and_revalidates(fixture,monkeypatch):
    original=ev.save_message;attempts=[];checks=[]
    check=ev.check_source
    def wrapped(*args):
        checks.append(1);return check(*args)
    def save(*args):
        original(*args);attempts.append(1)
        if len(attempts)==1:
            raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ev,"save_message",save);monkeypatch.setattr(ev,"check_source",wrapped)
    assert run(fixture)==("ok","completed")
    assert len(attempts)==4 and len(checks)>=4
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4
    assert fixture.db.execute("SELECT count(*) FROM codex_hook_completed").fetchone()[0]==1


def test_real_wal_contention_releases_and_deadline_bounds(fixture):
    blocker=sqlite3.connect(fixture.home/"cairn.db",check_same_thread=False,isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    timer=threading.Timer(.09,blocker.commit);timer.start()
    try:
        assert run(fixture)==("ok","completed")
    finally:
        timer.join();blocker.close()
    assert fixture.db.execute("PRAGMA journal_mode").fetchone()[0]=="wal"
    blocker=sqlite3.connect(fixture.home/"cairn.db",isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    start=time.monotonic()
    try:
        with pytest.raises((sqlite3.OperationalError,native.Hold)):
            review.transaction(fixture.db,start+.12,lambda:None)
        assert time.monotonic()-start<.5
        assert not fixture.db.in_transaction
    finally:
        blocker.rollback();blocker.close()


def test_catchup_lock_does_not_poison_committed_stop(fixture,monkeypatch):
    def locked(*args):
        raise sqlite3.OperationalError("database table is locked")
    monkeypatch.setattr(ev,"_catch_up",locked)
    assert run(fixture)==("ok","completed")
    assert run(fixture)==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4


@pytest.mark.parametrize("code",[sqlite3.SQLITE_IOERR,sqlite3.SQLITE_CORRUPT])
def test_nonlock_errors_not_swallowed(fixture,monkeypatch,code):
    exc=sqlite3.OperationalError("fixed test");exc.sqlite_errorcode=code
    def fail(*args):raise exc
    with pytest.raises(sqlite3.OperationalError):
        review.transaction(fixture.db,time.monotonic()+1,fail)
    monkeypatch.setattr(ev,"_catch_up",fail)
    with pytest.raises(sqlite3.OperationalError):
        run(fixture)


def test_retry_rejects_changed_source_instead_of_committing(fixture,monkeypatch):
    original=ev.save_message
    failed=[]
    def change_after_write(*args):
        original(*args)
        if not failed:
            failed.append(True)
            raw=fixture.path.read_bytes()
            fixture.path.write_bytes(raw.replace(b"Final words",b"Other words"))
            raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ev,"save_message",change_after_write)
    with pytest.raises(native.Hold,match="source_batch_changed|source_boundary_changed"):
        run(fixture)
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==0
    assert fixture.db.execute("SELECT count(*) FROM codex_hook_completed").fetchone()[0]==0


@pytest.mark.parametrize("patch",[
    {"originator":"codex_cli_rs","source":"cli"},
    {"originator":"Codex Desktop","source":"exec"},
    {"originator":"codex_exec","source":"vscode"},
    {"parent_thread_id":TURN}, {"source":{"subagent":{}}},
])
def test_native_admit_rejects_origin_after_enrollment(fixture,patch):
    run(fixture,"SessionStart")
    enrollment=fixture.db.execute("SELECT * FROM codex_hook_enrollment").fetchone()
    write_source(fixture.path,**patch)
    with fixture.path.open("rb") as stream,pytest.raises(native.Hold,match="source_identity_mismatch"):
        native.admit(stream,enrollment,THREAD)


def test_stop_frontier_and_cutover_anchors_remain_required(fixture):
    run(fixture,"SessionStart")
    raw=fixture.path.read_bytes()
    fixture.path.write_bytes(raw.replace(b"fixture-account",b"fixture-ACCOUNT"))
    with pytest.raises(native.Hold):
        run(fixture)
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==0


def test_native_command_summary_and_wrapper_are_both_captured(fixture):
    rows=write_source(fixture.path,"codex_exec","exec")
    item=dict(type="CommandExecution",id="exec-"+"b"*32,command="echo fixture",
              parsed_cmd=[],aggregated_output="native command output",exit_code=0,
              status="completed",duration={"secs":1,"nanos":0})
    rows.insert(-1,dict(type="event_msg",payload=dict(type="item_completed",
                      thread_id=THREAD,turn_id=TURN,item=item)))
    fixture.path.write_bytes(b"".join((json.dumps(dict(r,timestamp=STAMP,ordinal=i))+"\n").encode()
                                      for i,r in enumerate(rows)))
    assert run(fixture)==("ok","completed")
    agent=fixture.db.execute("SELECT tool_calls FROM nodes WHERE speaker='agent' ORDER BY rowid DESC LIMIT 1").fetchone()
    summary=json.loads(agent[0])
    assert summary[0]["tool"]=="shell" and summary[0]["result_preview"]=="native command output"
    assert fixture.db.execute("SELECT count(*) FROM nodes WHERE kind='tool_call'").fetchone()[0]==2


def test_codex_secret_redaction_and_failed_redactor_rollback(fixture,monkeypatch):
    secret="sk-"+"SyntheticSecretValue09"*3
    raw=fixture.path.read_bytes().replace(b"Complete synthetic result",("output "+secret).encode())
    fixture.path.write_bytes(raw)
    assert run(fixture)==("ok","completed")
    data=json.dumps([dict(r) for r in fixture.db.execute("SELECT * FROM nodes")])
    assert secret not in data and "REDACTED" in data


@pytest.mark.parametrize("code,message,want",[
    (sqlite3.SQLITE_INTERRUPT,"opaque",True),
    (sqlite3.SQLITE_INTERRUPT | 512,"opaque",True),
    (sqlite3.SQLITE_IOERR,"interrupted",False),
    (None,"interrupted",True),(None,"query interrupted elsewhere",False),
    (sqlite3.SQLITE_BUSY,"opaque",False),
])
def test_interrupt_classification(code,message,want):
    exc=sqlite3.OperationalError(message)
    if code is not None:exc.sqlite_errorcode=code
    assert review.interrupt_error(exc)==want


def test_own_stop_progress_interrupt_is_partial_and_rolls_back(fixture,monkeypatch):
    from cairn import codex_hook
    monkeypatch.setattr(codex_hook,"CAIRN_HOME",fixture.home)
    monkeypatch.setattr(ev.sys,"stdin",SimpleNamespace(buffer=io.BytesIO(json.dumps(payload(fixture)).encode())))
    receipts=[];monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    original=ev.save_message
    def interrupted(db,*args):
        original(db,*args)
        db.set_progress_handler(lambda:1,1)
        db.execute("SELECT count(*) FROM nodes").fetchone()
    monkeypatch.setattr(ev,"save_message",interrupted)
    assert ev.main("Stop")==0
    assert receipts[-1][:2]==("partial","time_budget")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==0
    assert fixture.db.execute("SELECT count(*) FROM codex_hook_completed").fetchone()[0]==0
    monkeypatch.setattr(ev,"save_message",original)
    assert run(fixture)==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4


def test_catchup_progress_interrupt_preserves_own_committed_stop(fixture,monkeypatch):
    receipts=[];monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    def interrupted(db,*args):
        assert db.execute("SELECT count(*) FROM codex_hook_completed").fetchone()[0]==1
        db.set_progress_handler(lambda:1,1)
        db.execute("SELECT count(*) FROM nodes").fetchone()
    monkeypatch.setattr(ev,"_catch_up",interrupted)
    assert run(fixture)==("ok","completed")
    assert receipts[-1][:2]==("partial","catch_up_time_budget")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4
    assert run(fixture)==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4


def test_real_progress_interrupt_rolls_back_only_uncommitted_transaction(fixture):
    db=fixture.db
    db.execute("CREATE TABLE interrupt_fixture(value INTEGER)");db.commit()
    db.execute("INSERT INTO interrupt_fixture VALUES(1)");db.commit()
    attempts=[]
    def action():
        attempts.append(1)
        db.execute("INSERT INTO interrupt_fixture VALUES(2)")
        db.set_progress_handler(lambda:1,1)
        db.execute("SELECT sum(value) FROM interrupt_fixture").fetchone()
    with pytest.raises(sqlite3.OperationalError) as error:
        review.transaction(db,time.monotonic()+1,action)
    assert review.interrupt_error(error.value)
    assert attempts==[1] and not db.in_transaction
    assert [r[0] for r in db.execute("SELECT value FROM interrupt_fixture")]==[1]


@pytest.mark.parametrize("failure",[native.Hold("time_budget"),sqlite3.OperationalError("interrupted")])
def test_main_deadline_fallbacks_are_partial(fixture,monkeypatch,failure):
    from cairn import codex_hook
    monkeypatch.setattr(codex_hook,"CAIRN_HOME",fixture.home)
    monkeypatch.setattr(ev.sys,"stdin",SimpleNamespace(buffer=io.BytesIO(json.dumps(payload(fixture)).encode())))
    receipts=[];monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    def fail(*args):raise failure
    monkeypatch.setattr(ev,"capture",fail)
    assert ev.main("Stop")==0
    assert receipts[-1][:2]==("partial","time_budget")


def test_expired_catchup_reports_partial(fixture,monkeypatch):
    receipts=[];monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    ev.catch_up(fixture.db,"fixture",[],0,fixture.home,None)
    assert receipts[-1][:2]==("partial","catch_up_time_budget")


def verbatim(path):
    return "\\\\?\\" + str(path)


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
@pytest.mark.parametrize("origin,source",[("Codex Desktop","vscode"),("codex_exec","exec"),("codex-tui","cli")])
def test_verbatim_stop_enroll_policy_and_replay(fixture,origin,source):
    from cairn.capture_fence import canonical
    write_source(fixture.path,origin,source)
    raw=verbatim(fixture.path)
    # Reproduce Rust's emitted prefix and Python's unequal resolved namespaces.
    assert str(Path(raw).resolve(strict=True)).startswith("\\\\?\\")
    assert canonical(raw)==canonical(fixture.path)
    parsed=ev.transcript_path(dict(transcript_path=raw))
    assert parsed==fixture.path
    policy=ev.select_policy(fixture.db,canonical(raw))
    assert Path(policy["root"])==fixture.sources
    p=payload(fixture);p["transcript_path"]=raw
    assert run(fixture,value=p)==("ok","completed")
    enrollment=fixture.db.execute("SELECT path FROM codex_hook_enrollment").fetchone()
    assert enrollment[0]==str(canonical(fixture.path))
    assert run(fixture)==("ok","completed")
    assert run(fixture,value=p)==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
def test_verbatim_enroll_direct_after_canonical_gate(fixture):
    from cairn.capture_fence import CaptureFence,canonical
    write_source(fixture.path,"codex_exec","exec")
    path=canonical(verbatim(fixture.path))
    policy=ev.select_policy(fixture.db,path)
    with CaptureFence(fixture.home,deadline=time.monotonic()+2) as fence,path.open("rb") as stream:
        review.transaction(fixture.db,time.monotonic()+2,
            lambda:ev.enroll(fixture.db,stream,path,THREAD,policy,home=fixture.home,fence=fence))
    row=fixture.db.execute("SELECT * FROM codex_hook_enrollment").fetchone()
    with path.open("rb") as stream:native.admit(stream,row,THREAD)
    assert row["path"]==str(fixture.path)


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
def test_verbatim_policy_root_and_source_match(fixture):
    fixture.db.execute("UPDATE codex_hook_policy SET root=?", (verbatim(fixture.sources),))
    fixture.db.commit()
    p=payload(fixture);p["transcript_path"]=verbatim(fixture.path)
    assert run(fixture,value=p)==("ok","completed")


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
def test_verbatim_locate_existing_and_archived(fixture,tmp_path):
    from cairn.codex_source import locate
    from cairn.capture_fence import canonical
    raw=verbatim(fixture.path)
    roots=[canonical(verbatim(fixture.sources))]
    assert locate(raw,THREAD,roots,time.monotonic()+1)==canonical(fixture.path)
    archive=tmp_path/"archived_sessions";archive.mkdir()
    moved=archive/fixture.path.name
    fixture.path.replace(moved)
    roots.append(canonical(verbatim(archive)))
    assert locate(raw,THREAD,roots,time.monotonic()+1)==canonical(moved)


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
@pytest.mark.parametrize("private",["none","normal","verbatim"])
def test_verbatim_fixture_checks(fixture,monkeypatch,private):
    root=fixture.home.parent
    (root/"CODEX_EVENT_FIXTURE").touch()
    monkeypatch.setenv("CAIRN_CODEX_EVENT_FIXTURE",verbatim(root))
    p=payload(fixture);p["transcript_path"]=verbatim(fixture.path)
    monkeypatch.setattr(ev.sys,"stdin",SimpleNamespace(buffer=io.BytesIO(json.dumps(p).encode())))
    receipts=[];monkeypatch.setattr(ev,"record",lambda home,*args:receipts.append(args))
    expected=None if private=="none" else fixture.path if private=="normal" else Path(verbatim(fixture.path))
    assert ev.main("Stop",private_transcript=expected,private_session=THREAD)==0
    assert receipts[-1][:2]==("ok","completed")
    assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==4


@pytest.mark.skipif(os.name!="nt",reason="Windows native path namespace")
@pytest.mark.parametrize("shape",[
    "device","unc","globalroot","volume","pipe","nt","double_nt","relative_drive",
    "traversal","ordinary_traversal","dot","trailing_dot","trailing_space",
    "ads","reserved","forward_verbatim","doubled_separator",
])
def test_unsafe_windows_names_rejected_before_filesystem_probe(fixture,monkeypatch,shape):
    from cairn.capture_fence import canonical,FenceHeld
    from cairn.codex_source import locate
    drive=fixture.path.drive
    forms={
      "device":"\\\\.\\"+str(fixture.path),
      "unc":"\\\\?\\UNC\\fixture-server\\share\\"+fixture.path.name,
      "globalroot":"\\\\?\\GLOBALROOT\\Device\\HarddiskVolume1\\"+fixture.path.name,
      "volume":"\\\\?\\Volume{11111111-2222-3333-4444-555555555555}\\"+fixture.path.name,
      "pipe":"\\\\?\\pipe\\"+fixture.path.name,
      "nt":"\\??\\"+str(fixture.path),
      "double_nt":"\\\\??\\"+str(fixture.path),
      "relative_drive":"\\\\?\\"+drive+fixture.path.name,
      "traversal":verbatim(fixture.sources)+"\\..\\"+fixture.path.name,
      "ordinary_traversal":str(fixture.sources)+"\\..\\"+fixture.path.name,
      "dot":verbatim(fixture.sources)+"\\.\\"+fixture.path.name,
      "trailing_dot":verbatim(fixture.sources)+".\\"+fixture.path.name,
      "trailing_space":verbatim(fixture.sources)+" \\"+fixture.path.name,
      "ads":verbatim(fixture.sources)+"\\data:"+fixture.path.name,
      "reserved":verbatim(fixture.sources)+"\\NUL\\"+fixture.path.name,
      "forward_verbatim":verbatim(fixture.path).replace("\\","/"),
      "doubled_separator":verbatim(fixture.sources)+"\\\\"+fixture.path.name,
    }
    value=forms[shape]
    def probe(*args,**kw):pytest.fail("unsafe namespace reached a filesystem probe")
    monkeypatch.setattr(Path,"exists",probe)
    monkeypatch.setattr(Path,"is_file",probe)
    monkeypatch.setattr(Path,"lstat",probe)
    for operation in (lambda:canonical(value),lambda:ev.transcript_path({"transcript_path":value}),
                      lambda:locate(value,THREAD,[],time.monotonic()+1)):
        with pytest.raises(FenceHeld,match="capture_fence_path"):operation()


@pytest.mark.skipif(os.name!="nt",reason="Windows junction reparse point")
def test_verbatim_real_junction_rejected_and_target_unchanged(fixture,tmp_path):
    import _winapi
    from cairn.capture_fence import canonical,FenceHeld
    from cairn.codex_source import locate
    link=tmp_path/"junction"
    assert fixture.sources.resolve().is_relative_to(tmp_path.resolve())
    assert link.parent.resolve()==tmp_path.resolve()
    before=fixture.path.read_bytes()
    _winapi.CreateJunction(str(fixture.sources),str(link))
    try:
        assert link.lstat().st_file_attributes & 0x400
        alias=link/fixture.path.name
        for raw in (str(alias),verbatim(alias)):
            with pytest.raises(FenceHeld,match="capture_fence_reparse"):canonical(raw)
            with pytest.raises(FenceHeld,match="capture_fence_reparse"):
                locate(raw,THREAD,[fixture.sources],time.monotonic()+1)
            p=payload(fixture);p["transcript_path"]=raw
            with pytest.raises(FenceHeld,match="capture_fence_reparse"):run(fixture,value=p)
        assert fixture.db.execute("SELECT count(*) FROM nodes").fetchone()[0]==0
        assert fixture.path.read_bytes()==before
    finally:
        # Remove only this synthetic junction, never recurse into its target.
        link.rmdir()


@pytest.mark.skipif(os.name!="nt",reason="Windows reparse point attributes")
@pytest.mark.parametrize("phase",["leaf_before","ancestor_before","leaf_after","ancestor_after"])
def test_reparse_checks_preserved_before_and_after_resolution(fixture,monkeypatch,phase):
    from cairn.capture_fence import canonical,FenceHeld
    original_lstat=Path.lstat;original_resolve=Path.resolve
    resolved=[False]
    target=fixture.path if phase.startswith("leaf") else fixture.sources
    def resolve(path,*args,**kwargs):
        result=original_resolve(path,*args,**kwargs)
        resolved[0]=True
        return result
    def lstat(path,*args,**kwargs):
        result=original_lstat(path,*args,**kwargs)
        if path==target and (phase.endswith("before") or resolved[0]):
            return SimpleNamespace(st_file_attributes=result.st_file_attributes | 0x400)
        return result
    monkeypatch.setattr(Path,"resolve",resolve)
    monkeypatch.setattr(Path,"lstat",lstat)
    with pytest.raises(FenceHeld,match="capture_fence_reparse"):
        canonical(verbatim(fixture.path))


@pytest.mark.skipif(os.name!="nt",reason="Windows extended-length drive path")
def test_verbatim_long_drive_path_stays_canonical(fixture):
    from cairn.capture_fence import canonical
    nested=fixture.sources
    while len(str(nested/fixture.path.name))<320:
        nested=nested/("long-segment-"+"a"*30)
    Path(verbatim(nested)).mkdir(parents=True)
    target=nested/fixture.path.name
    write_source(Path(verbatim(target)),"codex_exec","exec")
    assert canonical(verbatim(target))==canonical(target)
    p=payload(fixture);p["transcript_path"]=verbatim(target)
    assert run(fixture,value=p)==("ok","completed")
    assert fixture.db.execute("SELECT path FROM codex_hook_enrollment").fetchone()[0]==str(canonical(target))
