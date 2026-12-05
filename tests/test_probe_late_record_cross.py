"""Cross-tree probe: two late-record failure scenarios driven
through the real turn_hook.main(), using only APIs r4 and r5 share (pending.append/read).
A record is appended while the sweep runs; then every later pending.append either stops
the process (mode "stop") or fails silently (mode "swallowed"). The late record must
still be on disk somewhere: a pending file, the cursor, or the vault."""
import io
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

import cairn.capture as capmod
import cairn.pending as pendmod
import cairn.vault as vaultmod
from cairn import turn_hook

T0 = datetime(2026, 10, 29, 2, 0, 0, tzinfo=timezone.utc)
OLD = {"ts": "2026-10-29T00:00:05+00:00", "tool": "old-Read"}
LATE = {"ts": "2026-10-29T00:00:25+00:00", "tool": "new-Bash"}


def _ts(sec):
    return (T0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("mode", ["stop", "swallowed"])
def test_late_record_is_still_on_disk(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CAIRN_CAPTURE", raising=False)
    (tmp_path / ".cairn").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vaultmod, "VAULT_ROOT", tmp_path)
    monkeypatch.setattr(pendmod, "PENDING_DIR", tmp_path / ".cairn" / "pending_tools")
    pendmod.append("s", OLD)
    real_write, real_append, left = capmod.write_turn, pendmod.append, [1]

    def broken_append(session, record):
        if mode == "stop":
            raise RuntimeError("simulated stop")
        return None                                   # an I/O failure pending.append swallows

    def saving(text, *a, **k):
        if left[0]:
            left[0] -= 1
            real_append("s", LATE)                    # PostToolUse lands mid-sweep
            monkeypatch.setattr(pendmod, "append", broken_append)
        return real_write(text, *a, **k)
    monkeypatch.setattr(capmod, "write_turn", saving)
    entries = [{"type": "user", "uuid": "00000000-0000-4000-8000-000000000001", "timestamp": _ts(0), "origin": {"kind": "human"},
                "message": {"role": "user", "content": "please do the thing"}},
               {"type": "assistant", "uuid": "00000000-0000-4000-8000-000000000002", "timestamp": _ts(10),
                "message": {"role": "assistant", "model": "m", "content": [
                    {"type": "text", "text": "A reply that is long enough to clear the forty-character agent gate."}]}}]
    t = tmp_path / "s.jsonl"
    t.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s", "transcript_path": str(t)})))
    try:
        turn_hook.main()
    except SystemExit:
        pass
    assert left[0] == 0, "mid-sweep record injection must execute"
    on_disk = "".join(p.read_text(encoding="utf-8", errors="replace")
                      for p in (tmp_path / ".cairn").rglob("*") if p.is_file() and p.suffix != ".db")
    v = vaultmod.Vault(db_path=tmp_path / "cairn.db")
    in_vault = any("new-Bash" in (r[0] or "") for r in v.conn.execute("SELECT tool_calls FROM nodes"))
    assert "new-Bash" in on_disk or in_vault, "the record appended during the sweep is gone"
    assert "old-Read" in on_disk or any("old-Read" in (r[0] or "") for r in v.conn.execute("SELECT tool_calls FROM nodes"))
