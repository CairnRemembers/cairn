
"""Antigravity full capture, Phase 5a evidence, replay, privacy and budget tests."""
import json
import time

import pytest
from cairn import antigravity_hook as ag, redact
from test_antigravity_hook import vault, _row, _transcript

CID="11111111-2222-3333-4444-555555555555"


def call(name="read_file",args=None):
    return {"name":name,"args":args if args is not None else {"path":"fixture.txt"}}


def rows():
    return [
      _row(0,"USER_INPUT","User words "*1200,source="USER_EXPLICIT"),
      _row(1,"PLANNER_RESPONSE",tool_calls=[call(),call("run_command",{"command":"echo fixture"})]),
      _row(2,"GENERIC","full file result"),
      dict(_row(3,"GENERIC","command diagnostic"),status="ERROR",error="synthetic failure"),
      _row(4,"PLANNER_RESPONSE",tool_calls=[call("list_dir")]),
      _row(5,"GENERIC","second round result"),
      dict(_row(6,"PLANNER_RESPONSE","Agent words "*1300,model="fixture-gemini"),
           input_tokens=321,output_tokens=87,cache_read_tokens=44),
    ]


def setup(tmp_path,data=None):
    cid,tp=_transcript(tmp_path,rows() if data is None else data)
    return {"conversationId":cid,"transcriptPath":str(tp)},tp.with_name("transcript_full.jsonl")


def nodes(vault):
    return vault.conn.execute("SELECT * FROM nodes ORDER BY rowid").fetchall()


def append(path,data):
    with path.open("a",encoding="utf-8") as stream:
        for row in data:
            stream.write(json.dumps(row)+"\n")


def test_multiround_full_text_tools_results_tokens_and_replay(tmp_path,vault):
    p,path=setup(tmp_path)
    assert ag.capture(p,time.perf_counter()+5,vault)==2
    user,agent=nodes(vault)
    assert ("User words "*1200).strip() in user["episodic_text"]
    assert "Agent words "*1300 in agent["episodic_text"]
    assert len(agent["output_preview"])==ag.TRUNC_PREVIEW
    assert (agent["tokens_in"],agent["tokens_out"],agent["tokens_cache_read"])==(321,87,44)
    tools=json.loads(agent["tool_calls"])
    assert [t["tool"] for t in tools]==["read_file","run_command","list_dir"]
    assert [t["result_step"] for t in tools]==[2,3,5]
    assert tools[0]["output"]["value"]=="full file result"
    assert tools[1]["status"]=="ERROR" and tools[1]["is_error"] is True
    assert tools[1]["output"]["value"]["error"]=="synthetic failure"
    for tool in tools:
        assert {"tool","query","preview","input","output","latency_ms","result_count"} <= tool.keys()
        assert tool["input"]["status"]==tool["output"]["status"]=="full"
    assert ag.capture(p,time.perf_counter()+5,vault)==0
    assert len(nodes(vault))==2


def test_visible_commentary_with_tools_and_final_both_kept(tmp_path,vault):
    data=rows();data[1]["content"]="Inspecting now."
    p,_=setup(tmp_path,data)
    assert ag.capture(p,1e18,vault)==3
    user,commentary,final=nodes(vault)
    assert "Inspecting now." in commentary["episodic_text"]
    assert len(json.loads(commentary["tool_calls"]))==2
    assert len(json.loads(final["tool_calls"]))==1


def test_tool_only_stop_defers_and_resumes_without_loss(tmp_path,vault):
    data=rows()
    p,path=setup(tmp_path,data[:6])
    assert ag.capture(p,1e18,vault)==1
    assert ag.capture(p,1e18,vault)==0
    append(path,data[6:])
    assert ag.capture(p,1e18,vault)==1
    assert len(json.loads(nodes(vault)[1]["tool_calls"]))==3
    assert ag.capture(p,1e18,vault)==0


def test_new_user_closes_tool_only_response(tmp_path,vault):
    p,path=setup(tmp_path,rows()[:6]+[_row(6,"USER_INPUT","next request",source="USER_EXPLICIT")])
    assert ag.capture(p,1e18,vault)==3
    assert len(json.loads(nodes(vault)[1]["tool_calls"]))==3
    assert ag.capture(p,1e18,vault)==0


