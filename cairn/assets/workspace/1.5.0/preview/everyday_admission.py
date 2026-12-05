"""Everyday setup grants, independent of historical one-boot trial helpers.

Only the trusted installed controller constructs these objects. There is no
HTTP approval endpoint, environment override, self-issued grant or CLI bypass.
Native matching alone is never authority. The owning app/profile/account and
the very same complete native snapshot are checked independently. Historical
revalidation retains the original complete snapshot's digest/length, not its
private transcript; later appended conversation does not cancel approval.
"""
import platform_api as host
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
import uuid

import approval_match
import claude_target62
import native_snapshot
import live_prefix
import threading
from everyday_consistency import encoded, digest, read_json, safe_path

D1 = "00000000-0000-4000-8000-000000000001"
EFFECTS = ["publication", "native_reconcile", "owner_capture", "native_dispatch"]
POLICY = {"text_only": True, "max_text_bytes": 24000, "port": 56306,
          "fifo": "one_unresolved", "unknown": "read_only_recheck_never_resend",
          "lifetime": "dashboard_server_job", "automatic_restart": False,
          "journal": "PERSIST", "history": "append_only", "drain_seconds": 40}
HEX = re.compile(r"[0-9a-f]{64}")
UID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Held(ValueError):
    pass


def need(condition, message):
    if not condition:
        raise Held(message)


def clone(value):
    return json.loads(encoded(value))


def file_hash(path, limit=512 << 20):
    path = plain(path)
    before = path.stat()
    need(stat.S_ISREG(before.st_mode), "An approved file is not regular.")
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        while chunk := stream.read(1 << 20):
            total += len(chunk)
            need(total <= limit, "An approved file exceeds its read limit.")
            h.update(chunk)
        after = os.fstat(stream.fileno())
    key = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    need(key(before) == key(opened) == key(after) == key(path.stat()),
         "An approved file changed while it was checked.")
    return h.hexdigest()


def plain(value, absent=False):
    path = Path(value)
    need(path.is_absolute() and ".." not in path.parts,
         "An exact absolute path is required.")
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            if absent:
                continue
            raise Held("An approved path is missing.") from None
        need(not stat.S_ISLNK(info.st_mode) and
             not host.is_link(info),
             "An approved path contains a link or junction.")
    return path.resolve()


def immutable(path, value, root):
    """Create once and fsync. A failed partial file remains for inspection."""
    path = safe_path(path, root, absent=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_path(path, root, absent=True)
    raw = encoded(value)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()


def schema_hash(db):
    # Same existing-schema representation used by the pinned ADE writer.
    rows = [tuple(r) for r in db.execute(
        "SELECT type,name,tbl_name,rootpage,sql FROM main.sqlite_master ORDER BY type,name")]
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def ro(path):
    path = plain(path)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.1)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=100")
    deadline = time.monotonic() + 2
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    return db


