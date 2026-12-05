"""Exercise the real Stop/SQLite path with a live-shaped Claude failure envelope."""
import copy
import io
import json
import sys
import uuid

import pytest

from cairn import capture, pending, turn_hook
from test_capture_mid_turn import _stop, _ts, agent, cursor, iso, owner, turns
from test_native_tool_binding import NATIVE, SID, post, source_call


OTHER = "toolu_02Bx5CL8d9KwEq73jJ8gY4Nx"


def result(call, content="Exit code 3", **metadata):
    block = call["message"]["content"][0]
    return dict(type="user", uuid=str(uuid.uuid4()), sessionId=SID,
                timestamp=_ts(5), isSidechain=False, sourceToolAssistantUUID=call["uuid"],
                message={"role":"user","content":[{"type":"tool_result","tool_use_id":block["id"],
                                                   "is_error":True,"content":content}]}, **metadata)


def group(*middle):
    return [owner(str(uuid.uuid4()), "Please run the fixture."),
            *middle, agent(str(uuid.uuid4()), "Finished checking this turn.", sec=10)]


def saved(path):
    return json.loads(turns(path, "agent")[-1]["tool_calls"] or "[]")


@pytest.mark.parametrize(("name","payload","error"), [
    ("Bash", {"command":"exit 3"}, "Exit code 3"),
    ("Edit", {"old_string":"absent"}, "<tool_use_error>Text not found</tool_use_error>"),
    ("Read", {"file_path":"fixture.txt"}, [{"type":"text", "text":"Timed out"}]),
])
def test_failed_event_is_bound_once(tmp_path, monkeypatch, name, payload, error):
    call = source_call(name=name, payload=payload)
    failure = result(call,error)
    entries = group(call,failure)
    _stop(tmp_path,monkeypatch,entries)
    row, = saved(tmp_path)
    assert (row["tool"],row["tool_use_id"],row["source"],row["outcome"]) == (name,NATIVE,"transcript","failed")
    assert row["id_binding"]=="bound" and row["result_uuid"]==failure["uuid"]
    assert row["input"]["value"]==payload and row["output"]["status"] in ("full","partial")
    assert row["preview"]==(error if isinstance(error,str) else error[0]["text"])
    assert uuid.UUID(row["observation_id"]).version==4
    _stop(tmp_path,monkeypatch,entries)
    assert saved(tmp_path)==[row] and len(turns(tmp_path,"agent"))==1
    assert cursor(tmp_path)["uuid"]==entries[-1]["uuid"] and not cursor(tmp_path)["held"]
    assert not pending.claim_files(SID) and not pending.buffer_path(SID).exists()


@pytest.mark.parametrize("kind", ["success","truthy","orphan","filtered","bookkeeping","sidecall","sideresult",
                                  "foreign","wrong source","origin","success then fail","fail then success",
                                  "disputed input","disputed result","result before call","other turn","late result"])
def test_do_not_infer_failure(tmp_path,monkeypatch,kind):
    name={"filtered":"mcp__CAIRN__cairn_read","bookkeeping":"TodoWrite"}.get(kind,"Bash")
    c=source_call(name=name)
    r=result(c)
    blocks=[c,r]
    if kind=="success": r["message"]["content"][0].pop("is_error")
    if kind=="truthy": r["message"]["content"][0]["is_error"]=1
    if kind=="orphan": blocks=[c]
    if kind=="sidecall": c["isSidechain"]=True
    if kind=="sideresult": r["isSidechain"]=True
    if kind=="foreign": r["sessionId"]="other"
    if kind=="wrong source": r["sourceToolAssistantUUID"]=str(uuid.uuid4())
    if kind=="origin": r["origin"]={"kind":"peer"}
    if kind in ("success then fail","fail then success"):
        success=result(c,"ok")
        success["message"]["content"][0]["is_error"]=False
        blocks=[c,success,r] if kind=="success then fail" else [c,r,success]
    if kind=="disputed input": blocks.insert(1,source_call(payload={"command":"different"}))
    if kind=="disputed result": blocks.append(result(c,"different"))
    if kind=="result before call": blocks=[r,c]
    if kind=="other turn": blocks.insert(1,owner(str(uuid.uuid4()),"Next turn",sec=4))
    entries=group(*blocks)
    if kind=="late result": entries=group(c)+[r]
    _stop(tmp_path,monkeypatch,entries)
    assert not saved(tmp_path)


@pytest.mark.parametrize("order", ["success first","failure first"])
def test_mixed_turn_preserves_call_order(tmp_path,monkeypatch,order):
    success,failed=source_call(),source_call(ident=OTHER)
    calls=[success,failed] if order=="success first" else [failed,success]
    post(monkeypatch)
    _stop(tmp_path,monkeypatch,group(*calls,result(failed)))
    rows=saved(tmp_path)
    assert [r["tool_use_id"] for r in rows]==[c["message"]["content"][0]["id"] for c in calls]
    assert sum(r.get("outcome")=="failed" for r in rows)==1


@pytest.mark.parametrize("mismatch", [False,True])
def test_existing_observation_wins_even_if_unbound(tmp_path,monkeypatch,mismatch):
    post(monkeypatch)
    c=source_call(payload={"command":"other"} if mismatch else None)
    _stop(tmp_path,monkeypatch,group(c,result(c)))
    row,=saved(tmp_path)
    assert row.get("source")!="transcript"
    assert row["id_binding"]==("unbound:input_mismatch" if mismatch else "bound")


