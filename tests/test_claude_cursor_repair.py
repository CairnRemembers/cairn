
"""Real Windows cursor contention, reproduced without touching live capture."""
import os
import pytest
from cairn import turn_hook
from test_capture_mid_turn import iso, owner, agent, _stop, cursor, turns

USER="00000000-0000-4000-8000-007500000001"
AGENT="00000000-0000-4000-8000-006100000001"


@pytest.mark.skipif(os.name!="nt",reason="Windows atomic cursor replacement")
@pytest.mark.parametrize("winerror",[5,32,33])
def test_transient_cursor_replace_retries_and_keeps_full_turn(tmp_path,monkeypatch,winerror):
    original=turn_hook.os.replace
    attempts=[]
    def replace(src,dst):
        if str(dst).endswith("capture_cursor_s-mid.json"):
            attempts.append(1)
            if len(attempts)==2:
                exc=PermissionError("synthetic transient cursor reader")
                exc.winerror=winerror
                raise exc
        return original(src,dst)
    monkeypatch.setattr(turn_hook.os,"replace",replace)
    entries=[owner(USER,"Every user word"),agent(AGENT,"Every agent word")]
    _stop(tmp_path,monkeypatch,entries)
    assert [r["query"] for r in turns(tmp_path)]==["Every user word","Every agent word"]
    assert cursor(tmp_path)["uuid"]==AGENT
    _stop(tmp_path,monkeypatch,entries)
    assert len(turns(tmp_path))==2


@pytest.mark.parametrize("winerror,attempts",[(5,4),(32,4),(33,4),(87,1),(None,1)])
def test_persistent_or_unrelated_cursor_error_holds_without_consuming(tmp_path,monkeypatch,winerror,attempts):
    original=turn_hook.os.replace
    calls=[]
    def replace(src,dst):
        if str(dst).endswith("capture_cursor_s-mid.json"):
            calls.append(1)
            exc=PermissionError("synthetic cursor failure")
            if winerror is not None:exc.winerror=winerror
            raise exc
        return original(src,dst)
    monkeypatch.setattr(turn_hook.os,"replace",replace)
    _stop(tmp_path,monkeypatch,[owner(USER,"user"),agent(AGENT,"agent")])
    assert len(calls)==(attempts if os.name=="nt" else 1)
    assert not turns(tmp_path)
    assert not (tmp_path/".cairn"/"capture_cursor_s-mid.json").exists()