class Setup:
    """Immutable scope data, including exact external paths and package closure.

    Package entries are installed-relative paths; setup creation/issuance is a
    later owner gate. Construction alone opens or writes nothing.
    """
    def __init__(self, value):
        value = clone(value)
        required = {"schema", "app_root", "data_root", "package", "garden",
                    "config", "recipient", "reviewer", "external", "vault",
                    "effects", "policy", "garden_origin"}
        from m2b_admission import SCHEMA, policy as m2b_policy
        import m2c_setup
        m2c = value.get('schema') == m2c_setup.SCHEMA
        m2b = value.get('schema') == SCHEMA or m2c
        if m2b:
            required |= {'operator','workspace_features'}
        if m2c:required.add('hybrid')
        need(type(value) is dict and set(value) in (required, required | {"store_adoptions"}),
             "The setup proposal is incomplete.")
        need(value["schema"] in ("ade-everyday-setup/1", SCHEMA, m2c_setup.SCHEMA), "Unsupported setup version.")
        need(value["effects"] == EFFECTS and encoded(value["policy"]) == encoded(m2c_setup.policy(POLICY) if m2c else m2b_policy(POLICY) if m2b else POLICY),
             "The everyday effect or recovery policy changed.")
        need(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{2,5}", value["garden_origin"])
             and 1024 <= int(value["garden_origin"].rsplit(":", 1)[1]) <= 65535,
             "An exact loopback Garden origin is required.")
        for field in ("app_root", "data_root"):
            p = Path(value[field])
            need(p.is_absolute() and ".." not in p.parts, "Invalid setup path.")
        package = value["package"]
        need(type(package) is dict and 1 <= len(package) <= 256,
             "A closed application inventory is required.")
        folded = set()
        for relative, pin in package.items():
            p = Path(relative)
            need(not p.is_absolute() and relative and ".." not in p.parts
                 and ":" not in relative and "\\" not in relative
                 and p.as_posix() == relative and relative.casefold() not in folded,
                 "Invalid or colliding installed application path.")
            folded.add(relative.casefold())
            need(isinstance(pin, str) and HEX.fullmatch(pin), "Invalid application pin.")
        for field in ("garden", "config"):
            need(set(value[field]) == {"path", "sha256"} and
                 Path(value[field]["path"]).is_absolute() and
                 HEX.fullmatch(value[field]["sha256"]), "Invalid " + field + " binding.")
        need(Path(value["config"]["path"]) == Path(value["data_root"]) / "messaging-config.json",
             "The configuration must belong to the permanent data root.")
        recipient = value["recipient"]
        need(set(recipient) == {"native_id", "account", "stable_id", "profile", "transcript", "cwd", "originator"}
             and recipient["native_id"] == D1 and recipient["originator"] == "Codex Desktop"
             and all(isinstance(v, str) and v for v in recipient.values()),
             "The selected chat or account changed.")
        dependencies = {"python", "codex", "writer", "redactor", "reply_reader"}
        if m2b:
            dependencies |= {'claude_hook','claude_capture'}
        if m2c:
            need(type(value.get('hybrid')) is dict and type(value['hybrid'].get('binaries')) is dict,
                 'Hybrid enrollment is incomplete.')
            dependencies |= {'gemini_hook'} | {name+'_managed' for name in value['hybrid']['binaries']}
        need(set(value["external"]) == dependencies,
             "The external dependency closure is incomplete.")
        for pin in value["external"].values():
            need(set(pin) == {"path", "sha256"} and Path(pin["path"]).is_absolute()
                 and HEX.fullmatch(pin["sha256"]), "Invalid external dependency pin.")
        reviewer = value["reviewer"]
        need(type(reviewer) is dict and type(reviewer.get("binding")) is dict,
             "Reviewer identity is incomplete.")
        approving = reviewer["binding"]
        need(all(isinstance(approving.get(k), str) and approving[k]
                 for k in ("native_id", "transcript_session", "transcript")),
             "Reviewer identity is incomplete.")
        # A reviewer attests to the setup; it can never operate that setup.
        # Compare both native identities and lexical Windows transcript paths.
        need(recipient["native_id"].casefold() not in
             (approving["native_id"].removeprefix("local_").casefold(),
              approving["transcript_session"].casefold())
             and native_snapshot.native_local_path(recipient["transcript"]) !=
                 native_snapshot.native_local_path(approving["transcript"]),
             "The approval chat cannot be the operator.")
        reader = value["external"]["reply_reader"]
        relative_reader = "preview/ade_verify_codex33.py"
        need(Path(reader["path"]) == Path(value["app_root"]) / relative_reader
             and reader["sha256"] == package.get(relative_reader),
             "The reply reader must match the installed package copy.")
        vault = value["vault"]
        need(set(vault) == {"path", "registry", "identity", "schema_sha256"}
             and type(vault["identity"]) is list and len(vault["identity"]) == 2
             and all(type(n) is int for n in vault["identity"])
             and HEX.fullmatch(vault["schema_sha256"]), "Invalid vault identity.")
        from store_adoption import pins
        pins(value.get("store_adoptions", []))
        if m2c:
            m2c_setup.validate(value)
        elif m2b:
            from m2b_admission import validate
            validate(value)
        self._raw = encoded(value)
        self.sha256 = hashlib.sha256(self._raw).hexdigest()

    @property
    def value(self):
        return json.loads(self._raw)

    def adoption_context(self):
        from store_adoption import context
        return context(self.value)

    def proposal(self, issued):
        need(type(issued) in (int, float) and math.isfinite(issued), "Invalid issue time.")
        plan = {"schema": "ade-everyday-setup-question/1", "setup_sha256": self.sha256,
                "intent_sha256": self.sha256, "issued_unix": issued,
                "expires_unix": issued + 1800, "recipient": D1,
                "account": self.value["recipient"]["account"]}
        if self.value['schema'] == 'ade-everyday-setup/2':
            from m2b_admission import QUESTION
            b = self.value['operator']['binding']
            plan.update(schema=QUESTION, operator={k:b[k] for k in ('native_id','transcript_session','account')})
        elif self.value['schema']=='ade-everyday-setup/3':
            import m2c_setup
            h=self.value['hybrid']
            plan.update(schema=m2c_setup.QUESTION,hybrid={
                'workspaces':[h['workspaces'][k]['path'] for k in sorted(h['workspaces'])],
                'managed_providers':sorted(h['binaries']), 'linked_providers':['claude','codex','gemini'],
                'enrollment_sha256':digest(h)})
        return plan