def test_error_redaction_and_preview_caps(tmp_path,monkeypatch):
    c=source_call(payload={"command":"word "*14000, "api_key":"private-fixture-value"})
    _stop(tmp_path,monkeypatch,group(c,result(c,"error "+OTHER+" details"*100)))
    r,=saved(tmp_path)
    assert "private-fixture-value" not in json.dumps(r) and OTHER not in json.dumps(r)
    assert r["input"]["status"]=="partial" and "value" not in r["input"]
    assert r["preview_truncated"] and r["output"]["status"]=="partial" and len(r["preview"])<=500
    assert "[REDACTED:HIGH_ENTROPY]" in r["preview"]


def test_explicit_denial_stores_no_payload(tmp_path,monkeypatch):
    c=source_call(payload={"command":"PRIVATE_DENIED_FIXTURE"})
    r=result(c,"PRIVATE_DENIED_OUTPUT",permissionDecision={"decision":"reject"})
    _stop(tmp_path,monkeypatch,group(c,r))
    row,=saved(tmp_path)
    assert row["failure_kind"]=="permission_denied" and row["tool_use_id"]==NATIVE
    assert "PRIVATE_DENIED" not in json.dumps(row)
    assert all(row[k]["reason"]=="permission_denied" for k in ("input","output"))


def test_duplicate_result_is_one_call(tmp_path,monkeypatch):
    c=source_call()
    _stop(tmp_path,monkeypatch,group(c,result(c),result(c)))
    assert len(saved(tmp_path))==1


@pytest.mark.parametrize("message", [
    "Permission for this action was denied. PRIVATE_DENIED_MESSAGE",
    "Permission for this command was denied by a built-in Claude Code safety check, not by the user. PRIVATE_DENIED_MESSAGE",
    "Permission to use Bash has been denied. PRIVATE_DENIED_MESSAGE",
    [{"type": "text", "text": "The user doesn't want to proceed with this tool use. PRIVATE_DENIED_MESSAGE"}],
])
def test_text_only_denial_withholds_both_payloads(tmp_path, monkeypatch, message):
    call = source_call(payload={"command": "PRIVATE_DENIED_ARGUMENT"})
    _stop(tmp_path, monkeypatch, group(call, result(call, message)))
    row, = saved(tmp_path)
    assert row["failure_kind"] == "permission_denied"
    assert row["tool_use_id"] == NATIVE and "PRIVATE_DENIED" not in json.dumps(row)
    assert all(row[k]["reason"] == "permission_denied" for k in ("input", "output"))


def test_ordinary_error_mentioning_denial_keeps_safe_evidence(tmp_path, monkeypatch):
    call = source_call(payload={"command": "fixture"})
    message = "The fixture read failed: Permission for this action was denied."
    _stop(tmp_path, monkeypatch, group(call, result(call, message)))
    row, = saved(tmp_path)
    assert "failure_kind" not in row and row["input"]["value"] == {"command": "fixture"}
    assert row["preview"] == message


def test_result_may_link_to_identical_reemission(tmp_path,monkeypatch):
    first=source_call()
    second=copy.deepcopy(first)
    second["uuid"]=str(uuid.uuid4())
    _stop(tmp_path,monkeypatch,group(first,second,result(second)))
    row,=saved(tmp_path)
    assert row["tool_use_id"]==NATIVE


def test_retry_after_partial_save(tmp_path,monkeypatch):
    c=source_call()
    entries=group(c,result(c))
    real=capture.write_turn
    def interrupted(text,*args,**kw):
        if kw.get("tool_calls"):
            raise OSError("fixture write interrupted")
        return real(text,*args,**kw)
    monkeypatch.setattr(capture,"write_turn",interrupted)
    _stop(tmp_path,monkeypatch,entries)
    assert cursor(tmp_path)["fails"]==1
    monkeypatch.setattr(capture,"write_turn",real)
    _stop(tmp_path,monkeypatch,entries)
    assert len(saved(tmp_path))==1 and cursor(tmp_path)["fails"]==0


def test_incomplete_tail_waits(tmp_path,monkeypatch):
    c=source_call()
    entries=group(c,result(c))
    p=tmp_path/"partial.jsonl"
    p.write_text("\n".join(map(json.dumps,entries))+'\n{"type":',encoding="utf8")
    monkeypatch.setattr(sys,"stdin",io.StringIO(json.dumps({"session_id":SID,"transcript_path":str(p)})))
    with pytest.raises(SystemExit): turn_hook.main()
    _stop(tmp_path,monkeypatch,entries)
    assert len(saved(tmp_path))==1 and cursor(tmp_path)["held"]==[]


def test_completed_reply_closes_pre_install_failures(tmp_path, monkeypatch):
    from cairn import tool_evidence
    call = source_call()
    prior = group(call, result(call))
    with monkeypatch.context() as baseline:
        baseline.setattr(tool_evidence, "failed_results", lambda *args: {})
        _stop(tmp_path, baseline, prior)
    assert not saved(tmp_path)
    _stop(tmp_path, monkeypatch, prior + [agent(str(uuid.uuid4()), "Later reply.", sec=12)])
    assert len(turns(tmp_path, "agent")) == 2 and not saved(tmp_path)


@pytest.mark.parametrize("fields", [{"sessionId": "foreign"}, {"isSidechain": True}])
def test_failure_cannot_attach_to_foreign_final(tmp_path, monkeypatch, fields):
    call = source_call()
    entries = group(call, result(call))
    entries[-1].update(fields)
    _stop(tmp_path, monkeypatch, entries)
    assert not saved(tmp_path)
