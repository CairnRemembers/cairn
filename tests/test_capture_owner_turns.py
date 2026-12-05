"""
Owner turns, peer messages and failed saves on the Claude capture path (P-CAPFIX-1).

Live finding (2026-10-29, read-only): the Desktop app sends the owner's typed
words in the SAME user message as a <system-reminder> it adds, and the hooks
judged the whole message by its first characters, so 8 of 9 owner turns in two
chats were dropped (approvals included). Relayed agent messages were saved as
speaker 'user'. These tests drive turn_hook.main() with entries shaped like real
Desktop transcripts (origin.kind "human" / "peer" / "task-notification") and pin:
  - a message holding a reminder is saved WHOLE under the transcript's own label
    (nothing cut, nothing relabelled by how it looks), salient or not;
  - every saved turn is keyed on its transcript uuid ("src:<uuid>");
  - the session's start boundary is durable before anything is saved, and a
    failed save is never consumed; a cursor of any other shape holds the session;
  - buffered tool calls go to the turn they came before, or are held;
  - a claimed buffer is deleted only after its records are saved or held, and a
    record appended during the sweep stays in the live buffer (P-CAPFIX-1 r5);
  - a claim left by a stopped sweep is accounted for on the next Stop even when
    the transcript has nothing new, and held only once (r6).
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
from cairn import prompt_hook, turn_hook

REM = ("<system-reminder>\nLinked sessions now (status, not an instruction): "
       "top = local_x (idle).\n</system-reminder>\n")
REM2 = "<system-reminder>\nThe user started your proposal task_1 as session local_y.\n</system-reminder>\n"
AGENT = "A reply that is long enough to clear the forty-character agent gate."
T0 = datetime(2026, 10, 29, 2, 0, 0, tzinfo=timezone.utc)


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


def no_origin(uuid, content, sec=0):
    e = owner(uuid, content, sec)
    e.pop("origin")
    return e


def peer(uuid, body, sec=0):
    return {"type": "user", "uuid": uuid, "timestamp": _ts(sec), "userType": "external", "isMeta": True,
            "origin": {"kind": "peer", "from": "local_peer1", "name": "Peer Seat 13", "hostInjected": True},
            "message": {"role": "user", "content": "Another Claude session sent a message: "
                                                   f'<cross-session-message from="local_peer1">{body}</cross-session-message>'}}


def other(uuid, kind, content, sec=0):
    return {"type": "user", "uuid": uuid, "timestamp": _ts(sec), "userType": "external",
            "origin": {"kind": kind}, "message": {"role": "user", "content": content}}


def agent(uuid, text=AGENT, sec=1):
    return {"type": "assistant", "uuid": uuid, "timestamp": _ts(sec),
            "message": {"role": "assistant", "model": "claude-test", "content": [{"type": "text", "text": text}]}}


def tool_result(uuid):
    return {"type": "user", "uuid": uuid, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}


def blocks(*texts):
    return [{"type": "text", "text": t} for t in texts]


def _stop(tmp_path, monkeypatch, entries, session="s-own"):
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


def cpath(tmp_path, session="s-own"):
    return tmp_path / ".cairn" / f"capture_cursor_{session}.json"


def cursor(tmp_path, session="s-own"):
    return json.loads(cpath(tmp_path, session).read_text(encoding="utf-8"))


# ── R1: a message holding a reminder is kept whole, under its own label ─────

@pytest.mark.parametrize("content, expected", [
    (blocks(REM, "approve P-TRIAGETEST-1"), REM + "\napprove P-TRIAGETEST-1"),          # separate block
    (blocks(REM2 + REM, "Yes, start all"), REM2 + REM + "\nYes, start all"),            # two spans
    (REM + "\nI hit my usage limit, but it has reset now", None),                        # shared string
    ("<system-reminder>my own literal tag</system-reminder> what does this do?", None),  # literal, leading
    ("<system-reminder>a</system-reminder> OWNER WORDS <system-reminder>b</system-reminder>", None),
    ("<system-reminder>my literal</system-reminder> ok", None),                          # 60's counterexample
    (REM, None),                                                                          # reminder only
    ("keep this whole: " + REM + " and this tail", None),                                # mid-message
])
def test_reminder_and_owner_text_are_recoverable(tmp_path, monkeypatch, content, expected):
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", content), agent("00000000-0000-4000-8000-006100000001")])
    (u,) = turns(tmp_path, "user")
    if content == blocks(REM, "approve P-TRIAGETEST-1"):
        (context,) = turns(tmp_path, "system")
        assert context["query"] + "\n" + u["query"] == expected
        assert {"src:00000000-0000-4000-8000-007500000001:app-context", "source-context:00000000-0000-4000-8000-007500000001"} <= set(context["tags"])
        assert {"src:00000000-0000-4000-8000-007500000001", "source-context:00000000-0000-4000-8000-007500000001", "app-context:separated"} <= set(u["tags"])
        assert context["model"] == "unverified-source-context" and u["model"] == "human"
        return
    assert u["query"] == (expected if expected is not None else content)
    assert {"src:00000000-0000-4000-8000-007500000001", "app-reminder:present", turn_hook.SWEEP_TAG} <= set(u["tags"])
    assert u["model"] == "human" and turns(tmp_path, "system") == []


def test_unclosed_leading_reminder_is_saved_whole_and_marked(tmp_path, monkeypatch):
    text = "<system-reminder>\nhalf a notice with no end, then words"
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", text), agent("00000000-0000-4000-8000-006100000001")])
    (u,) = turns(tmp_path, "user")
    assert u["query"] == text and "app-reminder:malformed" in u["tags"]


def test_reminder_without_origin_record_is_kept_but_not_claimed_human(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [no_origin("00000000-0000-4000-8000-007500000001", REM + "\nstarted without a project"), agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path, "user") == []
    (s,) = turns(tmp_path, "system")
    assert s["query"] == REM + "\nstarted without a project"
    assert s["model"] == "unknown-origin" and {"origin:none", "app-reminder:present"} <= set(s["tags"])


def test_plain_owner_ack_is_retained_across_replay(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "ok"), agent("00000000-0000-4000-8000-006100000001")])
    assert [r["query"] for r in turns(tmp_path, "user")] == ["ok"]
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "ok"), agent("00000000-0000-4000-8000-006100000001"), owner("00000000-0000-4000-8000-007500000002", "new RAM!", sec=5), agent("00000000-0000-4000-8000-006100000002", sec=9)])
    ack, u = turns(tmp_path, "user")
    assert ack["query"] == "ok" and "src:00000000-0000-4000-8000-007500000001" in ack["tags"]
    assert u["query"] == "new RAM!" and u["timestamp"] == (T0 + timedelta(seconds=5)).isoformat()


# ── never the owner's words ──────────────────────────────────────────────────

def test_peer_message_saved_as_system_with_sender(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [peer("00000000-0000-4000-8000-007000000001", "P-TRIAGETEST-1 is DONE: receipt 2f53"), agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path, "user") == []
    (row,) = turns(tmp_path, "system")
    assert row["model"] == "claude-peer"
    assert {"peer-message", "from:local_peer1", "from-name:Peer Seat 13", "src:00000000-0000-4000-8000-007000000001"} <= set(row["tags"])


def test_task_notification_saves_nothing(tmp_path, monkeypatch):
    note = "<task-notification> <task-id>00000000-0000-4000-8000-006200000001</task-id> <status>completed</status> </task-notification>"
    _stop(tmp_path, monkeypatch, [other("00000000-0000-4000-8000-007400000001", "task-notification", note), agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path, "user") == [] and turns(tmp_path, "system") == []


def test_unknown_origin_kept_but_never_as_owner(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [other("00000000-0000-4000-8000-007800000001", "scheduled-trigger", "run the nightly digest please"), agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path, "user") == []
    (row,) = turns(tmp_path, "system")
    assert "origin:scheduled-trigger" in row["tags"] and row["model"] == "unknown-origin"


def test_side_session_event_without_origin_is_not_owner(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [no_origin("00000000-0000-4000-8000-007300000001", "<side-sessions-event>none working</side-sessions-event>"),
                                  agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path, "user") == []


def test_prompt_hook_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s-own", "prompt": "approve X"})))
    with pytest.raises(SystemExit):
        prompt_hook.main()
    assert not (tmp_path / "cairn.db").exists() or turns(tmp_path) == []


# ── R2 (r1 review): identity is the transcript uuid ─────────────────────────

def _seq(texts):
    out = [owner("00000000-0000-4000-8000-007500000000", "seed turn", sec=0), agent("00000000-0000-4000-8000-006100000000", sec=1)]
    for i, t in enumerate(texts, start=1):
        out += [owner(f"00000000-0000-4000-8000-0075{i:08x}", t, sec=60 * i), agent(f"00000000-0000-4000-8000-0061{i:08x}", sec=60 * i + 1)]
    return out


def test_same_text_in_nearby_turns_is_two_turns(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, _seq([])[:2])
    _stop(tmp_path, monkeypatch, _seq(["Approve it", "Approve it"]))
    assert [r["query"] for r in turns(tmp_path, "user")] == ["seed turn", "Approve it", "Approve it"]


def test_same_first_80_chars_different_suffix_are_two_turns(tmp_path, monkeypatch):
    head = "x" * 80
    _stop(tmp_path, monkeypatch, _seq([])[:2])
    _stop(tmp_path, monkeypatch, _seq([head + " first", head + " second"]))
    assert [r["query"] for r in turns(tmp_path, "user")][1:] == [head + " first", head + " second"]


def test_same_words_in_another_chat_are_still_saved(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "Approve it"), agent("00000000-0000-4000-8000-006100000001")], session="s-other")
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "Approve it"), agent("00000000-0000-4000-8000-006100000001")])
    assert sorted(r["session"] for r in turns(tmp_path, "user")) == ["s-other", "s-own"]


# ── the cursor: durable boundary, retries, holds ────────────────────────────

def _cursor_writes(monkeypatch, allow):
    """Let the first `allow` cursor saves through, fail the rest (cursor file only)."""
    real, left = os.replace, [allow]

    def gated(src, dst, *a, **k):
        if str(dst).endswith("capture_cursor_s-own.json"):
            if left[0] <= 0:
                raise OSError("cursor write lost")
            left[0] -= 1
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", gated)
    return real


def _failing(monkeypatch, bad_text, times=10**6):
    real, left = capmod.write_turn, [times]

    def flaky(text, *a, **k):
        if text == bad_text and left[0] > 0:
            left[0] -= 1
            raise OSError("disk hiccup")
        return real(text, *a, **k)
    monkeypatch.setattr(capmod, "write_turn", flaky)


def test_first_boundary_is_durable_before_anything_is_saved(tmp_path, monkeypatch):
    _cursor_writes(monkeypatch, allow=0)
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "first words"), agent("00000000-0000-4000-8000-006100000001")])
    assert turns(tmp_path) == []                                  # nothing consumed
    (w,) = turns(tmp_path, kind="warning")
    assert "capture-held:s-own" in w["tags"] and "cursor_not_writable" in w["query"]


def test_lost_cursor_update_after_first_save_never_skips_an_unsaved_entry(tmp_path, monkeypatch):
    first = [owner("00000000-0000-4000-8000-007500000001", "first words"), agent("00000000-0000-4000-8000-006100000001")]
    real = _cursor_writes(monkeypatch, allow=1)                   # boundary yes, updates no
    _stop(tmp_path, monkeypatch, first)                           # u1 saved, cursor stuck at start=u1
    monkeypatch.setattr(os, "replace", real)
    assert [r["query"] for r in turns(tmp_path)] == ["first words"]
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "second words", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=61)])
    assert [r["query"] for r in turns(tmp_path)] == ["first words", AGENT, "second words", AGENT]


def test_first_save_failure_retries_even_after_later_turns(tmp_path, monkeypatch):
    first = [owner("00000000-0000-4000-8000-007500000001", "very first words"), agent("00000000-0000-4000-8000-006100000001")]
    _failing(monkeypatch, "very first words", times=1)
    _stop(tmp_path, monkeypatch, first)
    c = cursor(tmp_path)
    assert (c["uuid"], c["start"], c["fail_uuid"], c["fails"]) == (None, "00000000-0000-4000-8000-007500000001", "00000000-0000-4000-8000-007500000001", 1)
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "later words", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=61)])
    assert [r["query"] for r in turns(tmp_path, "user")] == ["very first words", "later words"]


def test_rerun_after_save_before_cursor_writes_nothing_twice(tmp_path, monkeypatch):
    entries = [owner("00000000-0000-4000-8000-007500000001", "please do the thing"), agent("00000000-0000-4000-8000-006100000001")]
    real = _cursor_writes(monkeypatch, allow=1)
    _stop(tmp_path, monkeypatch, entries)
    monkeypatch.setattr(os, "replace", real)
    _stop(tmp_path, monkeypatch, entries)
    assert [r["query"] for r in turns(tmp_path)] == ["please do the thing", AGENT]
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"


def test_failed_owner_save_waits_at_the_cursor_and_is_retried(tmp_path, monkeypatch):
    first = [owner("00000000-0000-4000-8000-007500000000", "seed turn already captured"), agent("00000000-0000-4000-8000-006100000000"),
             owner("00000000-0000-4000-8000-007500000001", "first owner message", sec=10), tool_result("00000000-0000-4000-8000-007200000001"),
             owner("00000000-0000-4000-8000-007500000002", "second owner message", sec=20), agent("00000000-0000-4000-8000-006100000001", sec=21)]
    _stop(tmp_path, monkeypatch, first[:2])
    _failing(monkeypatch, "second owner message", times=1)
    _stop(tmp_path, monkeypatch, first)
    c = cursor(tmp_path)
    assert (c["uuid"], c["fail_uuid"], c["fails"]) == ("00000000-0000-4000-8000-007500000001", "00000000-0000-4000-8000-007500000002", 1)
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000003", "third owner message", sec=30), agent("00000000-0000-4000-8000-006100000002", sec=31)])
    assert [r["query"] for r in turns(tmp_path, "user")] == [
        "seed turn already captured", "first owner message", "second owner message", "third owner message"]


def test_failed_agent_save_is_retried_with_its_own_text(tmp_path, monkeypatch):
    lost = "This agent reply failed to save the first time and must come back."
    first = [owner("00000000-0000-4000-8000-007500000001", "please do the thing"), agent("00000000-0000-4000-8000-006100000001", lost)]
    _failing(monkeypatch, lost, times=1)
    _stop(tmp_path, monkeypatch, first)
    assert turns(tmp_path, "agent") == [] and cursor(tmp_path)["fail_uuid"] == "00000000-0000-4000-8000-006100000001"
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "and the next thing", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=61)])
    assert [r["query"] for r in turns(tmp_path, "agent")] == [lost, AGENT]


def test_entry_failing_hold_after_times_is_held_and_sweep_moves_on(tmp_path, monkeypatch):
    entries = [owner("00000000-0000-4000-8000-007500000000", "seed"), agent("00000000-0000-4000-8000-006100000000"), owner("00000000-0000-4000-8000-007500000001", "poison message", sec=10), agent("00000000-0000-4000-8000-006100000001", sec=11)]
    _stop(tmp_path, monkeypatch, entries[:2])
    _failing(monkeypatch, "poison message")
    for i in range(turn_hook.HOLD_AFTER):     # the chat goes on; the transcript only grows
        entries += [owner(f"00000000-0000-4000-8000-006e{i:08x}", f"later message {i}", sec=20 + 10 * i), agent(f"00000000-0000-4000-8000-0062{i:08x}", sec=21 + 10 * i)]
        _stop(tmp_path, monkeypatch, entries)
    c = cursor(tmp_path)
    assert [(h["uuid"], h["reason"]) for h in c["held"]] == [("00000000-0000-4000-8000-007500000001", "save_failed")]
    users = [r["query"] for r in turns(tmp_path, "user")]
    assert "poison message" not in users and "later message 2" in users


_GOOD = {"v": 2, "uuid": "00000000-0000-4000-8000-007500000001", "start": None, "fail_uuid": None, "fails": 0, "held": []}


@pytest.mark.parametrize("bad", [
    "{not json",
    json.dumps(dict(_GOOD, v=1)),
    json.dumps(dict(_GOOD, v=900)),
    json.dumps(dict(_GOOD, extra=1)),
    json.dumps({k: v for k, v in _GOOD.items() if k != "held"}),
    json.dumps(dict(_GOOD, held="corrupt-not-a-list")),
    json.dumps(dict(_GOOD, fails="bad")),
    json.dumps(dict(_GOOD, fails=-1)),
    json.dumps(dict(_GOOD, held=[{"uuid": "00000000-0000-4000-8000-007500000009"}])),
    json.dumps(dict(_GOOD, held=[{"uuid": "00000000-0000-4000-8000-007500000009", "reason": "x", "tools": "nope"}])),
    json.dumps(dict(_GOOD, uuid=None, start=None)),
    json.dumps(dict(_GOOD, uuid=7)),
    json.dumps(dict(_GOOD, uuid="gone")),
    json.dumps(dict(_GOOD, uuid=None, start="gone")),
])
def test_cursor_of_any_other_shape_holds_the_session_loudly(tmp_path, monkeypatch, bad):
    cpath(tmp_path).write_text(bad, encoding="utf-8")
    entries = [owner("00000000-0000-4000-8000-007500000001", "words that must not be lost"), agent("00000000-0000-4000-8000-006100000001"),
               owner("00000000-0000-4000-8000-007500000002", "and more", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=61)]
    _stop(tmp_path, monkeypatch, entries)
    _stop(tmp_path, monkeypatch, entries)
    assert turns(tmp_path) == []
    assert cpath(tmp_path).read_text(encoding="utf-8") == bad      # evidence untouched
    (w,) = turns(tmp_path, kind="warning")
    assert "capture-held:s-own" in w["tags"]


def test_first_run_continues_from_the_legacy_markers(tmp_path, monkeypatch):
    d = tmp_path / ".cairn"
    (d / "last_user_s-own.txt").write_text("00000000-0000-4000-8000-007500000001")
    (d / "last_turn_s-own.txt").write_text("00000000-0000-4000-8000-006100000001")
    entries = [owner("00000000-0000-4000-8000-007500000001", "already captured by the old sweep"), agent("00000000-0000-4000-8000-006100000001"),
               owner("00000000-0000-4000-8000-007500000002", "new since the upgrade", sec=60), agent("00000000-0000-4000-8000-006100000002", sec=61)]
    _stop(tmp_path, monkeypatch, entries)
    assert [r["query"] for r in turns(tmp_path, "user")] == ["new since the upgrade"]
    assert (d / "last_turn_s-own.txt").read_text() == "00000000-0000-4000-8000-006100000002"          # kept in step for undo


# ── tool calls belong to the turn they came before ──────────────────────────

def _tool(name, sec):
    return {"tool": name, "ts": _ts(sec)}


def _held_tools(tmp_path):
    return [r for h in cursor(tmp_path)["held"] if h["reason"] == "tools_unattributed" for r in h["tools"]]


def _agent_tools(tmp_path):
    return {r["query"]: json.loads(r["tool_calls"] or "null") for r in turns(tmp_path, "agent")}


def _unreleased(session="s-own"):
    """Every record still on disk for the session: claim files, then the live buffer."""
    recs, _done = pendmod.read_claims(pendmod.claim_files(session))
    return recs + pendmod.read(session)


def test_clean_single_turn_attaches_only_records_inside_the_turn(tmp_path, monkeypatch):
    for rec in (_tool("Early", -5), _tool("Read", 5), _tool("Late", 50), {"tool": "Edit", "ts": "not a time"}):
        pendmod.append("s-own", rec)
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "please do the thing"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert _agent_tools(tmp_path) == {AGENT: [_tool("Read", 5)]}
    assert _held_tools(tmp_path) == [_tool("Early", -5), _tool("Late", 50), {"tool": "Edit", "ts": "not a time"}]
    assert _unreleased() == [] and pendmod.claim_files("s-own") == []


def test_catch_up_sweep_holds_tools_instead_of_guessing(tmp_path, monkeypatch):
    lost = "The first reply failed to save once, so its turn is caught up later."
    entries = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", lost, sec=10)]
    pendmod.append("s-own", _tool("Read", 5))
    _failing(monkeypatch, lost, times=1)
    _stop(tmp_path, monkeypatch, entries)
    assert _unreleased() == [_tool("Read", 5)]                      # kept (claimed) while the turn is unsaved
    pendmod.append("s-own", _tool("Bash", 25))
    _stop(tmp_path, monkeypatch, entries + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", sec=30)])
    assert _agent_tools(tmp_path) == {lost: None, AGENT: None}
    assert _held_tools(tmp_path) == [_tool("Read", 5), _tool("Bash", 25)]
    assert _unreleased() == []


def test_old_records_left_by_a_stop_before_drain_are_held_not_given_to_the_next_turn(tmp_path, monkeypatch):
    real_release = pendmod.release
    pendmod.append("s-own", _tool("Read", 5))
    monkeypatch.setattr(pendmod, "release", lambda d: (_ for _ in ()).throw(OSError("stopped before release")))
    first = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    _stop(tmp_path, monkeypatch, first)                             # 00000000-0000-4000-8000-006100000001 saved with Read; cursor at 00000000-0000-4000-8000-006100000001; claim kept
    assert _unreleased() == [_tool("Read", 5)]
    monkeypatch.setattr(pendmod, "release", real_release)
    pendmod.append("s-own", _tool("Bash", 25))
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", "Turn two's reply, long enough to save.", sec=30)])
    assert _agent_tools(tmp_path) == {AGENT: [_tool("Read", 5)], "Turn two's reply, long enough to save.": [_tool("Bash", 25)]}
    assert _held_tools(tmp_path) == [_tool("Read", 5)]              # evidence kept, not reassigned


def test_turn_saved_before_a_restart_does_not_swallow_pending_records(tmp_path, monkeypatch):
    pendmod.append("s-own", _tool("Read", 5))
    entries = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    real = _cursor_writes(monkeypatch, allow=2)                     # boundary + u1; 00000000-0000-4000-8000-006100000001's advance is lost
    _stop(tmp_path, monkeypatch, entries)
    monkeypatch.setattr(os, "replace", real)
    assert _unreleased() == [_tool("Read", 5)]
    _stop(tmp_path, monkeypatch, entries)                           # 00000000-0000-4000-8000-006100000001 already saved: records held, not assumed
    assert len(turns(tmp_path, "agent")) == 1
    assert _held_tools(tmp_path) == [_tool("Read", 5)] and _unreleased() == []


def test_tools_of_a_held_turn_are_held_not_given_to_the_next(tmp_path, monkeypatch):
    bad = "This reply can never be saved and ends up held after three tries."
    entries = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", bad, sec=10)]
    pendmod.append("s-own", _tool("Read", 5))
    _failing(monkeypatch, bad)
    for i in range(turn_hook.HOLD_AFTER):
        entries += [owner(f"00000000-0000-4000-8000-006e{i:08x}", f"later {i}", sec=20 + 10 * i), agent(f"00000000-0000-4000-8000-0062{i:08x}", sec=25 + 10 * i)]
        _stop(tmp_path, monkeypatch, entries)
    assert all(t is None or _tool("Read", 5) not in t for t in _agent_tools(tmp_path).values())
    assert _tool("Read", 5) in _held_tools(tmp_path)


# ── r5: nothing is deleted and then written back ─────

OLD = {"ts": "2026-10-29T00:00:05+00:00", "tool": "old-Read"}     # Codex61's probe records
LATE = {"ts": "2026-10-29T00:00:25+00:00", "tool": "new-Bash"}


def _append_during_save(monkeypatch, record, session="s-own"):
    """One PostToolUse append that lands while the sweep is saving its first turn."""
    real, left = capmod.write_turn, [1]

    def saving(text, *a, **k):
        if left[0]:
            left[0] -= 1
            pendmod.append(session, record)
        return real(text, *a, **k)
    monkeypatch.setattr(capmod, "write_turn", saving)
    return real


def test_probe_stop_after_drain_a_record_appended_during_the_sweep_survives_a_stop(tmp_path, monkeypatch):
    # Codex61 probe 1: OLD is buffered, the sweep starts, LATE is appended, and the
    # process stops in the clean-up. r4 had already deleted LATE's file by then.
    real_release = pendmod.release
    pendmod.append("s-own", OLD)
    real = _append_during_save(monkeypatch, LATE)

    def stop(_done):
        raise KeyboardInterrupt("simulated stop in the clean-up")
    monkeypatch.setattr(pendmod, "release", stop)
    entries = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    with pytest.raises(KeyboardInterrupt):
        _stop(tmp_path, monkeypatch, entries)
    assert pendmod.read("s-own") == [LATE]                          # durable in the live buffer
    assert pendmod.read_claims(pendmod.claim_files("s-own"))[0] == [OLD]
    monkeypatch.setattr(capmod, "write_turn", real)
    monkeypatch.setattr(pendmod, "release", real_release)
    _stop(tmp_path, monkeypatch, entries + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", sec=30)])
    kept = _held_tools(tmp_path) + [r for t in _agent_tools(tmp_path).values() if t for r in t]
    assert OLD in kept and LATE in kept and _unreleased() == []


def test_probe_append_failure_cannot_lose_a_record_because_the_sweep_never_appends(tmp_path, monkeypatch):
    # Codex61 probe 2: r4 wrote LATE back with pending.append, which swallows I/O
    # errors. r5 never calls append, so a failing append can't hide a loss.
    pendmod.append("s-own", OLD)
    _append_during_save(monkeypatch, LATE)
    calls = []
    real_append = pendmod.append
    monkeypatch.setattr(pendmod, "append", lambda s, r: calls.append(r) or real_append(s, r))
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert calls == [LATE]                                           # only the simulated PostToolUse append
    assert pendmod.read("s-own") == [LATE] and pendmod.claim_files("s-own") == []
    assert _held_tools(tmp_path) == [OLD]


def test_late_record_stays_in_the_live_buffer_and_goes_to_the_next_turn(tmp_path, monkeypatch):
    pendmod.append("s-own", _tool("Read", 5))
    real = _append_during_save(monkeypatch, _tool("Bash", 25))
    first = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    _stop(tmp_path, monkeypatch, first)
    monkeypatch.setattr(capmod, "write_turn", real)
    assert pendmod.read("s-own") == [_tool("Bash", 25)] and pendmod.claim_files("s-own") == []
    two = "Turn two's reply, long enough to save."
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", two, sec=30)])
    assert _agent_tools(tmp_path) == {AGENT: [_tool("Read", 5)], two: [_tool("Bash", 25)]}
    assert _unreleased() == []


def test_claim_left_by_a_killed_sweep_is_recovered_on_restart(tmp_path, monkeypatch):
    # killed after claiming, before anything was saved: the claim file is the only copy
    pendmod.append("s-own", _tool("Read", 5))
    (claim,) = pendmod.claim("s-own")
    assert pendmod.read("s-own") == [] and claim.exists()
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert _agent_tools(tmp_path) == {AGENT: [_tool("Read", 5)]}
    assert not claim.exists() and _unreleased() == []


def test_legacy_draining_leftover_is_recovered_not_lost(tmp_path, monkeypatch):
    d = pendmod.PENDING_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / "s-own.jsonl.draining").write_text(json.dumps(_tool("Old", -50)) + "\n", encoding="utf-8")
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert _held_tools(tmp_path) == [_tool("Old", -50)]
    assert not (d / "s-own.jsonl.draining").exists()


def test_cursor_write_failure_at_the_end_keeps_the_claim(tmp_path, monkeypatch):
    pendmod.append("s-own", _tool("Early", -5))                     # will need holding
    entries = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    real = _cursor_writes(monkeypatch, allow=3)                     # boundary, u1, 00000000-0000-4000-8000-006100000001; the held write fails
    _stop(tmp_path, monkeypatch, entries)
    assert _unreleased() == [_tool("Early", -5)]                    # not released: it wasn't held yet
    monkeypatch.setattr(os, "replace", real)
    _stop(tmp_path, monkeypatch, entries + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", sec=30)])
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == []


def test_unparseable_line_is_held_verbatim(tmp_path, monkeypatch):
    d = pendmod.PENDING_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / "s-own.jsonl").write_text('{"tool": "half a rec\n' + json.dumps(_tool("Read", 5)) + "\n", encoding="utf-8")
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert _held_tools(tmp_path) == [{"unparsed_line": '{"tool": "half a rec'}]
    assert _agent_tools(tmp_path) == {AGENT: [_tool("Read", 5)]} and _unreleased() == []


def test_claim_that_is_not_valid_utf8_is_held_and_kept_on_disk(tmp_path, monkeypatch):
    d = pendmod.PENDING_DIR
    d.mkdir(parents=True, exist_ok=True)
    raw = b'{"tool": "Bad\xff", "ts": "x"}\n'
    (d / "s-own.jsonl").write_bytes(raw)
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    (f,) = pendmod.claim_files("s-own")
    assert f.read_bytes() == raw                                     # the original bytes, never deleted
    assert _held_tools(tmp_path) == [{"tool": "Bad�", "ts": "x"}]


def test_unreadable_claim_is_kept_and_read_again_later(tmp_path, monkeypatch):
    pendmod.append("s-own", _tool("Read", 5))
    cls = type(pendmod.PENDING_DIR)
    real_read = cls.read_bytes

    def locked(self):
        if ".jsonl.claim-" in self.name:
            raise PermissionError("locked")
        return real_read(self)
    monkeypatch.setattr(cls, "read_bytes", locked)
    first = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]
    _stop(tmp_path, monkeypatch, first)
    monkeypatch.setattr(cls, "read_bytes", real_read)
    assert _unreleased() == [_tool("Read", 5)]                      # still on disk
    _stop(tmp_path, monkeypatch, first + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=20), agent("00000000-0000-4000-8000-006100000002", sec=30)])
    assert _held_tools(tmp_path) == [_tool("Read", 5)] and _unreleased() == []


def test_failed_rename_leaves_the_live_buffer_alone(tmp_path, monkeypatch):
    pendmod.append("s-own", _tool("Read", 5))
    cls = type(pendmod.PENDING_DIR)
    real_rename = cls.rename

    def busy(self, target):
        if self.parent == pendmod.PENDING_DIR:
            raise PermissionError("in use by a writer")
        return real_rename(self, target)
    monkeypatch.setattr(cls, "rename", busy)
    _stop(tmp_path, monkeypatch, [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)])
    assert pendmod.read("s-own") == [_tool("Read", 5)] and pendmod.claim_files("s-own") == []
    assert pendmod.drain("s-own") == [] and pendmod.read("s-own") == [_tool("Read", 5)]   # drain can't delete it either


def test_release_keeps_a_claim_that_grew_after_it_was_read(tmp_path):
    pendmod.append("s-own", OLD)
    files = pendmod.claim("s-own")
    recs, done = pendmod.read_claims(files)
    with open(files[0], "a", encoding="utf-8") as f:                # a writer that still had it open
        f.write(json.dumps(LATE) + "\n")
    pendmod.release(done)
    assert recs == [OLD] and files[0].exists() and pendmod.read_claims(files)[0] == [OLD, LATE]


def test_drain_returns_and_clears_like_before(tmp_path):
    for r in (OLD, LATE):
        pendmod.append("s-own", r)
    assert pendmod.drain("s-own") == [OLD, LATE]
    assert pendmod.read("s-own") == [] and pendmod.claim_files("s-own") == []
    assert pendmod.drain("s-own") == []

# ── r6: a leftover claim is accounted for even when nothing new arrived ──

ONE = [owner("00000000-0000-4000-8000-007500000001", "turn one"), agent("00000000-0000-4000-8000-006100000001", sec=10)]


def _leave_claim(tmp_path, monkeypatch, record=None):
    """Run one sweep that stops (KeyboardInterrupt) right after its final cursor
    write, before any claim accounting: Codex 3's exact cut."""
    pendmod.append("s-own", record or _tool("Early", -5))
    real = os.replace

    def cut(src, dst, *a, **k):
        real(src, dst, *a, **k)
        if str(dst).endswith("capture_cursor_s-own.json"):
            state = json.loads(open(dst, encoding="utf-8").read())
            if state["uuid"] == "00000000-0000-4000-8000-006100000001" and not state["held"]:
                raise KeyboardInterrupt("stopped after the final cursor write")
    monkeypatch.setattr(os, "replace", cut)
    with pytest.raises(KeyboardInterrupt):
        _stop(tmp_path, monkeypatch, ONE)
    monkeypatch.setattr(os, "replace", real)
    assert pendmod.claim_files("s-own") and cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"