def setup_question(plan):
    need(plan.get("schema") in ("ade-everyday-setup-question/1", "ade-everyday-setup-question/2", "ade-everyday-setup-question/3")
         and plan.get("recipient") == D1 and HEX.fullmatch(plan.get("setup_sha256", "")),
         "Invalid setup question.")
    if plan['schema'] == 'ade-everyday-setup-question/2':
        from m2b_admission import question
        return question(plan)
    if plan['schema']=='ade-everyday-setup-question/3':
        from m2c_setup import question
        return question(plan)
    return ("Approve this Everyday ADE v1 setup once?\n"
            "Fixed Codex chat: " + D1 + "; account: " + plan["account"] + ".\n"
            "Allow text messages, owner-message capture and read-only native reply verification "
            "only after an explicit Start preview and confirmation.\n"
            "One unresolved delivery holds later messages. Unknown delivery is never resent. "
            "Stop drains local work; stopping the dashboard server ends ADE. Closing a tab does not.\n"
            "History is retained. No automatic restart. Changed setup requires new approval.\n"
            "Exact setup SHA256 " + plan["setup_sha256"] + ".\n"
            "This question expires at Unix time " + str(plan["expires_unix"]) + ".\n"
            "Approve this setup?")


class NativeApproval:
    """Concrete read-only source adapter; constructed only by trusted code.

    The approved reviewer record can later be archived without erasing its
    historical Yes. Identity, account lock, complete source and row integrity
    remain required. The recipient's unarchived state is checked separately.
    """
    def __init__(self, descriptor):
        self._descriptor = encoded(descriptor)

    def collect(self, *, issuing):
        d = json.loads(self._descriptor)
        need(set(d) == {"binding", "roots", "projects", "vault", "registry"},
             "Reviewer source identity is incomplete.")
        b = d["binding"]
        records = claude_target62.all_records([Path(p) for p in d["roots"]])
        record_path, profile, meta = claude_target62.one_record(b["native_id"], records)
        before = file_hash(record_path, 4 << 20)
        identity = claude_target62.seat(b, records, vault=Path(d["vault"]),
                                       registry=Path(d["registry"]))
        need(not issuing or meta.get("isArchived") is False,
             "The approving chat is archived.")
        snap = live_prefix.read(b["transcript"], d["projects"])
        claude_target62.one_chain(snap.raw, b["transcript_session"], meta.get("cwd"),check=snap.cycle.check)
        stable = {k: identity[k] for k in claude_target62.STABLE if k != "archived"}
        need(file_hash(record_path, 4 << 20) == before
             and claude_target62.record(record_path) == meta, "The reviewer record changed.")
        live_prefix.recheck(snap)
        cycle=live_prefix._current.get()
        if cycle is not None:
            def final_record():
                need(file_hash(record_path,4 << 20)==before
                     and claude_target62.record(record_path)==meta,'The reviewer record changed.')
                again=claude_target62.seat(b,records,vault=Path(d['vault']),registry=Path(d['registry']))
                need({k:again[k] for k in claude_target62.STABLE if k!='archived'}==stable,
                     'Historical approval identity changed.')
            cycle.checks.append(final_record)
        return snap, stable

    def issue_proof(self, setup, plan, question_id, answer_id, *, now):
        cycle=live_prefix._current.get()
        return live_prefix.run(cycle.owner if cycle else self,
            lambda:self._issue_proof(setup,plan,question_id,answer_id,now=now))

    def _issue_proof(self, setup, plan, question_id, answer_id, *, now):
        need(plan == setup.proposal(plan["issued_unix"]), "Setup question scope changed.")
        snap, identity = self.collect(issuing=True)
        match = approval_match.match(snap.raw, plan,
            session_id=json.loads(self._descriptor)["binding"]["transcript_session"],
            question_uuid=question_id, answer_uuid=answer_id, now=now)
        need(match["snapshot_sha256"] == snap.sha256, "Approval snapshot mismatch.")
        seen, final = False, None
        session = json.loads(self._descriptor)["binding"]["transcript_session"]
        for line in snap.raw.split(b"\n")[:-1]:
            row = json.loads(line)
            if row.get("sessionId") != session or row.get("isSidechain"):
                continue
            if row.get("uuid") == answer_id:
                seen = True
            if seen and row.get("type") == "assistant":
                final = row.get("message", {}).get("stop_reason")
        quiet = Path(snap.path).stat()
        need(final == "end_turn" and now - quiet.st_mtime >= 15,
             "The approving chat must be quiet and complete before issuance.")
        def still_quiet():
            current = Path(snap.path).stat()
            need(current.st_size == len(snap.raw)
                 and current.st_mtime_ns == quiet.st_mtime_ns == snap.stamp[3],
                 "The approving chat must be quiet and complete before issuance.")
        still_quiet()
        live_prefix.recheck(snap)
        live_prefix.current().checks.append(still_quiet)
        # Keep complete-snapshot metadata and exact row digests, never a copy of
        # private native conversation. Later verification uses this exact prefix.
        return {"state": "SOURCE_AND_NATIVE_APPROVAL_VERIFIED", "provider": "claude",
                "setup_sha256": setup.sha256, "plan": clone(plan),
                "question": setup_question(plan), "match": match,
                "source_identity": identity, "snapshot_bytes": len(snap.raw),
                "snapshot_identity": list(snap.stamp[:2]), "verified_at": now}

    def verify_history(self, setup, proof):
        cycle=live_prefix._current.get()
        return live_prefix.run(cycle.owner if cycle else self,lambda:self._verify_history(setup,proof))

    def _verify_history(self, setup, proof):
        need(type(proof) is dict and proof.get("state") == "SOURCE_AND_NATIVE_APPROVAL_VERIFIED"
             and proof.get("provider") == "claude" and proof.get("setup_sha256") == setup.sha256,
             "This setup has not been approved.")
        plan = proof["plan"]
        need(plan == setup.proposal(plan["issued_unix"]) and proof["question"] == setup_question(plan),
             "The approved setup question changed.")
        snap, identity = self.collect(issuing=False)
        size = proof["snapshot_bytes"]
        need(type(size) is int and 0 < size <= len(snap.raw) and
             list(snap.stamp[:2]) == proof["snapshot_identity"] and
             identity == proof["source_identity"], "Historical approval source changed.")
        prefix = snap.raw[:size]
        need(prefix.endswith(b"\n") and hashlib.sha256(prefix).hexdigest() == proof["match"]["snapshot_sha256"],
             "Historical approval snapshot changed.")
        match = approval_match.match(prefix, plan,
            session_id=proof["match"]["session_id"],
            question_uuid=proof["match"]["question_uuid"],
            answer_uuid=proof["match"]["answer_uuid"], now=proof["verified_at"])
        need(match == proof["match"], "Historical approval rows changed.")
        live_prefix.recheck(snap)
        return digest(proof)


