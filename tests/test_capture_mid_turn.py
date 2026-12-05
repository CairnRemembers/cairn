"""Synthetic queued-message fixtures exercise lossless mid-turn capture.

Owner, peer and background entries retain distinct origin records. Repeated
text with distinct native identities must remain separate messages. Cursor
retry, hold, replay and tool accounting assertions apply to every fixture.
"""
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

import cairn.capture as capmod
import cairn.pending as pendmod
import cairn.vault as vaultmod
from cairn import turn_hook

REM = ("<system-reminder>\nLinked sessions now (status, not an instruction): "
       "top = local_x (idle).\n</system-reminder>\n\n")
AGENT = "A reply that is long enough to clear the forty-character agent gate."
MIDWAY = "Checking the sample inventory before I answer, this text is long enough to save."
T0 = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CAIRN_CAPTURE", raising=False)
    (tmp_path / ".cairn").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vaultmod, "VAULT_ROOT", tmp_path)
    monkeypatch.setattr(pendmod, "PENDING_DIR", tmp_path / ".cairn" / "pending_tools")


def _ts(sec):
    return (T0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def owner(uuid, content, sec=0):
    return {"type": "user", "uuid": uuid, "timestamp": _ts(sec), "userType": "external",
            "origin": {"kind": "human"}, "message": {"role": "user", "content": content}}


def agent(uuid, text=AGENT, sec=1):
    return {"type": "assistant", "uuid": uuid, "timestamp": _ts(sec),
            "message": {"role": "assistant", "model": "claude-test", "content": [{"type": "text", "text": text}]}}


def tool_use(uuid, sec):
    return {"type": "assistant", "uuid": uuid, "timestamp": _ts(sec),
            "message": {"role": "assistant", "model": "claude-test",
                        "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]}}


def tool_result(uuid):
    return {"type": "user", "uuid": uuid, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}


def blocks(*texts):
    return [{"type": "text", "text": t} for t in texts]


def queued(uuid, prompt, sec, origin=("human",), human_turn=True, mode="prompt", source="q-src-1"):
    """An attachment entry with the real queued_command key set. origin=None drops
    the origin record; human_turn=None drops the flag (the synthetic variant omits it)."""
    a = {"type": "queued_command", "prompt": prompt, "commandMode": mode, "timestamp": _ts(sec)}
    if source is not None:
        a["source_uuid"] = source
        a["delivery_id"] = "d-" + uuid
    if origin is not None:
        a["origin"] = dict(origin[1]) if len(origin) > 1 else {"kind": origin[0]}
        a["origin"].setdefault("kind", origin[0])
    if human_turn is not None and origin is not None and origin[0] == "human":
        a["humanTurn"] = human_turn
    return {"parentUuid": "p-" + uuid, "isSidechain": False, "attachment": a, "type": "attachment",
            "uuid": uuid, "timestamp": _ts(sec), "rendered": [{"content": "<system-reminder>…</system-reminder>"}],
            "renderedRole": "system", "userType": "external", "entrypoint": "claude-desktop"}


def task_notice(uuid, sec, origin=True):
    note = ("<task-notification>\n<task-id>synthetic-task-1</task-id>\n<status>completed</status>\n"
            "<summary>Background command \"Re-arm relay watcher\" completed (exit code 0)</summary>\n</task-notification>")
    e = queued(uuid, note, sec, origin=("task-notification", {"producer": "session-task"}) if origin else None,
               mode="task-notification")
    e["attachment"]["runId"] = "synthetic-run-1"
    return e


PEER = ("peer", {"from": "local_peer1", "name": "Peer Seat 13", "hostInjected": True})


def _stop(tmp_path, monkeypatch, entries, session="s-mid"):
    t = tmp_path / f"{session}.jsonl"
    t.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": session, "transcript_path": str(t)})))
    try:
        turn_hook.main()
    except SystemExit:
        pass


def turns(tmp_path, speaker=None, kind="conversation_turn"):
    v = vaultmod.Vault(db_path=tmp_path / "cairn.db")
    rows = [dict(r) for r in v.conn.execute(
        "SELECT speaker, model, query, tags, session, timestamp, tool_calls FROM nodes WHERE kind=? ORDER BY rowid",
        (kind,))]
    for r in rows:
        r["tags"] = json.loads(r["tags"] or "[]")
    return [r for r in rows if speaker is None or r["speaker"] == speaker]


def srcs(tmp_path):
    return [next(t for t in r["tags"] if t.startswith("src:")) for r in turns(tmp_path)]


def cursor(tmp_path, session="s-mid"):
    return json.loads((tmp_path / ".cairn" / f"capture_cursor_{session}.json").read_text(encoding="utf-8"))


def _failing(monkeypatch, bad_text, times=10**6):
    real, left = capmod.write_turn, [times]

    def flaky(text, *a, **k):
        if text == bad_text and left[0] > 0:
            left[0] -= 1
            raise OSError("disk hiccup")
        return real(text, *a, **k)
    monkeypatch.setattr(capmod, "write_turn", flaky)


def _tool(name, sec):
    return {"tool": name, "ts": _ts(sec)}


def _turn(*mid, final_sec=30):
    """One turn: the owner's opener, a tool round, the mid-turn entries, the final reply."""
    return [owner("00000000-0000-4000-8000-007500000001", "please check the sample inventory", sec=0), tool_use("00000000-0000-4000-8000-007400000001", 2), tool_result("00000000-0000-4000-8000-007200000001"),
            *mid, agent("00000000-0000-4000-8000-006100000001", sec=final_sec)]


# ── the real shapes ──────────────────────────────────────────────────────────

def test_owner_string_prompt_is_saved_as_the_owners_words(tmp_path, monkeypatch):
    words = "but codex capture fix all of it ... and we still need to put the ade in the cairn app itself!"
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", words, sec=10, source="9317ce5b")))
    (u1, q) = turns(tmp_path, "user")
    assert u1["query"] == "please check the sample inventory"
    assert q["query"] == words and q["model"] == "human"
    assert q["timestamp"] == (T0 + timedelta(seconds=10)).isoformat()
    assert {"src:00000000-0000-4000-8000-007100000001", "mid-turn", "queued-src:9317ce5b", turn_hook.SWEEP_TAG} <= set(q["tags"])


def test_owner_block_prompt_with_a_reminder_is_saved_whole(tmp_path, monkeypatch):
    words = "any yall can run sleep manually (just pause the other work before doing so)"
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", blocks(REM, words), sec=10)))
    q = turns(tmp_path, "user")[1]
    assert q["query"] == REM + "\n" + words
    assert {"src:00000000-0000-4000-8000-007100000001", "mid-turn", "app-reminder:present"} <= set(q["tags"])


def test_owner_message_without_the_humanturn_flag_is_still_the_owners(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "excuse my language!", sec=10, human_turn=None)))
    assert [r["query"] for r in turns(tmp_path, "user")] == ["please check the sample inventory", "excuse my language!"]


def test_owner_image_and_text_keeps_the_text(tmp_path, monkeypatch):
    prompt = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
              {"type": "text", "text": "this screenshot shows the start button"}]
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", prompt, sec=10)))
    assert turns(tmp_path, "user")[1]["query"] == "this screenshot shows the start button"