def test_leftover_claim_is_held_on_a_stop_with_no_new_entries(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    _stop(tmp_path, monkeypatch, ONE)                               # unchanged transcript
    assert _held_tools(tmp_path) == [_tool("Early", -5)]
    assert _unreleased() == [] and len(turns(tmp_path, "agent")) == 1
    assert cursor(tmp_path)["uuid"] == "00000000-0000-4000-8000-006100000001"                          # the cursor didn't move


def test_no_new_entries_never_claims_the_live_buffer(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    pendmod.append("s-own", _tool("NextTurn", 20))                  # a tool of a turn not yet in the transcript
    _stop(tmp_path, monkeypatch, ONE)
    assert _held_tools(tmp_path) == [_tool("Early", -5)]
    assert pendmod.read("s-own") == [_tool("NextTurn", 20)] and pendmod.claim_files("s-own") == []
    two = "Turn two's reply, long enough to save."
    _stop(tmp_path, monkeypatch, ONE + [owner("00000000-0000-4000-8000-007500000002", "turn two", sec=15), agent("00000000-0000-4000-8000-006100000002", two, sec=30)])
    assert _agent_tools(tmp_path)[two] == [_tool("NextTurn", 20)]  # still goes to its own turn


def test_nothing_new_and_no_claim_still_exits_without_writing(tmp_path, monkeypatch):
    _stop(tmp_path, monkeypatch, ONE)
    before = cpath(tmp_path).read_bytes()
    pendmod.append("s-own", _tool("Live", 20))
    _stop(tmp_path, monkeypatch, ONE)
    assert cpath(tmp_path).read_bytes() == before and pendmod.read("s-own") == [_tool("Live", 20)]


def test_leftover_claim_is_kept_when_the_transcript_is_empty_or_missing(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    t = tmp_path / "s-own.jsonl"
    for event in ({"session_id": "s-own", "transcript_path": str(t)},               # empty file
                  {"session_id": "s-own", "transcript_path": str(tmp_path / "gone.jsonl")}):
        t.write_text("", encoding="utf-8")
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        try:
            turn_hook.main()
        except SystemExit:
            pass
        assert _unreleased() == [_tool("Early", -5)] and cursor(tmp_path)["held"] == []
    _stop(tmp_path, monkeypatch, ONE)                               # transcript back: accounted for
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == []


def test_leftover_claim_is_kept_while_the_cursor_holds_the_session(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    good = cpath(tmp_path).read_bytes()
    cpath(tmp_path).write_text("{not json", encoding="utf-8")
    _stop(tmp_path, monkeypatch, ONE)
    assert _unreleased() == [_tool("Early", -5)]                    # nothing accounted under a held cursor
    assert any("capture-held" in w["tags"] for w in turns(tmp_path, kind="warning"))
    cpath(tmp_path).write_bytes(good)
    _stop(tmp_path, monkeypatch, ONE)
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == []


def test_failed_held_save_on_recovery_keeps_the_claim(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    real = _cursor_writes(monkeypatch, allow=0)
    _stop(tmp_path, monkeypatch, ONE)
    assert _unreleased() == [_tool("Early", -5)] and cursor(tmp_path)["held"] == []
    monkeypatch.setattr(os, "replace", real)
    _stop(tmp_path, monkeypatch, ONE)
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == []


def test_failed_release_on_recovery_holds_once_and_releases_later(tmp_path, monkeypatch):
    _leave_claim(tmp_path, monkeypatch)
    real_release = pendmod.release
    monkeypatch.setattr(pendmod, "release", lambda d: (_ for _ in ()).throw(OSError("delete failed")))
    _stop(tmp_path, monkeypatch, ONE)
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == [_tool("Early", -5)]
    monkeypatch.setattr(pendmod, "release", real_release)
    _stop(tmp_path, monkeypatch, ONE)
    assert _held_tools(tmp_path) == [_tool("Early", -5)] and _unreleased() == []   # held once, not twice


CHILD = r'''
import io, json, os, sys
home, root, session, transcript, cut = sys.argv[1:6]
os.environ["HOME"] = os.environ["USERPROFILE"] = home
os.environ.pop("CAIRN_CAPTURE", None)
sys.path.insert(0, root)
from pathlib import Path
import cairn.vault as vaultmod, cairn.pending as pendmod
from cairn import turn_hook
vaultmod.VAULT_ROOT = Path(home)
pendmod.PENDING_DIR = Path(home) / ".cairn" / "pending_tools"
real = os.replace
def die(*a, **k):
    os._exit(9)
def gated(src, dst, *a, **k):
    if str(dst).endswith("capture_cursor_" + session + ".json"):
        state = json.loads(open(src, encoding="utf-8").read())
        if cut == "after_final_cursor" and state["uuid"] == "00000000-0000-4000-8000-006100000001" and not state["held"]:
            real(src, dst, *a, **k)
            os._exit(9)
        if cut == "before_held_save" and state["held"]:
            os._exit(9)
    return real(src, dst, *a, **k)
os.replace = gated
if cut == "before_release":
    pendmod.release = die
sys.stdin = io.StringIO(json.dumps({"session_id": session, "transcript_path": transcript}))
turn_hook.main()
'''


@pytest.mark.parametrize("cut", ["after_final_cursor", "before_held_save", "before_release"])
def test_real_process_death_at_each_cut_loses_nothing_and_holds_once(tmp_path, monkeypatch, cut):
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(turn_hook.__file__)))
    pendmod.append("s-own", _tool("Early", -5))
    pendmod.append("s-own", _tool("Read", 5))
    t = tmp_path / "s-own.jsonl"
    t.write_text("\n".join(json.dumps(e) for e in ONE), encoding="utf-8")
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CAIRN_CAPTURE"}
    done = subprocess.run([sys.executable, "-I", "-B", str(script), str(tmp_path), root, "s-own", str(t), cut],
                          env=env, capture_output=True, timeout=60)
    assert done.returncode == 9, (done.returncode, done.stderr[-400:])
    assert _unreleased() != []                                       # the claim survived the death
    _stop(tmp_path, monkeypatch, ONE)                               # unchanged transcript
    kept = _held_tools(tmp_path) + [r for v in _agent_tools(tmp_path).values() if v for r in v]
    assert kept.count(_tool("Early", -5)) == 1 and _tool("Read", 5) in kept
    assert _held_tools(tmp_path).count(_tool("Early", -5)) == 1
    assert _unreleased() == [] and len(turns(tmp_path, "agent")) == 1

# ── capture.write_turn ───────────────────────────────────────────────────────

def test_write_turn_speaker_models_tags_and_time(tmp_path):
    v = vaultmod.Vault(db_path=tmp_path / "cairn.db")
    u = capmod.write_turn("owner words here", speaker="user", session="s", vault=v, model="x",
                          extra_tags=["src:1", "src:1", "", None], timestamp="2026-10-29T02:00:00+00:00")
    s = capmod.write_turn("peer words here", speaker="system", session="s", vault=v, model="claude-peer")
    a = capmod.write_turn("agent words here, long enough", speaker="agent", session="s", vault=v, model="claude-test")
    assert (u.model, s.model, a.model) == ("human", "claude-peer", "claude-test")
    assert u.tags.count("src:1") == 1 and "" not in u.tags and None not in u.tags
    assert u.timestamp == "2026-10-29T02:00:00+00:00"