class Bindings:
    """Recheck immutable files and mutable owning-source identity before effects.

    Fixture construction is explicitly confined to one synthetic root. The real
    constructor has no fixture/profile/path fallback. This class never launches
    a process or opens any vault with write access.
    """
    def __init__(self, setup, *, fixture_root=None):
        self.setup = setup
        self._cycle_lock = threading.RLock()
        self.fixture_root = plain(fixture_root) if fixture_root is not None else None
        v = setup.value
        self.operator_source = None
        if v['schema'] in ('ade-everyday-setup/2','ade-everyday-setup/3'):
            from m2b_admission import OperatorSource
            self.operator_source = OperatorSource(v)
        if self.fixture_root is None:
            need(1 <= len(v["package"]) <= 256 and {
                "INSTALL-MANIFEST.json", "assembly-v1.json", "FREEZE-v1.json", "release.json", "preview/release_root.py",
                "garden_control.py", "garden-control.mjs", "default-config.json", "README.txt",
                "preview/everyday_entry.py", "preview/everyday_admission.py",
                "preview/everyday_runtime.py", "preview/everyday_consistency.py",
                "preview/everyday_control.py", "preview/assembly.py", "preview/serve.py",
                "preview/messaging.py", "preview/store_adoption.py", "preview/everyday_timing.py", "preview/everyday.mjs", "preview/reply_capture.py", "preview/approval_match.py"
            } <= v["package"].keys(), "The installed application inventory is incomplete.")
            manifest_path = safe_path(Path(v['app_root']) / 'INSTALL-MANIFEST.json', Path(v['app_root']))
            manifest, manifest_sha = read_json(manifest_path, 262144, with_digest=True)
            need(manifest_sha == v['package']['INSTALL-MANIFEST.json'] and
                 type(manifest) is dict and manifest.get('schema') == 'ade-install-manifest/1' and
                 type(manifest.get('files')) is dict and
                 set(manifest['files']) | {'INSTALL-MANIFEST.json', 'FREEZE-v1.json'} == set(v['package']) and
                 all(type(item) is dict and item.get('sha256') == v['package'][name]
                     for name, item in manifest['files'].items()),
                 'The setup package and sealed inventory differ.')
            from release_root import Release
            descriptor = safe_path(Path(v['app_root']) / 'release.json', Path(v['app_root']))
            need(file_hash(descriptor, 4096) == v['package']['release.json'], 'The release descriptor changed.')
            with descriptor.open('rb') as stream:
                release_raw = stream.read(4097)
            need(hashlib.sha256(release_raw).hexdigest() == v['package']['release.json'],
                 'The release descriptor changed while reading.')
            Release(release_raw).require_root(v['app_root'])
            need(Path(v["data_root"]) == host.home() / ".cairn" / "ade",
                 "The permanent data root changed.")
            need(Path(v["external"]["python"]["path"]).resolve() == Path(sys.executable).resolve(),
                 "The installed Python runtime changed.")
        else:
            need(not self.fixture_root.is_relative_to(host.home() / ".cairn")
                 and not self.fixture_root.is_relative_to(host.home() / ".codex"),
                 "Fixtures cannot use real vault or native profile roots.")
            paths = [v["data_root"], v["app_root"], v["garden"]["path"], v["config"]["path"],
                     v["vault"]["path"], v["vault"]["registry"],
                     v["recipient"]["profile"], v["recipient"]["transcript"],
                     *[p["path"] for p in v["external"].values()],
                     v["reviewer"]["projects"], v["reviewer"]["vault"], v["reviewer"]["registry"],
                     v["reviewer"]["binding"]["transcript"], *v["reviewer"]["roots"]]
            if self.operator_source is not None:
                from m2b_admission import paths as operator_paths
                paths.extend(operator_paths(v))
            if v['schema']=='ade-everyday-setup/3':
                from m2c_setup import paths as hybrid_paths
                paths.extend(hybrid_paths(v))
            need(all(plain(p, absent=True).is_relative_to(self.fixture_root) for p in paths),
                 "Fixture paths escaped their synthetic root.")

    def prove(self, operation):
        # Private per-instance cycle; never accepts caller-supplied evidence.
        with self._cycle_lock:
            if self.operator_source is None:return live_prefix.run(self,operation)
            with self.operator_source.lock:return live_prefix.run(self,operation)

    def recheck(self, effect="start"):
        def check():
            cycle=live_prefix.current()
            if self not in cycle.memo:
                cycle.memo[self]=self._recheck(effect)
                cycle.checks.append(lambda:self._recheck(effect))
            return cycle.memo[self]
        return self.prove(check)

    def _recheck(self, effect):
        v = self.setup.value
        m2c=v['schema']=='ade-everyday-setup/3'
        need(os.environ.get("CAIRN_NO_REDACT") != "1", "The capture rules changed: redaction is disabled.")
        plain(v["data_root"], absent=True)
        root = plain(v["app_root"])
        for relative, pin in v["package"].items():
            need(file_hash(safe_path(root / relative, root)) == pin,
                 "The application files changed: " + relative)
        for name, pin in (("Garden integration", v["garden"]), ("configuration", v["config"]),
                          *v["external"].items()):
            need(file_hash(pin["path"]) == pin["sha256"], "The " + name + " files changed.")
        from store_adoption import records
        records(v["data_root"], v.get("store_adoptions", []))
        if m2c:
            from m2c_setup import recheck
            recheck(v)
        cfg = read_json(v["config"]["path"])
        capture = cfg.get("cairn_capture", {})
        seat = cfg.get("members", {}).get("codex", {})
        fields = {"schema", "store_directory", "members", "legacy_feed", "context_monitor", "cairn_capture"}
        if self.operator_source is not None:
            from m2b_admission import capture_config
            fields.add('workspace_features')
            need(cfg.get('members',{}).get('claude') == v['operator']['binding']
                 and encoded(cfg.get('workspace_features')) == encoded(v['workspace_features'])
                 and capture.get('claude_reader') == capture_config(v),
                 'The operator, workspace or Claude capture binding changed.')
            self.operator_source.recheck()
        else:
            need(cfg.get('members',{}).get('claude',{}).get('kind') == 'unavailable'
                 and 'claude_reader' not in capture, 'The configuration enables an unsupported feature.')
        need(set(cfg) == fields
             and cfg.get("schema") == ("ade-local-messaging/2" if m2c else "ade-local-messaging/1") and
             Path(cfg.get("store_directory", "")) == Path(v["data_root"]) / "messaging-state"
             and set(cfg.get("members", {})) <= {"codex", "claude"}
             and cfg.get("legacy_feed") == {"enabled": False}
             and cfg.get("context_monitor") == {"lifetime": "disabled"},
             "The configuration enables an unsupported feature.")
        b = v["recipient"]
        need(seat.get("kind") == "codex_queue" and seat.get("native_id") == D1
             and seat.get("transcript") == b["transcript"]
             and seat.get("executable") == v["external"]["codex"]["path"]
             and seat.get("executable_sha256") == v["external"]["codex"]["sha256"],
             "The selected chat or executable changed.")
        need(capture.get("enabled") is True and capture.get("account") == b["account"]
             and capture.get("vault_path") == v["vault"]["path"]
             and capture.get("existing_schema_sha256") == v["vault"]["schema_sha256"],
             "The capture rules or account changed.")
        writer, redactor, reader = (v["external"][n] for n in ("writer", "redactor", "reply_reader"))
        need(Path(capture.get("source_root", "")) / "cairn" / "vault.py" == Path(writer["path"])
             and Path(capture.get("source_root", "")) / "cairn" / "redact.py" == Path(redactor["path"])
             and capture.get("pins") == {"vault.py": writer["sha256"], "redact.py": redactor["sha256"]}
             and capture.get("codex_reader") == {"reader_path": reader["path"], "reader_sha256": reader["sha256"],
                 "redact_path": redactor["path"], "redact_sha256": redactor["sha256"], "account": b["account"]},
             "The capture writer, redactor or reply reader binding changed.")
        vault = plain(v["vault"]["path"])
        info = vault.stat()
        need([info.st_dev, info.st_ino] == v["vault"]["identity"], "The vault identity changed.")
        reg = read_json(v["vault"]["registry"])
        names = [k for k in reg if k.casefold() == b["account"].casefold()]
        need(len(names) == 1 and reg[names[0]].get("stable_id") == b["stable_id"]
             and reg[names[0]].get("id_kind") == "openai_account_id"
             and sum(x.get("stable_id") == b["stable_id"] for x in reg.values()) == 1,
             "The selected account registry changed.")
        profile = plain(b["profile"])
        state = safe_path(profile / "state_5.sqlite", profile)
        with closing(ro(vault)) as db, closing(ro(state)) as native:
            need(schema_hash(db) == v["vault"]["schema_sha256"], "The vault schema changed.")
            account = db.execute("SELECT account,account_locked FROM sessions WHERE id=?", ("codex-" + D1,)).fetchone()
            need(account is not None and tuple(account) == (b["account"], 1), "The native account lock changed.")
            row = native.execute("SELECT archived,rollout_path,cwd,originator,creator_account_id FROM threads WHERE id=?", (D1,)).fetchone()
            need(row is not None and row["archived"] == 0 and row["creator_account_id"] == b["stable_id"]
                 and row["originator"] == b["originator"] and native_snapshot.native_local_path(row["rollout_path"]) == Path(b["transcript"])
                 and Path(host.display_path(row["cwd"])) == Path(b["cwd"]),
                 "The selected chat or account changed.")
        source = safe_path(b["transcript"], profile / "sessions")
        # Only the immutable identity header is needed here. An actively running
        # native chat can have an incomplete tail; the reply reader handles it.
        with source.open("rb") as stream:
            before = os.fstat(stream.fileno())
            raw = stream.readline(1048577)
            need(raw.endswith(b"\n") and len(raw) <= 1048576, "Native identity header is incomplete.")
            item = json.loads(raw, object_pairs_hook=claude_target62._pairs)
            meta = item.get("payload", {})
            need(item.get("type") == "session_meta" and meta.get("id") == meta.get("session_id") == D1
                 and meta.get("account_scoped") is True and meta.get("creator_account_id") == b["stable_id"]
                 and meta.get("source") == "vscode" and meta.get("originator") == b["originator"]
                 and Path(meta.get("cwd", "")) == Path(b["cwd"]), "Native source identity changed.")
            stream.seek(0)
            need(stream.read(len(raw)) == raw and [source.stat().st_dev, source.stat().st_ino] ==
                 [before.st_dev, before.st_ino], "Native identity changed during verification.")
        return self.setup.sha256


