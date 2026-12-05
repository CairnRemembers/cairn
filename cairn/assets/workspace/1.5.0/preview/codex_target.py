"""Read-only Codex Desktop evidence. Paths come from trusted local integration."""
from contextlib import closing
from compression import zstd
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from claude_target62 import series_number
import native_snapshot


class Held(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Held(reason)


def evidence_for_file(path, root, limit):
    path, _ = native_snapshot._resolve(path, root)
    before = native_snapshot._stamp(path.stat())
    require(0 < before[2] <= limit, "file size outside evidence bound")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = native_snapshot._stamp(os.fstat(stream.fileno()))
        require(opened[:4] == before[:4], "file changed before open")
        left = before[2]
        while left:
            chunk = stream.read(min(left, 1024 * 1024))
            require(chunk, "short read")
            digest.update(chunk)
            left -= len(chunk)
        require(not stream.read(1) and native_snapshot._stamp(os.fstat(stream.fileno())) == opened,
                "file changed during read")
    require(native_snapshot._stamp(path.stat()) == before, "file replaced during read")
    return digest.hexdigest()


def archived_header(archived):
    # Desktop may retain plain JSONL before/without archive compression.
    # Exactly one representation must exist; never create or transform either.
    candidates=[]
    for path in (archived,archived.with_suffix('.jsonl.zst')):
        try:path.lstat()
        except FileNotFoundError:continue
        candidates.append(path)
    require(len(candidates)==1, 'retired archive representation missing or ambiguous')
    archive=candidates[0]
    stamp=native_snapshot._stamp(archive.stat())
    digest=evidence_for_file(archive,archive.parent,64<<20)
    opener=zstd.open if archive.suffix=='.zst' else open
    with opener(archive,'rb') as stream:header=stream.readline(1<<20)
    require(header.endswith(b'\n'), 'incomplete archive header')
    require(native_snapshot._stamp(archive.stat())==stamp, 'retired archive changed during header read')
    return archive,stamp,digest,header


def ro(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def series_inventory(db, target, number):
    rows = db.execute("SELECT id,substr(coalesce(nullif(name,''),title),1,512) AS name,archived "
                      "FROM threads ORDER BY id LIMIT 20001")
    members = []
    for count, row in enumerate(rows, 1):
        require(count <= 20000, "thread inventory exceeds bound")
        parsed = series_number(row["name"], "Codex")
        loose = re.fullmatch(r"II\W*Cairn\W*Bug\W*Repair\W*Codex\W*(\d+).*",
                             row["name"] or "", re.I)
        if loose and not parsed:
            require(int(loose[1]) < number and row["archived"] == 1, "unrecognised possible current seat")
        if parsed and parsed[0] == "II Cairn Bug Repair":
            members.append((row["id"], parsed[1], row["archived"]))
    newest = [i for i, n, archived in members if n >= number]
    require(newest == [target], "ambiguous or superseded current target")
    require(all(i == target or archived == 1 for i, _, archived in members), "another live Codex repair seat")
    return hashlib.sha256(json.dumps(members).encode()).hexdigest()


def prove(plan, *, profile, cairn_root, bin_root):
    try:
        return _prove(plan, profile, cairn_root, bin_root)
    except Held:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, OSError, EOFError, sqlite3.Error, zstd.ZstdError) as exc:
        raise Held("Codex evidence unavailable: " + type(exc).__name__) from exc


def _prove(plan, profile, cairn_root, bin_root):
    state, _ = native_snapshot._resolve(profile / "state_5.sqlite", profile)
    vault, _ = native_snapshot._resolve(cairn_root / "cairn.db", cairn_root)
    registry, _ = native_snapshot._resolve(cairn_root / "accounts.json", cairn_root)
    with registry.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "registry exceeds bound")
    accounts = json.loads(raw, object_pairs_hook=native_snapshot._pairs)
    evidence = {"status": "CODEX_TARGET_EVIDENCE_NOT_AUTHORIZATION"}
    with closing(ro(state)) as db, closing(ro(vault)) as account_db:
        for side in ("old", "new"):
            seat = plan["seats"]["codex"][side]
            uid = seat["native_id"]
            row = db.execute("SELECT name, archived, rollout_path, cwd, originator, creator_account_id "
                             "FROM threads WHERE id=?", (uid,)).fetchone()
            require(row and row["originator"] == "Codex Desktop", "missing desktop identity")
            title = series_number(row["name"], "Codex")
            require(title and re.fullmatch("Codex 0*" + str(title[1]), seat["label"]), "title mismatch")
            account = plan["accounts"]["codex"][side]
            entry = accounts[account.casefold()]
            stable = entry["stable_id"]
            require(stable and stable == row["creator_account_id"] and entry["id_kind"] == "openai_account_id",
                    "native creator does not match registered account")
            require(sum(v.get("stable_id") == stable for v in accounts.values()) == 1, "ambiguous account")
            locked = account_db.execute("SELECT account,account_locked FROM sessions WHERE id=?",
                                        ("codex-" + uid,)).fetchone()
            require(locked is not None, side + " Codex seat not yet captured")
            require(tuple(locked) == (account, 1), "Cairn account lock mismatch")
            path = Path(seat["transcript"])
            require(path.name.endswith("-" + uid + ".jsonl") and path.is_relative_to(profile / "sessions")
                    and ".." not in path.parts, "rollout path mismatch")
            proof = dict(native_id=uid, account=account, title=row["name"], profile=str(profile),
                         series=title[0], number=title[1], native_record_path=str(native_snapshot.native_local_path(row["rollout_path"])),
                         archived=row["archived"])
            native = native_snapshot.native_local_path(row["rollout_path"])
            if side == "old":
                archived = profile / "archived_sessions" / path.name
                require(row["archived"] == 1 and native == archived, "retired archive binding mismatch")
                archive,stamp,archive_sha,header = archived_header(archived)
                proof.update(archive_sha256=archive_sha,archive_path=str(archive),
                             archive_format='zstd' if archive.suffix=='.zst' else 'jsonl')
                record = json.loads(header, object_pairs_hook=native_snapshot._pairs)
                meta = record.get("payload", {})
                require(record.get("type") == "session_meta" and meta.get("originator") == row["originator"]
                        and meta.get("id") == meta.get("session_id") == uid
                        and meta.get("creator_account_id") == stable
                        and native_snapshot._stamp(archive.stat()) == stamp, "retired archive identity mismatch")
            else:
                require(row["archived"] == 0 and native == path and title[0] == "II Cairn Bug Repair",
                        "current native source mismatch")
                proof["inventory_sha256"] = series_inventory(db, uid, title[1])
                snap = native_snapshot.read_complete(path, profile / "sessions")
                meta = None
                for index, line in enumerate(snap.raw.splitlines()):
                    event = json.loads(line)
                    if event.get("type") == "session_meta":
                        require(index == 0 and meta is None, "ambiguous rollout identity")
                        meta = event["payload"]
                    if event.get("type") == "event_msg":
                        require(event["payload"].get("type") != "thread_rolled_back", "rolled back target")
                require(meta and meta["id"] == meta["session_id"] == uid and meta["account_scoped"] is True
                        and meta["source"] == "vscode"
                        and meta["creator_account_id"] == stable and meta["originator"] == row["originator"]
                        and Path(meta["cwd"]) == Path(row["cwd"].removeprefix("\\\\?\\")), "rollout identity mismatch")
                exe = Path(seat["executable"])
                require(exe.name.casefold() == "codex.exe" and exe.parent.parent == bin_root,
                        "unexpected executable location")
                digest = evidence_for_file(exe, bin_root, 512 << 20)
                require(digest == seat["executable_sha256"], "Codex program changed")
                proof.update(executable=str(exe), executable_sha256=digest, transcript_sha256=snap.sha256)
            evidence[side] = proof
    return evidence


def recheck(gate, plan, **roots):
    current = prove(plan, **roots)
    for side in ("old", "new"):
        for key in current[side].keys() | gate[side].keys():
            if key != "transcript_sha256":
                require(current[side].get(key) == gate[side].get(key), "Codex target changed since disclosure")
    return current