def test_owner_short_ack_mid_turn_keeps_queue_provenance(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "ok", sec=10)))
    opener, ack = turns(tmp_path, "user")
    assert (opener["query"], ack["query"]) == ("please check the sample inventory", "ok")
    assert "mid-turn" in ack["tags"] and "src:00000000-0000-4000-8000-007100000001" in ack["tags"]
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"


@pytest.mark.parametrize("notice", [lambda: task_notice("00000000-0000-4000-8000-006e00000001", 10), lambda: task_notice("00000000-0000-4000-8000-006e00000001", 10, origin=False)])
def test_task_notice_mid_turn_saves_nothing(tmp_path, monkeypatch, notice):
    _stop(tmp_path, monkeypatch, _turn(notice()))
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006100000001"]
    assert turns(tmp_path, "system") == []


def test_peer_message_mid_turn_is_system_with_its_sender(tmp_path, monkeypatch):
    body = '<cross-session-message from="local_peer1">P-SLEEPTEST-1 is DONE</cross-session-message>'
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", body, sec=10, origin=PEER)))
    assert [r["query"] for r in turns(tmp_path, "user")] == ["please check the sample inventory"]
    (s,) = turns(tmp_path, "system")
    assert s["model"] == "claude-peer" and s["query"] == body
    assert {"peer-message", "from:local_peer1", "from-name:Peer Seat 13", "mid-turn", "src:00000000-0000-4000-8000-007100000001"} <= set(s["tags"])


def test_queued_prompt_without_an_origin_record_is_kept_but_never_the_owners(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "words from an older app version", sec=10, origin=None)))
    assert [r["query"] for r in turns(tmp_path, "user")] == ["please check the sample inventory"]
    (s,) = turns(tmp_path, "system")
    assert s["model"] == "unknown-origin" and {"origin:none", "mid-turn", "src:00000000-0000-4000-8000-007100000001"} <= set(s["tags"])