def test_partial_result_tail_resumes_visible_response(tmp_path,vault):
    data=rows()[:3];data[1]["content"]="Two calls."
    p,path=setup(tmp_path,data)
    assert ag.capture(p,1e18,vault)==1
    append(path,[rows()[3]])
    assert ag.capture(p,1e18,vault)==1
    assert len(json.loads(nodes(vault)[1]["tool_calls"]))==2
    assert ag.capture(p,1e18,vault)==0


def test_result_cannot_cross_unknown_step_or_wrong_source(tmp_path,vault):
    data=rows();data[2]["source"]="USER_EXPLICIT"
    p,_=setup(tmp_path,data)
    ag.capture(p,1e18,vault)
    tools=json.loads(nodes(vault)[1]["tool_calls"])
    assert tools[0]["status"]=="MISSING"
    assert tools[0]["output"]["status"]=="withheld"
    assert "full file result" not in nodes(vault)[1]["tool_calls"]


def test_background_completion_attaches_once_after_reopen(tmp_path,vault):
    task=CID+"/task-9"
    data=[_row(0,"USER_INPUT","start command",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call("run_command")]),
          _row(2,"GENERIC","Tool is running as a background task with task id: "+task),
          _row(3,"PLANNER_RESPONSE","Standing by.")]
    p,path=setup(tmp_path,data)
    assert ag.capture(p,1e18,vault)==2
    append(path,[_row(4,"SYSTEM_MESSAGE",
        '<message sender='+task+'>Task id "'+task+'" finished with result:\nCommand exited with code 0.\nfixture output</message>',
        source="SYSTEM")])
    assert ag.capture(p,1e18,vault)==1
    record=json.loads(nodes(vault)[-1]["tool_calls"])[0]
    assert record["task_id"]==task and record["source"]=="antigravity-background-completion"
    assert "fixture output" in record["output"]["value"]
    assert ag.capture(p,1e18,vault)==0


def test_skip_policy_matches_claude(tmp_path,vault):
    from cairn.hook import skip_tool
    names=["read_file","mcp__cairn__cairn_note","TodoWrite"]
    data=[_row(0,"USER_INPUT","check",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call(n) for n in names])]
    data.extend(_row(i+2,"GENERIC","result") for i in range(3))
    data.append(_row(5,"PLANNER_RESPONSE","done"))
    p,_=setup(tmp_path,data);ag.capture(p,1e18,vault)
    assert [t["tool"] for t in json.loads(nodes(vault)[1]["tool_calls"])]==[n for n in names if not skip_tool(n)]


def test_redacts_full_text_and_structured_tool_evidence(tmp_path,vault):
    secret="sk-"+"fixturePrivateValue09"*3
    data=rows()
    data[0]["content"]="user "+secret
    data[1]["tool_calls"][0]["args"]={"api_key":secret,"path":"fixture.txt"}
    data[2]["content"]="output "+secret
    data[6]["content"]="agent "+secret
    p,_=setup(tmp_path,data);ag.capture(p,1e18,vault)
    stored=json.dumps([dict(r) for r in nodes(vault)])
    assert secret not in stored
    assert "REDACTED" in stored


def test_redactor_failure_rolls_back_and_recovers(tmp_path,vault,monkeypatch):
    p,_=setup(tmp_path)
    original=redact.scrub
    def fail(value):raise RuntimeError("synthetic unavailable redactor")
    monkeypatch.setattr(redact,"scrub",fail)
    with pytest.raises(RuntimeError):
        ag.capture(p,1e18,vault)
    assert not nodes(vault) and not vault.conn.in_transaction
    monkeypatch.setattr(redact,"scrub",original)
    assert ag.capture(p,1e18,vault)==2


def test_explicit_redaction_optout_includes_tools(tmp_path,vault,monkeypatch):
    monkeypatch.setenv("CAIRN_NO_REDACT","1")
    secret="sk-"+"fixturePrivateValue09"*3
    data=rows();data[1]["tool_calls"][0]["args"]={"api_key":secret}
    data[2]["content"]=secret;data[6]["content"]=secret
    p,_=setup(tmp_path,data);ag.capture(p,1e18,vault)
    record=json.loads(nodes(vault)[1]["tool_calls"])[0]
    assert record["input"]["value"]["api_key"]==secret
    assert record["output"]["value"]==secret
    assert secret in nodes(vault)[1]["episodic_text"]


