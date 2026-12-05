"""
cairn/pending.py — the per-session tool-call buffer (5a).

The node-per-tool-call explosion is gone. PostToolUse (hook.py) no longer
writes a vault node for every call; it APPENDS a one-line JSON record here, to
~/.cairn/pending_tools/<session>.jsonl. At turn-end (turn_hook.py, Stop) the
buffer is drained and baked into the agent's conversation_turn as metadata —
one exchange ≈ one node. The live dashboard tails these files so tools still
show AS THEY FIRE, mid-turn, before the turn node exists.

Single source of truth for the path + record shape so the three callers
(hook, turn_hook, dashboard) never drift.
"""
from __future__ import annotations
import json
import os
import time
from pathlib import Path
from typing import Optional

PENDING_DIR = Path.home() / ".cairn" / "pending_tools"


def _safe_name(session: str) -> str:
    """Filesystem-safe session filename (session ids are uuids, but be defensive)."""
    keep = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in (session or "unknown"))
    return (keep or "unknown")[:120]


def buffer_path(session: str) -> Path:
    return PENDING_DIR / f"{_safe_name(session)}.jsonl"


def append(session: str, record: dict) -> None:
    """Append one tool-call record. Best-effort — must never break capture."""
    try:
        PENDING_DIR.mkdir(parents=True, exist_ok=True)
        with open(buffer_path(session), "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def read(session: str) -> list[dict]:
    """Read buffered records without removing them (the live feed uses this)."""
    p = buffer_path(session)
    if not p.exists():
        return []
    out = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="replace").split("\n"):
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(json.loads(ln))
            except Exception:
                continue
    except Exception:
        return []
    return out


def claim_files(session: str) -> list[Path]:
    """Every claim file this session has on disk, oldest first: a buffer moved
    aside by claim() whose records are not yet kept anywhere else (a sweep that
    stopped early leaves its claim here, and the next one reads it again). The
    old drain()'s .jsonl.draining leftover counts as the oldest claim."""
    base = _safe_name(session)
    legacy = PENDING_DIR / f"{base}.jsonl.draining"
    found = sorted(PENDING_DIR.glob(f"{base}.jsonl.claim-*")) if PENDING_DIR.exists() else []
    return ([legacy] if legacy.exists() else []) + found


def claim(session: str) -> list[Path]:
    """Move the live buffer aside into a new claim file, then return every claim
    file (claim_files). The rename is the only thing done to the live buffer: an
    append after it starts a fresh buffer that this sweep never reads or deletes.
    If the rename keeps failing (a writer holds the file), the buffer stays where
    it is for the next Stop; nothing is read in place and nothing is deleted."""
    p = buffer_path(session)
    for _ in range(3):
        target = PENDING_DIR / f"{_safe_name(session)}.jsonl.claim-{time.time_ns():020d}-{os.getpid()}"
        try:
            p.rename(target)
            break
        except FileNotFoundError:
            break                  # no live buffer: nothing new to claim
        except OSError:
            time.sleep(0.05)
    return claim_files(session)


def read_claims(files: list[Path]) -> tuple[list, list]:
    """(records, done). records: every record in the files, in order; a line that
    isn't JSON is kept verbatim as {"unparsed_line": ...}, never dropped. done:
    (file, size) for each file read in full as valid UTF-8, the only files
    release() may delete. A file that can't be read, or isn't valid UTF-8, is
    left out of done and stays on disk."""
    records, done = [], []
    for f in files:
        try:
            data = f.read_bytes()
        except OSError:
            continue
        try:
            text, whole = data.decode("utf-8"), True
        except UnicodeDecodeError:
            text, whole = data.decode("utf-8", errors="replace"), False
        for ln in text.split("\n"):
            ln = ln.strip()
            if not ln:
                continue
            try:
                records.append(json.loads(ln))
            except ValueError:
                records.append({"unparsed_line": ln})
        if whole:
            done.append((f, len(data)))
    return records, done


def release(done: list) -> None:
    """Delete claim files whose records are now kept elsewhere (saved in a turn or
    held in the capture cursor). Call it only after that is durable. A file whose
    size changed since it was read is kept; a failed delete keeps the file too,
    and the next sweep reads it again (a duplicate, never a loss)."""
    for f, size in done:
        try:
            if f.stat().st_size == size:
                f.unlink()
        except OSError:
            pass


def drain(session: str) -> list[dict]:
    """Claim, read and release in one call: returns the records pending for this
    session and leaves the buffer empty. Built on claim()/release(), so a failed
    rename or an unreadable file keeps its data on disk instead of deleting it.
    turn_hook does not use this (it releases only after the cursor is saved)."""
    records, done = read_claims(claim(session))
    release(done)
    return records


def sweep_stale(max_age_hours: float = 24.0) -> int:
    """Delete buffer files untouched for `max_age_hours` — leftovers from sessions
    that ended uncleanly (crash / kill) and never reached drain(). Without this they
    pile up and the live feed replays them as 'live'. The records inside are orphaned
    tool-calls whose turn never finalized — granular activity, not primary memory
    (captured turns persist as their own nodes), so dropping them is safe. Best-effort;
    run at startup. Returns the count removed."""
    import time
    if not PENDING_DIR.exists():
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for p in PENDING_DIR.glob("*.jsonl"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except Exception:
            pass
    return removed