class Grants:
    def __init__(self, setup, bindings):
        need(type(setup) is Setup and type(bindings) is Bindings and bindings.setup.sha256 == setup.sha256,
             "A trusted setup boundary is required.")
        self.setup, self.bindings = setup, bindings
        self.source = NativeApproval(setup.value["reviewer"])
        self.root = Path(setup.value["data_root"])
        self.directory = self.root / "approvals" / setup.sha256

    def records(self):
        directory = safe_path(self.directory, self.root, absent=True)
        if not directory.exists():
            return []
        files = sorted(directory.iterdir())
        need(len(files) <= 4096, "The approval history exceeds its inspection bound.")
        records = []
        for p in files:
            safe_path(p, self.root)
            need(p.suffix == ".json" and UID.fullmatch(p.stem), "The approval history needs attention.")
            value = read_json(p, 131072)
            need(value.get("id") == p.stem and value.get("setup_sha256") == self.setup.sha256
                 and value.get("schema") == "ade-setup-record/1", "An approval record is malformed.")
            body = {k: v for k, v in value.items() if k != "sha256"}
            need(value.get("sha256") == digest(body), "An approval receipt changed.")
            need(value.get("kind") in ("grant", "revoke", "supersede"), "Unknown approval history record.")
            records.append(value)
        return records

    def _append(self, kind, **fields):
        value = dict(schema="ade-setup-record/1", id=str(uuid.uuid4()), kind=kind,
                     setup_sha256=self.setup.sha256, **fields)
        value["sha256"] = digest(value)
        immutable(self.directory / (value["id"] + ".json"), value, self.root)
        return value

    def issue(self, plan, question_id, answer_id, *, clock=time.time):
        """Later explicit native issuance gate; never called by Start or preview."""
        def check():
            self.bindings.recheck("issue")
            need(not self.records(), "This setup already has approval history; review it explicitly.")
            proof=self.source.issue_proof(self.setup,plan,question_id,answer_id,now=clock())
            need(clock()<=plan["expires_unix"],"Approval changed or expired during issuance.")
            live_prefix.current().checks.append(lambda:need(not self.records()
                and clock()<=plan["expires_unix"],"Approval changed or expired during issuance."))
            return proof
        proof=self.bindings.prove(check)
        return self._append("grant", proposal=self.setup.value, proof=proof)

    def verify(self):
        return self.bindings.prove(self._verify)

    def _verify(self):
        self.bindings.recheck("approval")
        records = self.records()
        need(records and not any(r["kind"] in ("revoke", "supersede") for r in records),
             "This setup has not been approved or has been revoked.")
        need(len(records) == 1 and records[0]["kind"] == "grant", "The setup approval is ambiguous.")
        grant = records[0]
        need(grant["proposal"] == self.setup.value, "The approved setup changed.")
        self.source.verify_history(self.setup, grant["proof"])
        live_prefix.current().checks.append(lambda:need(self.records()==records,'The setup grant changed.'))
        return grant["sha256"]

    def revoke(self, *, reason, superseded_by=None):
        """Fail-closed trusted local revocation, never exposed as a remote route.

        Revocation removes authority and cannot issue a replacement grant.
        The controller must require the owner's explicit revoke action.
        """
        need(isinstance(reason, str) and 0 < len(reason) <= 500, "A revocation reason is required.")
        need(superseded_by is None or HEX.fullmatch(superseded_by), "Invalid replacement setup.")
        return self._append("revoke" if superseded_by is None else "supersede",
                            reason=reason, superseded_by=superseded_by)