def test_checkpoint_skips_large_already_captured_prefix(tmp_path,vault,monkeypatch):
    data=[_row(0,"USER_INPUT","large initial turn",source="USER_EXPLICIT")]
    data.extend(_row(i,"SYSTEM_MESSAGE","metadata "*500,source="SYSTEM") for i in range(1,2001))
    data.append(_row(2001,"PLANNER_RESPONSE","done"))
    p,path=setup(tmp_path,data)
    started=time.perf_counter()
    assert ag.capture(p,started+ag.STOP_BUDGET_SEC-.5,vault)==2
    assert time.perf_counter()-started<ag.STOP_BUDGET_SEC
    original=ag._rows;offsets=[]
    def observed(path,offset=0,deadline=float("inf")):
        offsets.append(offset);yield from original(path,offset,deadline)
    monkeypatch.setattr(ag,"_rows",observed)
    assert ag.capture(p,time.perf_counter()+1,vault)==0
    assert offsets==[path.stat().st_size]


def test_torn_tail_not_consumed(tmp_path,vault):
    p,path=setup(tmp_path,rows()[:1])
    partial=json.dumps(_row(1,"PLANNER_RESPONSE","new reply"))
    with path.open("a",encoding="utf-8") as out:out.write(partial[:30])
    assert ag.capture(p,1e18,vault)==1
    with path.open("a",encoding="utf-8") as out:out.write(partial[30:]+"\n")
    assert ag.capture(p,1e18,vault)==1


@pytest.mark.parametrize("corruption",["shrink","replace","boundary"])
def test_changed_source_checkpoint_fails_closed(tmp_path,vault,corruption):
    p,path=setup(tmp_path);ag.capture(p,1e18,vault)
    raw=path.read_bytes()
    if corruption=="replace":
        new=path.with_suffix(".new");new.write_bytes(raw);new.replace(path)
    elif corruption=="shrink":path.write_bytes(raw[:20])
    else:path.write_bytes(raw.replace(b"Agent words",b"Other words"))
    with pytest.raises(ValueError,match="captured transcript"):
        ag.capture(p,1e18,vault)
    assert len(nodes(vault))==2


def test_mute_file_and_budget_no_new_writes(tmp_path,vault):
    p,_=setup(tmp_path)
    ag.CAIRN_HOME.mkdir(exist_ok=True);(ag.CAIRN_HOME/"CAPTURE_OFF").touch()
    assert ag.capture(p,1e18,vault)==0
    (ag.CAIRN_HOME/"CAPTURE_OFF").unlink()
    assert ag.capture(p,time.perf_counter()-1,vault)==0
    assert not nodes(vault)


def test_read_api_full_text_contract(tmp_path,vault,monkeypatch):
    from cairn import mcp_server
    p,_=setup(tmp_path);ag.capture(p,1e18,vault)
    agent=nodes(vault)[1]
    monkeypatch.setattr(mcp_server,"_vault",lambda:vault)
    # Direct renderer under an isolated DB; never call the live MCP endpoint.
    text=mcp_server._tool_read({"ids":[agent["id"]],"max_chars":40000})
    assert "Agent words "*1300 in text


def test_token_usage_includes_tool_only_rounds(tmp_path,vault):
    data=rows()
    data[1].update(input_tokens=10,output_tokens=2,cache_read_tokens=3)
    data[4].update(input_tokens=20,output_tokens=4,cache_read_tokens=5)
    p,_=setup(tmp_path,data);ag.capture(p,1e18,vault)
    agent=nodes(vault)[1]
    assert (agent["tokens_in"],agent["tokens_out"],agent["tokens_cache_read"])==(351,93,52)


def test_malformed_interval_does_not_pair_or_advance(tmp_path,vault):
    p,path=setup(tmp_path,rows()[:2])
    with path.open("a",encoding="utf-8") as stream:stream.write("[]\n")
    append(path,rows()[2:])
    assert ag.capture(p,1e18,vault)==1
    assert ag.capture(p,1e18,vault)==0
    assert len(nodes(vault))==1


def test_background_completion_in_same_transcript_before_final_keeps_all_tools(tmp_path,vault):
    task=CID+"/task-8"
    data=[_row(0,"USER_INPUT","command",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call("run_command")]),
          _row(2,"GENERIC","Tool is running as a background task with task id: "+task),
          _row(3,"SYSTEM_MESSAGE",'<message sender='+task+'>Task id "'+task+'" finished with result: fixture</message>',source="SYSTEM"),
          _row(4,"PLANNER_RESPONSE","done")]
    p,_=setup(tmp_path,data)
    assert ag.capture(p,1e18,vault)==3
    tools=[t for node in nodes(vault) for t in json.loads(node["tool_calls"] or "[]")]
    assert len(tools)==2
    assert [t["source"] for t in tools]==["antigravity-transcript","antigravity-background-completion"]
    assert ag.capture(p,1e18,vault)==0


