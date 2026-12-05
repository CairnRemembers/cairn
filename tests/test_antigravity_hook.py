"""Antigravity (Gemini) hook: transcript parsing, idempotent capture, labels,
fail-open output, and hooks.json install that preserves other hooks."""
import json

import pytest

import cairn.vault as vaultmod
from cairn import antigravity_hook as ag
from cairn.accounts import maker_for_session


def _row(step, kind, content="", source="MODEL", model=None, tool_calls=None):
    r = {"step_index": step, "type": kind, "source": source, "status": "DONE",
         "content": content, "tool_calls": tool_calls or []}
    if model:
        r["model"] = model
    return r


def _transcript(tmp_path, rows, cid="11111111-2222-3333-4444-555555555555"):
    logs = tmp_path / "brain" / cid / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    full = logs / "transcript_full.jsonl"
    full.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (logs / "transcript.jsonl").write_text("", encoding="utf-8")
    return cid, logs / "transcript.jsonl"


ROWS = [
    _row(0, "USER_INPUT", "<USER_REQUEST>\nhello cairn\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>",
         source="USER_EXPLICIT"),
    _row(1, "PLANNER_RESPONSE", "", model="gemini-4-neon-high", tool_calls=[{"name": "read_file"}]),
    _row(2, "GENERIC", "tool output"),
    _row(3, "PLANNER_RESPONSE", "Hi — here is my answer.", model="gemini-4-neon-high"),
]


_IDENTITY_VARS = ("CAIRN_ACCOUNT", "CAIRN_HARNESS", "CAIRN_CAPTURE")


@pytest.fixture
def vault(tmp_path, monkeypatch):
    import os
    saved = {k: os.environ.get(k) for k in _IDENTITY_VARS}
    for k in _IDENTITY_VARS:
        os.environ.pop(k, None)
    monkeypatch.setattr(vaultmod, "VAULT_ROOT", tmp_path)
    monkeypatch.setattr(ag, "CAIRN_HOME", tmp_path / ".cairn")
    monkeypatch.setattr(ag, "DEBUG_LOG", tmp_path / ".cairn" / "dbg.log")
    yield vaultmod.Vault(db_path=tmp_path / "ag.db")
    # capture() sets CAIRN_ACCOUNT/CAIRN_HARNESS with os.environ.setdefault (right
    # for a one-shot hook process); undo it so later tests see a clean environment.
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_user_text_strips_wrapper_and_metadata():
    assert ag.user_text("<USER_REQUEST>\n hi \n</USER_REQUEST><ADDITIONAL_METADATA>m</ADDITIONAL_METADATA>") == "hi"
    assert ag.user_text("plain <ADDITIONAL_METADATA>m</ADDITIONAL_METADATA>") == "plain"


def test_turns_keep_only_conversation(tmp_path):
    cid, tp = _transcript(tmp_path, ROWS)
    turns = ag.turns_from_transcript(tp.with_name("transcript_full.jsonl"))
    assert [(t["step"], t["speaker"]) for t in turns] == [(0, "user"), (3, "agent")]
    assert turns[0]["text"] == "hello cairn"
    assert turns[1]["model"] == "gemini-4-neon-high"


def test_capture_is_idempotent_and_labelled(tmp_path, vault):
    cid, tp = _transcript(tmp_path, ROWS)
    payload = {"conversationId": cid, "transcriptPath": str(tp)}
    far = 1e18
    assert ag.capture(payload, far, vault=vault) == 2
    assert ag.capture(payload, far, vault=vault) == 0          # re-fired Stop: no dupes
    rows = vault.conn.execute(
        "SELECT speaker, model, tags FROM nodes WHERE session=? ORDER BY timestamp",
        (f"antigravity-{cid}",)).fetchall()
    assert [(r[0], r[1]) for r in rows] == [("user", "human"), ("agent", "gemini-4-neon-high")]
    sess = vault.conn.execute("SELECT account, account_locked, harness FROM sessions WHERE id=?",
                              (f"antigravity-{cid}",)).fetchone()
    assert sess[0] == "Gemini" and sess[2] == "antigravity"


def test_capture_resumes_new_steps(tmp_path, vault):
    cid, tp = _transcript(tmp_path, ROWS)
    payload = {"conversationId": cid, "transcriptPath": str(tp)}
    ag.capture(payload, 1e18, vault=vault)
    full = tp.with_name("transcript_full.jsonl")
    with open(full, "a", encoding="utf-8") as f:
        f.write(json.dumps(_row(4, "USER_INPUT", "<USER_REQUEST>next</USER_REQUEST>", source="USER_EXPLICIT")) + "\n")
        f.write(json.dumps(_row(5, "PLANNER_RESPONSE", "second answer", model="gemini-4-neon-high")) + "\n")
    assert ag.capture(payload, 1e18, vault=vault) == 2


def test_capture_respects_mute_and_bad_input(tmp_path, vault, monkeypatch):
    cid, tp = _transcript(tmp_path, ROWS)
    monkeypatch.setenv("CAIRN_CAPTURE", "0")
    assert ag.capture({"conversationId": cid, "transcriptPath": str(tp)}, 1e18, vault=vault) == 0
    monkeypatch.delenv("CAIRN_CAPTURE")
    assert ag.capture({}, 1e18, vault=vault) == 0
    assert ag.capture({"conversationId": "nope", "transcriptPath": str(tmp_path / "x.jsonl")}, 1e18, vault=vault) == 0


def test_expired_budget_writes_nothing(tmp_path, vault):
    cid, tp = _transcript(tmp_path, ROWS)
    assert ag.capture({"conversationId": cid, "transcriptPath": str(tp)}, 0.0, vault=vault) == 0


def test_run_hook_always_returns_json(monkeypatch, tmp_path):
    import io
    monkeypatch.setattr(ag, "DEBUG_LOG", tmp_path / "dbg.log")    # never the real log
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert json.loads(ag.run_hook("stop")) == {}
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert json.loads(ag.run_hook("bogus")) == {}


def test_install_preserves_other_hooks_and_uninstall_removes_only_ours(tmp_path):
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps({"lint": {"Stop": [{"command": "x"}]}}), encoding="utf-8")
    ag.install(hooks)
    data = json.loads(hooks.read_text(encoding="utf-8"))
    assert set(data) == {"lint", "cairn"}
    assert data["cairn"]["Stop"][0]["command"].endswith("-m cairn.antigravity_hook stop")
    assert list(tmp_path.glob("hooks.json.bak-cairn-*"))           # backed up first
    assert "already installed" in ag.install(hooks)
    ag.uninstall(hooks)
    assert json.loads(hooks.read_text(encoding="utf-8")) == {"lint": {"Stop": [{"command": "x"}]}}


def test_install_refuses_unparseable(tmp_path):
    hooks = tmp_path / "hooks.json"
    hooks.write_text("{not json", encoding="utf-8")
    with pytest.raises(Exception):
        ag.install(hooks)
    assert hooks.read_text(encoding="utf-8") == "{not json"


def test_maker_for_antigravity_sessions():
    assert maker_for_session("antigravity-11111111-2222-3333-4444-555555555555") == "Gemini"
    assert maker_for_session("mcp-antigravity-client-2026-11-22") == "Gemini"
    assert maker_for_session("codex-abc") == "GPT"