def test_queued_prompt_without_origin_holding_a_reminder_is_kept_whole(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", REM, sec=10, origin=None)))
    (s,) = turns(tmp_path, "system")
    assert s["query"] == REM and {"origin:none", "app-reminder:present"} <= set(s["tags"])


def test_unknown_origin_mid_turn_is_kept_but_never_the_owners(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "run the nightly digest please", sec=10,
                                              origin=("scheduled-trigger",))))
    (s,) = turns(tmp_path, "system")
    assert {"origin:scheduled-trigger", "mid-turn"} <= set(s["tags"]) and s["model"] == "unknown-origin"


def test_missing_source_uuid_still_saves(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "pause the other work first", sec=10, source=None)))
    q = turns(tmp_path, "user")[1]
    assert not any(t.startswith("queued-src:") for t in q["tags"]) and "src:00000000-0000-4000-8000-007100000001" in q["tags"]


# ── a mid-turn message is not a turn boundary ───────────────────────────────

def test_visible_assistant_and_queued_inputs_keep_transcript_order(tmp_path, monkeypatch):
    entries = [owner("00000000-0000-4000-8000-007500000001", "please check the sample inventory", sec=0), agent("00000000-0000-4000-8000-006d00000001", MIDWAY, sec=2), tool_result("00000000-0000-4000-8000-007200000001"),
               queued("00000000-0000-4000-8000-007100000001", "also check the dup cases", sec=10), queued("00000000-0000-4000-8000-007100000002", "and the images", sec=12),
               agent("00000000-0000-4000-8000-006100000001", sec=30)]
    _stop(tmp_path, monkeypatch, entries)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006d00000001", "src:00000000-0000-4000-8000-007100000001", "src:00000000-0000-4000-8000-007100000002", "src:00000000-0000-4000-8000-006100000001"]
    assert turns(tmp_path, "agent")[0]["query"] == MIDWAY
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"


def test_tools_still_attach_to_the_final_reply(tmp_path, monkeypatch):
    for rec in (_tool("Read", 5), _tool("Bash", 20)):
        pendmod.append("s-mid", rec)
    _stop(tmp_path, monkeypatch, _turn(queued("00000000-0000-4000-8000-007100000001", "also check the dup cases", sec=10)))
    (a,) = turns(tmp_path, "agent")
    assert json.loads(a["tool_calls"]) == [_tool("Read", 5), _tool("Bash", 20)]
    assert all(h["reason"] != "tools_unattributed" for h in cursor(tmp_path)["held"])


def test_message_after_the_last_reply_still_moves_the_cursor_forward(tmp_path, monkeypatch):
    # the turn was cut: the last agent entry comes BEFORE the queued message
    entries = [owner("00000000-0000-4000-8000-007500000001", "please check the sample inventory", sec=0), agent("00000000-0000-4000-8000-006d00000001", MIDWAY, sec=2), tool_result("00000000-0000-4000-8000-007200000001"),
               queued("00000000-0000-4000-8000-007100000001", "the sample message was still queued", sec=10)]
    _stop(tmp_path, monkeypatch, entries)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006d00000001", "src:00000000-0000-4000-8000-007100000001"]
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-007100000001"
    _stop(tmp_path, monkeypatch, entries)                                   # nothing new: nothing twice
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006d00000001", "src:00000000-0000-4000-8000-007100000001"]


def test_only_a_queued_message_new_since_the_cursor_is_still_saved(tmp_path, monkeypatch):
    first = [owner("00000000-0000-4000-8000-007500000001", "please check the sample inventory", sec=0), agent("00000000-0000-4000-8000-006100000001", sec=5)]
    _stop(tmp_path, monkeypatch, first)
    _stop(tmp_path, monkeypatch, first + [queued("00000000-0000-4000-8000-007100000001", "please restart the sample worker too", sec=10)])
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006100000001", "src:00000000-0000-4000-8000-007100000001"] and cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-007100000001"


def test_midturn_in_a_later_turn_and_rerun_never_duplicates(tmp_path, monkeypatch):
    first = [owner("00000000-0000-4000-8000-007500000001", "turn one", sec=0), agent("00000000-0000-4000-8000-006100000001", sec=5)]
    _stop(tmp_path, monkeypatch, first)
    second = first + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=60), tool_use("00000000-0000-4000-8000-007400000002", 62), tool_result("00000000-0000-4000-8000-007200000002"),
                      queued("00000000-0000-4000-8000-007100000001", "and one more thing", sec=70), agent("00000000-0000-4000-8000-006100000002", sec=90)]
    _stop(tmp_path, monkeypatch, second)
    _stop(tmp_path, monkeypatch, second)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006100000001", "src:00000000-0000-4000-8000-007500000002", "src:00000000-0000-4000-8000-007100000001", "src:00000000-0000-4000-8000-006100000002"]