def test_capped_runner_is_fail_open(monkeypatch):
    import io
    monkeypatch.setattr(ag,"_read_payload",lambda:{})
    monkeypatch.setattr(ag,"_run_capped",lambda fn,cap:(False,{}))
    reasons=[]
    monkeypatch.setattr(ag,"_debug",reasons.append)
    assert ag.run_hook("stop")=="{}"
    assert reasons==["capture still running at cap — exited, resumes next turn"]


def test_legacy_heavy_history_skips_evidence_and_creates_checkpoint(tmp_path,vault,monkeypatch,record_property):
    from cairn.vault import MicroNode
    from cairn import tool_evidence, hook
    data=[];legacy=[]
    heavy="Historical synthetic output. "*1400
    for turn in range(100):
        step=turn*5
        data.extend([_row(step,"USER_INPUT","old request",source="USER_EXPLICIT"),
                     _row(step+1,"PLANNER_RESPONSE",tool_calls=[call(),call("run_command")]),
                     _row(step+2,"GENERIC",heavy),_row(step+3,"GENERIC",heavy),
                     _row(step+4,"PLANNER_RESPONSE","old reply")])
        legacy.extend([step,step+4])
    data.extend([_row(500,"USER_INPUT","new request",source="USER_EXPLICIT"),
                 _row(501,"PLANNER_RESPONSE","new reply")])
    p,path=setup(tmp_path,data)
    for step in legacy:
        vault.write(MicroNode(session="antigravity-"+CID,kind="conversation_turn",
                    query="legacy",tags=[f"step:{step}"]),commit=False)
    vault.conn.commit()
    def forbidden(*args,**kw):pytest.fail("historical tools entered evidence/redaction work")
    monkeypatch.setattr(ag,"_tool",forbidden)
    monkeypatch.setattr(hook,"tool_record",forbidden)
    monkeypatch.setattr(tool_evidence,"evidence",forbidden)
    started=time.perf_counter()
    assert ag.capture(p,started+1,vault)==2
    elapsed=time.perf_counter()-started
    record_property("legacy_catchup_seconds",elapsed)
    record_property("legacy_transcript_bytes",path.stat().st_size)
    assert elapsed<1
    assert any(t.startswith("ag-offset:") for t in json.loads(nodes(vault)[-1]["tags"]))
    assert ag._captured(vault,"antigravity-"+CID,path)[1]==path.stat().st_size
    assert ag.capture(p,time.perf_counter()+1,vault)==0


def test_legacy_done_holes_still_capture_missing_turn(tmp_path,vault,monkeypatch):
    from cairn.vault import MicroNode
    data=rows()
    # Later legacy nodes cannot authorize skipping an earlier missing reply.
    data.append(_row(7,"USER_INPUT","later user",source="USER_EXPLICIT"))
    p,_=setup(tmp_path,data)
    for step in (0,7):
        vault.write(MicroNode(session="antigravity-"+CID,kind="conversation_turn",
                    query="legacy",tags=[f"step:{step}"]))
    assert ag.capture(p,1e18,vault)==1
    assert len(json.loads(nodes(vault)[-1]["tool_calls"]))==3


def test_legacy_background_identity_is_lightweight_but_completion_is_captured(tmp_path,vault,monkeypatch):
    from cairn.vault import MicroNode
    task=CID+"/task-10"
    data=[_row(0,"USER_INPUT","old",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call("run_command")]),
          _row(2,"GENERIC","Tool is running as a background task with task id: "+task),
          _row(3,"PLANNER_RESPONSE","Standing by."),
          _row(4,"SYSTEM_MESSAGE",'<message sender='+task+'>Task id "'+task+'" finished with result: complete</message>',source="SYSTEM")]
    p,_=setup(tmp_path,data)
    for step in (0,3):
        vault.write(MicroNode(session="antigravity-"+CID,kind="conversation_turn",
                    query="legacy",tags=[f"step:{step}"]))
    original=ag._tool;seen=[]
    def observed(call,result,*args):
        seen.append(result["step_index"]);return original(call,result,*args)
    monkeypatch.setattr(ag,"_tool",observed)
    assert ag.capture(p,1e18,vault)==1
    assert seen==[4]
    assert json.loads(nodes(vault)[-1]["tool_calls"])[0]["task_id"]==task


def test_fifty_new_tools_use_one_evidence_pass_per_field(tmp_path,vault,monkeypatch,record_property):
    from cairn import tool_evidence, hook
    data=[_row(0,"USER_INPUT","new heavy turn",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call("run_command",{"command":"fixture"}) for _ in range(50)])]
    data.extend(_row(i+2,"GENERIC","New synthetic output. "*450) for i in range(50))
    data.append(_row(52,"PLANNER_RESPONSE","finished all tools"))
    p,_=setup(tmp_path,data)
    original=tool_evidence.evidence;counts=[]
    def observed(value,**kw):
        counts.append(1);return original(value,**kw)
    monkeypatch.setattr(tool_evidence,"evidence",observed)
    monkeypatch.setattr(hook,"tool_record",lambda *a:pytest.fail("redundant hook tool_record path"))
    started=time.perf_counter()
    assert ag.capture(p,started+ag.STOP_BUDGET_SEC-.5,vault)==2
    elapsed=time.perf_counter()-started
    record_property("new_50_tool_seconds",elapsed)
    assert elapsed<ag.STOP_BUDGET_SEC-.5
    assert len(counts)==100
    assert len(json.loads(nodes(vault)[-1]["tool_calls"]))==50


def test_rows_deadline_logs_fixed_reason(tmp_path,monkeypatch):
    p,path=setup(tmp_path,rows()[:1])
    logs=[]
    monkeypatch.setattr(ag,"_debug",logs.append)
    assert list(ag._rows(path,deadline=0))==[]
    assert logs==["budget exhausted — partial capture, resumes next turn"]


def test_capture_deadline_before_entry_logs(tmp_path,vault,monkeypatch):
    p,_=setup(tmp_path)
    logs=[];monkeypatch.setattr(ag,"_debug",logs.append)
    assert ag.capture(p,0,vault)==0
    assert logs==["budget exhausted — partial capture, resumes next turn"]


def test_deadline_during_tool_materialization_does_not_commit_partial_turn(tmp_path,vault,monkeypatch):
    p,_=setup(tmp_path)
    original=ag._tool;clock=[1.0];logs=[]
    monkeypatch.setattr(ag.time,"perf_counter",lambda:clock[0])
    monkeypatch.setattr(ag,"_debug",logs.append)
    def slow(*args):
        result=original(*args);clock[0]=3.0;return result
    monkeypatch.setattr(ag,"_tool",slow)
    assert ag.capture(p,2.0,vault)==1
    assert len(nodes(vault))==1
    assert "budget exhausted — partial capture, resumes next turn" in logs
    monkeypatch.setattr(ag,"_tool",original);clock[0]=1.0
    assert ag.capture(p,2.0,vault)==1
    assert len(json.loads(nodes(vault)[-1]["tool_calls"]))==3


def test_legacy_completed_background_rounds_do_not_redact_historical_outputs(tmp_path,vault,monkeypatch):
    from cairn.vault import MicroNode
    task=CID+"/task-11"
    data=[_row(0,"USER_INPUT","old",source="USER_EXPLICIT"),
          _row(1,"PLANNER_RESPONSE",tool_calls=[call("run_command")]),
          _row(2,"GENERIC","Tool is running as a background task with task id: "+task),
          _row(3,"PLANNER_RESPONSE","Standing by."),
          _row(4,"SYSTEM_MESSAGE",'<message sender='+task+'>Task id "'+task+'" finished with result: '+("heavy "*10000)+'</message>',source="SYSTEM"),
          _row(5,"PLANNER_RESPONSE","old final"),
          _row(6,"USER_INPUT","new",source="USER_EXPLICIT"),
          _row(7,"PLANNER_RESPONSE","new final")]
    p,_=setup(tmp_path,data)
    for step in (0,3,5):
        vault.write(MicroNode(session="antigravity-"+CID,kind="conversation_turn",
                    query="legacy",tags=[f"step:{step}"]))
    monkeypatch.setattr(ag,"_tool",lambda *a:pytest.fail("historical background output reached redaction"))
    assert ag.capture(p,time.perf_counter()+1,vault)==2
    assert ag._captured(vault,"antigravity-"+CID,ag._transcript_path(p))[2]=={}