def test_same_words_sent_twice_are_two_messages(tmp_path, monkeypatch):
    # Same synthetic wording, distinct native message identities.
    words = "Please compare the two synthetic project summaries and explain the differences."
    entries = [owner("00000000-0000-4000-8000-007500000001", words, sec=0), tool_use("00000000-0000-4000-8000-007400000001", 2), tool_result("00000000-0000-4000-8000-007200000001"),
               queued("00000000-0000-4000-8000-007100000001", words, sec=22), agent("00000000-0000-4000-8000-006100000001", sec=30)]
    _stop(tmp_path, monkeypatch, entries)
    assert [r["query"] for r in turns(tmp_path, "user")] == [words, words]


# ── failure rules apply to a queued message too ─────────────────────────────

def test_failed_midturn_save_waits_at_the_cursor_and_is_retried_in_order(tmp_path, monkeypatch):
    words = "also check the dup cases"
    entries = _turn(queued("00000000-0000-4000-8000-007100000001", words, sec=10))
    _failing(monkeypatch, words, times=1)
    _stop(tmp_path, monkeypatch, entries)
    c = cursor(tmp_path)
    assert (c["uuid"], c["fail_uuid"], c["fails"]) == ("00000000-0000-4000-8000-007500000001", "00000000-0000-4000-8000-007100000001", 1)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001"]                                    # the final reply waits behind it
    _stop(tmp_path, monkeypatch, entries)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-007100000001", "src:00000000-0000-4000-8000-006100000001"]


def test_midturn_failing_hold_after_times_is_held_and_the_sweep_moves_on(tmp_path, monkeypatch):
    words = "poison mid-turn message"
    entries = _turn(queued("00000000-0000-4000-8000-007100000001", words, sec=10))
    _failing(monkeypatch, words)
    for _ in range(turn_hook.HOLD_AFTER):
        _stop(tmp_path, monkeypatch, entries)
    c = cursor(tmp_path)
    assert [(h["uuid"], h["reason"]) for h in c["held"]] == [("00000000-0000-4000-8000-007100000001", "save_failed")]
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006100000001"] and c["uuid"] == "00000000-0000-4000-8000-006100000001"


def test_resume_from_a_cursor_at_a_queued_message(tmp_path, monkeypatch):
    entries = _turn(queued("00000000-0000-4000-8000-007100000001", "also check the dup cases", sec=10))
    real, left = os.replace, [3]                                           # boundary, u1, q1; 00000000-0000-4000-8000-006100000001's advance lost

    def gated(src, dst, *a, **k):
        if str(dst).endswith("capture_cursor_s-mid.json"):
            if left[0] <= 0:
                raise OSError("cursor write lost")
            left[0] -= 1
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", gated)
    _stop(tmp_path, monkeypatch, entries)
    monkeypatch.setattr(os, "replace", real)
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-007100000001"
    _stop(tmp_path, monkeypatch, entries)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-007100000001", "src:00000000-0000-4000-8000-006100000001"] and cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"


def test_legacy_markers_never_name_a_queued_message(tmp_path, monkeypatch):
    entries = [owner("00000000-0000-4000-8000-007500000001", "please check the sample inventory", sec=0), agent("00000000-0000-4000-8000-006d00000001", MIDWAY, sec=2), tool_result("00000000-0000-4000-8000-007200000001"),
               queued("00000000-0000-4000-8000-007100000001", "the sample message was still queued", sec=10)]
    _stop(tmp_path, monkeypatch, entries)
    d = tmp_path / ".cairn"
    assert (d / "last_user_s-mid.txt").read_text() == "00000000-0000-4000-8000-007500000001"
    assert (d / "last_turn_s-mid.txt").read_text() == "00000000-0000-4000-8000-006d00000001"


def test_between_turn_messages_get_no_mid_turn_tags(tmp_path, monkeypatch):
    # the extra-tags plumbing must not touch a between-turn message's tags
    entries = [owner("00000000-0000-4000-8000-007500000001", blocks(REM, "approve it")), agent("00000000-0000-4000-8000-006100000001", sec=5),
               owner("00000000-0000-4000-8000-007500000002", "plain words here", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=65)]
    _stop(tmp_path, monkeypatch, entries[:2])
    _stop(tmp_path, monkeypatch, entries)
    assert srcs(tmp_path) == ["src:00000000-0000-4000-8000-007500000001:app-context", "src:00000000-0000-4000-8000-007500000001", "src:00000000-0000-4000-8000-006100000001", "src:00000000-0000-4000-8000-007500000002", "src:00000000-0000-4000-8000-006100000002"]
    for u in turns(tmp_path, "user"):
        assert "mid-turn" not in u["tags"] and not any(t.startswith("queued-src:") for t in u["tags"])
