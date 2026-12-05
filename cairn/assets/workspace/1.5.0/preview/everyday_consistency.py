"""Bounded read-only inspection for an explicit Start preview.

Never imports the writer, Messaging, a worker or a native dispatch adapter.
The preview functions never create a schema or recover a journal. A hot journal
is disclosed for explicit recovery. The separate recover_hot_journal function
is an admitted effect for a contained recovery-only child, never a preview.
"""
import platform_api as host
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
import secrets
import threading
import uuid


class InspectionHeld(ValueError):
    pass


# Exact final M1 constructor/capture schema, measured in a guarded synthetic
# fixture. Metadata rows are not part of this schema pin.
OUTBOX_SCHEMA_SHA256 = '2f81fe2147bdd5af74885a566c1e8b9cf515a198df738131264a217e4def6c57'


def schema_digest(db):
    rows=[list(row) for row in db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name")]
    return digest(rows)


def verify_outbox(db, root, *, seconds=.5, adoption=None, config_raw=None):
    """Read-only internal consistency; external capture truth remains audited.

    Never treats a receipt's existence as proof of its external effect. Native
    uncertainty remains unresolved until the native parser sees exact evidence.
    """
    started=time.monotonic()
    import message_store_v2 as store_v2
    import message_store_v3 as store_v3
    import message_request_v2 as request_v2
    import workspace_policy
    try:version=store_v3.schema_version(db,OUTBOX_SCHEMA_SHA256)
    except ValueError as exc:raise InspectionHeld(str(exc)) from exc
    row=db.execute("SELECT value FROM metadata WHERE key='everyday_owner'").fetchone()
    cid=db.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()
    if row is None or cid is None or len(row[0])>4096:
        raise InspectionHeld('The message store has no exact ownership record.')
    if config_raw is None:
        config_path=safe_path(Path(root)/'messaging-config.json',root)
        with config_path.open('rb') as stream:raw=stream.read(65537)
    else:
        # Stopped adoption verifies the exact historical bytes from its pinned
        # receipt while the installed config already names the new version.
        raw=config_raw
    if type(raw) is not bytes or not 0<len(raw)<=65536:
        raise InspectionHeld('The configuration exceeds its bound.')
    from store_adoption import verify_owner
    expected=verify_owner(row[0],cid[0],root,raw,adoption)
    config=json.loads(raw.decode('utf-8-sig'))
    try:policy_version=workspace_policy.version(config)
    except ValueError as exc:raise InspectionHeld(str(exc)) from exc
    if policy_version!=version:raise InspectionHeld('The request schema differs from the admitted workspace policy.')
    m2b=version>=2
    def check_budget():
        if time.monotonic()-started>=seconds:
            raise InspectionHeld('Message history exceeds the bounded inspection time.')
    slots={}
    if version==3:
        if db.execute("SELECT 1 FROM deliveries WHERE state NOT IN ('REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') LIMIT 1").fetchone():
            raise InspectionHeld('Resolve retained fixed-seat deliveries before slot adoption.')
        try:slots=store_v3.verify_history(db,root,check_budget)
        except ValueError as exc:raise InspectionHeld(str(exc)) from exc
    binding=config['members']['codex']
    if binding.get('kind')!='codex_queue' or binding.get('native_id')!='00000000-0000-4000-8000-000000000001':
        raise InspectionHeld('The message store has a different recipient.')
    if m2b and (set(config['members'])!={'codex','claude'} or config['members']['claude'].get('kind')!='claude_file_inbox'):
        raise InspectionHeld('The workspace has different fixed recipients.')
    for table in (('resends','seat_transfers','deferred_arrivals') if m2b else ('attachments','resends','seat_transfers','deferred_arrivals')):
        if db.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone():
            raise InspectionHeld('The message store contains effects outside Everyday M1.')
    for table in ('deliveries','events','observations','maintenance_capture_intents','maintenance_capture_receipts')+(
            ('message_requests_v2','attachments','message_conversations') if m2b else ()):
        if db.execute('SELECT 1 FROM '+table+' x LEFT JOIN messages m ON m.id=x.message_id WHERE m.id IS NULL LIMIT 1').fetchone():
            raise InspectionHeld('A retained record has no saved owner message.')
    if db.execute('SELECT 1 FROM everyday_refusals r JOIN messages m ON m.id=r.id LIMIT 1').fetchone():
        raise InspectionHeld('A terminal refusal conflicts with a saved message.')
    if db.execute('SELECT 1 FROM maintenance_capture_receipts r LEFT JOIN maintenance_capture_intents i ON i.message_id=r.message_id WHERE i.message_id IS NULL LIMIT 1').fetchone():
        raise InspectionHeld('A capture receipt has no preceding durable intent.')
    recipients_clause="recipient NOT IN ('claude','codex')" if m2b else "recipient!='codex'"
    if db.execute("SELECT 1 FROM deliveries WHERE "+recipients_clause+" OR state NOT IN ('SAVED','DISPATCH_INTENT','QUEUED','CONSUMED','DELIVERY_UNKNOWN','REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE','SOURCE_CONFLICT') LIMIT 1").fetchone():
        raise InspectionHeld('A delivery has an unexpected recipient or state.')
    checked=set()
    for mid,body,recipients,request_sha,origin,author,saved_binding,text in db.execute(
            'SELECT m.id,m.body,m.recipients,m.request_sha,m.origin,m.author,d.binding,d.envelope '
            'FROM messages m LEFT JOIN deliveries d ON d.message_id=m.id'):
        if time.monotonic()-started>=seconds:
            raise InspectionHeld('Message history exceeds the bounded inspection time.')
        if mid in checked:continue
        if mid in slots:
            checked.add(mid);continue
        if m2b:
            try:
                request=store_v2.load(db,mid)
                if request is not None:
                    store_v2.verify(db,request,config['members'],Path(root)/'attachments')
                    from image_storage import Store
                    for image in request['owner']['attachments']:Store(Path(root)/'attachments').image(image)
                    checked.add(mid);continue
                if db.execute('SELECT 1 FROM attachments WHERE message_id=?',(mid,)).fetchone():
                    raise InspectionHeld('A legacy text message has unexpected image metadata.')
            except ValueError as exc:raise InspectionHeld(str(exc)) from exc
        title=' '.join(''.join(ch if ch.isprintable() else ' ' for ch in body).split())[:60] or '(message)'
        expected_text=('ADE: '+title+'\n[ADE user message '+mid+']\n'
            'Origin: the owner typed this in the authorized standalone ADE.\n'
            'Recipients: '+binding['label']+'\n'
            'This is a message, not a blanket approval or a change to tool permissions. '
            'Reply normally in this native chat; ADE reads the source-backed response.\n'
            '--- BEGIN USER MESSAGE ---\n'+body+'\n--- END USER MESSAGE ---')
        if (origin!='local_same_origin_ade' or author!='Owner' or recipients!='["codex"]'
                or request_sha!=digest({'text':body,'recipients':['codex'],'probe':False})
                or saved_binding!=encoded(binding).decode() or text!=expected_text):
            raise InspectionHeld('A saved message or its native envelope changed.')
    sql=('SELECT m.rowid,m.id,m.created,m.body,m.recipients,m.request_sha,m.origin,m.author,'
         'i.source_sha,r.source_sha,r.body FROM maintenance_capture_intents i '
         'JOIN messages m ON m.id=i.message_id LEFT JOIN maintenance_capture_receipts r ON r.message_id=i.message_id')
    for values in db.execute(sql):
        if time.monotonic()-started>=seconds:
            raise InspectionHeld('Capture history exceeds the bounded inspection time.')
        from owner_capture_source import owner_source, capture_identity
        try:source=owner_source(db,values[:8])
        except ValueError as exc:raise InspectionHeld(str(exc)) from exc
        fingerprint=digest(source)
        if values[8]!=fingerprint or (values[9] is not None and values[9]!=fingerprint):
            raise InspectionHeld('A capture intent or receipt differs from its saved message.')
        if values[10] is not None:
            if len(values[10])>4096:raise InspectionHeld('A capture receipt exceeds its bound.')
            receipt=json.loads(values[10])
            expected_id,source_sha=capture_identity(source,cid[0])
            if (receipt.get('state') not in ('CAPTURED','CAPTURED_REDACTED')
                    or receipt.get('node_id')!=expected_id or receipt.get('session')!='ade-'+cid[0]
                    or receipt.get('source_sha256')!=source_sha):
                raise InspectionHeld('A capture receipt has the wrong identity.')
    return expected


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def safe_path(path, root, *, absent=False):
    path, root = Path(path), Path(root)
    if not path.is_absolute() or not root.is_absolute() or ".." in path.parts:
        raise InspectionHeld("An exact absolute data path is required.")
    for p in (path, *path.parents):
        try:
            s = p.lstat()
        except FileNotFoundError:
            if absent:
                continue
            raise InspectionHeld("The message store is missing.")
        if host.is_link(s):
            raise InspectionHeld("The data path contains a link or junction.")
    result, base = path.resolve(), root.resolve()
    if result == base or not result.is_relative_to(base):
        raise InspectionHeld("The message store is outside its approved folder.")
    return result


def signature(path):
    s = Path(path).stat()
    if not stat.S_ISREG(s.st_mode):
        raise InspectionHeld("The message store is not a regular file.")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]


def read_json(path, limit=65536, *, with_digest=False):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise InspectionHeld("The recovery record exceeds its read limit.")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise InspectionHeld("The recovery record has duplicate keys.")
            result[key] = value
        return result
    def constant(_):
        raise InspectionHeld("The recovery record has a nonfinite value.")
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    return (value, hashlib.sha256(raw).hexdigest()) if with_digest else value


def previous_shutdown(root, boot):
    """The controller supplies the boot from its durable lifecycle index.

    Never infer a clean shutdown merely because no previous boot was supplied.
    The runtime/controller must bind the index tip into the preview digest.
    """
    if boot is None:
        return {"state": "UNKNOWN", "detail": "Previous shutdown is not established."}
    if (not isinstance(boot, str) or len(boot) != 32
            or any(c not in "0123456789abcdef" for c in boot)):
        raise InspectionHeld("The previous runtime identity is invalid.")
    directory = safe_path(Path(root) / "sessions" / boot, root, absent=True)
    start_path = safe_path(directory / "start.json", root, absent=True)
    stop_path = safe_path(directory / "shutdown.json", root, absent=True)
    if not start_path.exists():
        raise InspectionHeld("The previous start record is missing.")
    start = read_json(start_path)
    if start.get("boot") != boot:
        raise InspectionHeld("The previous start record does not match its runtime.")
    if not stop_path.exists():
        return {"state": "UNCLEAN", "boot": boot,
                "detail": "The previous runtime has no completed shutdown receipt."}
    commit_path = safe_path(directory / "shutdown-commit.json", root, absent=True)
    # Failed or interrupted receipt writes are retained and never earn CLEAN.
    # A commit's presence proves the receipt fsync returned before commit began.
    # Its own incomplete bytes cannot pass parsing/identity/hash validation.
    try:
        stop, stop_sha256 = read_json(stop_path, with_digest=True)
        commit = read_json(commit_path) if commit_path.exists() else {}
        if not isinstance(stop, dict) or not isinstance(commit, dict):
            raise ValueError("Invalid terminal object")
    except (ValueError, OSError, InspectionHeld):
        return {"state": "UNCLEAN", "boot": boot,
                "detail": "The previous shutdown receipt is incomplete or unreadable."}
    committed = (set(commit) == {"schema", "boot", "mode", "receipt_sha256",
                                "package_sha256", "receipt_fsync_completed", "within_stop_deadline"}
                 and commit.get("schema") == "ade-parent-stop-commit/1"
                 and commit.get("boot") == boot and commit.get("mode") == "normal"
                 and commit.get("receipt_sha256") == stop_sha256
                 and commit.get("package_sha256") == stop.get("package_sha256")
                 and commit.get("receipt_fsync_completed") is True
                 and commit.get("within_stop_deadline") is True)
    valid = (committed and stop.get("schema") == "ade-everyday-parent-stop/1"
             and stop.get("mode") == "normal" and stop.get("forced") is False
             and type(stop.get("exit_code")) is int and stop.get("exit_code") == 0
             and stop.get("reason") is None and stop.get("boot") == boot and stop.get("setup_sha256") == start.get("setup_sha256")
             and isinstance(start.get("setup_sha256"), str)
             and len(start["setup_sha256"]) == 64
             and stop.get("state") == "CLEAN" and stop.get("child_exited") is True
             and stop.get("listener_closed") is True and stop.get("workers_closed") is True)
    return {"state": "CLEAN" if valid else "UNCLEAN", "boot": boot,
            "receipt_sha256": stop_sha256,
            "detail": "Local shutdown was verified; native work may continue."
                      if valid else "The previous shutdown needs inspection."}


def inspect_store(root, *, prior_boot=None, seconds=.5, max_queue=128, adoption=None):
    root = Path(root)
    if not root.is_absolute():
        raise InspectionHeld("An exact absolute data root is required.")
    if type(max_queue) is not int or not 1 <= max_queue <= 256:
        raise InspectionHeld("Invalid preview row limit.")
    if type(seconds) not in (int, float) or not 0 < seconds <= 2:
        raise InspectionHeld("Invalid preview time limit.")
    path = safe_path(root / "messaging-state" / "messages.sqlite3", root, absent=True)
    previous = previous_shutdown(root, prior_boot)
    result = {"schema": "ade-start-preview/1", "previous": previous,
              "dispatch_allowed": False, "queued": [], "actions": []}
    if not path.exists():
        if adoption and adoption.get('pins'):
            from store_adoption import AdoptionHeld
            raise AdoptionHeld('ADOPTION_INVALID')
        if prior_boot is not None:
            raise InspectionHeld("The existing message store is missing.")
        result.update(state="FIRST_RUN", previous={"state": "FIRST_RUN"},
                      message_count=0, queue_count=0, capture_backlog=0, file_identity=None,
                      actions=["Create the permanent message store after explicit Start."])
        result["revision"] = digest(result)
        return result
    before = signature(path)
    # Read-only SQLite may still require a WAL shared-memory file. This package
    # admits PERSIST rollback journaling, so refuse WAL rather than create shm.
    for suffix in ("-wal", "-shm"):
        extra = safe_path(Path(str(path) + suffix), root, absent=True)
        if extra.exists():
            raise InspectionHeld("The message store uses an unapproved WAL sidecar.")
    journal = safe_path(Path(str(path) + "-journal"), root, absent=True)
    journal_before = signature(journal) if journal.exists() else None
    if journal.exists():
        with journal.open("rb") as stream:
            header = stream.read(8)
        if any(header):
            if signature(path) != before or signature(journal) != journal_before:
                raise InspectionHeld("The interrupted transaction changed; review it again.")
            result.update(state="RECOVERY_REQUIRED", file_identity=before,
                          journal_identity=journal_before,
                          actions=["Inspect and recover the interrupted local transaction after explicit Start; then show a fresh preview before dispatch."])
            result["revision"] = digest(result)
            return result
    started = time.monotonic()
    progress = [0]
    def bounded():
        progress[0] += 100
        return int(progress[0] > 200000 or time.monotonic() - started > seconds)
    try:
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True,
                             timeout=.05) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA busy_timeout=50")
            db.set_progress_handler(bounded, 100)
            db.execute("BEGIN")
            verify_outbox(db,root,seconds=seconds,adoption=adoption)
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise InspectionHeld("The message store integrity check failed.")
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise InspectionHeld("The message store contains broken references.")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {"messages", "deliveries", "events", "observations"}
            if not required <= tables:
                raise InspectionHeld("The message store schema is incomplete.")
            orphan = db.execute("SELECT 1 FROM deliveries d LEFT JOIN messages m ON m.id=d.message_id WHERE m.id IS NULL LIMIT 1").fetchone()
            if orphan:
                raise InspectionHeld("A delivery has no saved owner message.")
            pending = ("SAVED", "DISPATCH_INTENT", "QUEUED", "CONSUMED", "DELIVERY_UNKNOWN", "SOURCE_CONFLICT")
            marks = ",".join("?" for _ in pending)
            count = db.execute("SELECT count(*) FROM deliveries WHERE state IN (" + marks + ")", pending).fetchone()[0]
            rows = db.execute("SELECT d.message_id,d.recipient,d.state,length(CAST(m.body AS BLOB)) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE d.state IN (" + marks + ") ORDER BY d.rowid LIMIT ?", (*pending, max_queue + 1)).fetchall()
            if 'slot_deliveries' in tables:
                slot_pending=(*pending,'TURN_FINISHED')
                slot_marks=','.join('?' for _ in slot_pending)
                query=(' FROM slot_deliveries d JOIN messages m ON m.id=d.message_id JOIN slot_events e '
                       'ON e.id=(SELECT max(id) FROM slot_events WHERE message_id=d.message_id AND slot_id=d.slot_id) '
                       'WHERE e.state IN ('+slot_marks+')')
                count+=db.execute('SELECT count(*)'+query,slot_pending).fetchone()[0]
                rows+=db.execute('SELECT d.message_id,d.slot_id,e.state,length(CAST(m.body AS BLOB))'+query+
                                 ' ORDER BY d.rowid LIMIT ?',(*slot_pending,max_queue+1)).fetchall()
                result['schema']='ade-start-preview/3'
            if len(rows) > max_queue:
                raise InspectionHeld("The queue exceeds this preview page; no Start was admitted.")
            result.update(state="INSPECTED", file_identity=before,
                          message_count=db.execute("SELECT count(*) FROM messages").fetchone()[0],
                          queue_count=count)
            captures = {"maintenance_capture_intents", "maintenance_capture_receipts"}
            if captures <= tables:
                result["capture_backlog"] = db.execute(
                    "SELECT count(*) FROM maintenance_capture_intents i LEFT JOIN maintenance_capture_receipts r "
                    "ON r.message_id=i.message_id WHERE r.message_id IS NULL").fetchone()[0]
                mismatch = db.execute(
                    "SELECT 1 FROM maintenance_capture_intents i JOIN maintenance_capture_receipts r "
                    "ON r.message_id=i.message_id WHERE i.source_sha<>r.source_sha LIMIT 1").fetchone()
                if mismatch:
                    raise InspectionHeld("A capture receipt conflicts with its durable intent.")
            elif captures & tables:
                raise InspectionHeld("The capture history schema is incomplete.")
            else:
                result["capture_backlog"] = None
            positions = {}
            for mid, recipient, state, size in rows:
                if state == "SAVED":
                    positions[recipient] = positions.get(recipient,0)+1
                result["queued"].append({"id": mid, "recipient": recipient, "state": state,
                    "position": positions[recipient] if state == "SAVED" else None,
                    "summary": str(size) + "-byte text message"})
                if state == "DISPATCH_INTENT":
                    result["actions"].append("Mark " + mid + " delivery to " + recipient + " uncertain; never resend it.")
                elif state in ("QUEUED", "CONSUMED", "DELIVERY_UNKNOWN", "SOURCE_CONFLICT", "TURN_FINISHED"):
                    result["actions"].append("Read native evidence for " + mid + " in " + recipient + "; never resend it.")
            result["actions"].append("Audit pending capture intents against durable receipts before writing new receipts.")
            db.rollback()
    except sqlite3.Error as exc:
        raise InspectionHeld("The message store could not be inspected within the read-only budget.") from exc
    finally:
        # sqlite3.Connection context managers do not close connections.
        if "db" in locals():
            db.close()
    after_journal = signature(journal) if journal.exists() else None
    if (signature(path) != before or after_journal != journal_before
            or Path(str(path) + "-wal").exists() or Path(str(path) + "-shm").exists()):
        raise InspectionHeld("The queue changed; review it again.")
    result["revision"] = digest(result)
    return result


def create_record(path, value, root):
    """Unique durable record; failed/partial records are retained, never retried."""
    path = safe_path(path, root, absent=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_path(path, root, absent=True)
    raw = encoded(value)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()


class BootHistory:
    """The append-only start chain IS the durable boot index.

    The owning controller must hold its exclusive owner lock for reserve and
    shutdown. Concurrent reservations create a detectable fork, never a clean
    history. Missing, malformed or partially written records always hold.
    """
    def __init__(self, root):
        self.root = Path(root)

    def scan(self):
        directory = safe_path(self.root / "sessions", self.root, absent=True)
        if not directory.exists():
            return {"tip": None, "count": 0, "revision": digest([]), "previous": {"state": "FIRST_RUN"}}
        entries = list(directory.iterdir())
        if len(entries) > 4096:
            raise InspectionHeld("The boot history exceeds its inspection bound.")
        chain = []
        for entry in entries:
            safe_path(entry, self.root)
            boot = entry.name
            if not entry.is_dir() or len(boot) != 32 or any(c not in "0123456789abcdef" for c in boot):
                raise InspectionHeld("The boot history contains an unexpected entry.")
            path = safe_path(entry / "start.json", self.root, absent=True)
            if not path.exists():
                raise InspectionHeld("An incomplete start reservation needs attention.")
            start = read_json(path)
            if (start.get("schema") != "ade-everyday-start/1" or start.get("boot") != boot
                    or type(start.get("sequence")) is not int or start["sequence"] < 1):
                raise InspectionHeld("A start reservation is malformed.")
            for field in ("setup_sha256", "grant_sha256", "preview_revision"):
                pin = start.get(field)
                if not isinstance(pin, str) or len(pin) != 64 or any(c not in "0123456789abcdef" for c in pin):
                    raise InspectionHeld("A start reservation has an invalid binding.")
            terminal = previous_shutdown(self.root, boot)
            chain.append((start["sequence"], boot, start, terminal))
        chain.sort()
        previous = None
        for sequence, boot, start, terminal in chain:
            if sequence != (1 if previous is None else previous[0] + 1) or start.get("previous_boot") != (previous[1] if previous else None):
                raise InspectionHeld("The boot history has a gap or concurrent reservation.")
            previous = (sequence, boot)
        return {"tip": previous[1] if previous else None, "count": len(chain),
                "revision": digest(chain), "previous": chain[-1][3] if chain else {"state": "FIRST_RUN"}}

    def reserve(self, *, expected_revision, setup_sha256, grant_sha256, preview_revision, generation, boot=None):
        before = self.scan()
        if before["revision"] != expected_revision:
            raise InspectionHeld("The boot history changed; review Start again.")
        boot = boot or uuid.uuid4().hex
        if not isinstance(boot, str) or len(boot) != 32 or any(c not in "0123456789abcdef" for c in boot):
            raise InspectionHeld("Invalid new boot identity.")
        start = {"schema": "ade-everyday-start/1", "boot": boot, "sequence": before["count"] + 1,
                 "previous_boot": before["tip"], "setup_sha256": setup_sha256,
                 "grant_sha256": grant_sha256, "preview_revision": preview_revision,
                 "generation": generation, "reserved_at": time.time()}
        create_record(self.root / "sessions" / boot / "start.json", start, self.root)
        # This also validates all caller-provided binding hashes. A failed check
        # leaves the reservation visibly incomplete, never launches or retries.
        after = self.scan()
        if after["tip"] != boot or after["count"] != before["count"] + 1:
            raise InspectionHeld("The new start reservation is not the unique boot tip.")
        return start


def native_recheck(row, expected_binding):
    """Bounded display-only native evidence from the unchanged exact parser.

    No Messaging constructor, schema write, reconciliation commit or dispatch.
    Progress is deliberately not persisted from a passive preview. A long source
    can stay UNKNOWN here and be reconciled by the admitted worker after Start.
    """
    from native_reconcile import page, verify_page
    binding = json.loads(row["binding"])
    if binding != expected_binding or binding.get("kind") not in ("codex_queue","claude_file_inbox"):
        raise InspectionHeld("The queued message names a different native chat.")
    safe_path(binding["transcript"], Path(binding["transcript"]).parent)
    state = None
    start = time.monotonic()
    result = row["state"]
    for _ in range(4):
        state, observations, result, reason, counts = page(row, state)
        verify_page(row, state)
        if state["offset"] == state["source_size_observed"] or time.monotonic() - start >= .2:
            break
    return {"state": result, "complete": state["offset"] == state["source_size_observed"],
            "source_identity": state["identity"], "observed_size": state["source_size_observed"],
            "page_sha256": state["commit_page"]["sha"], "raw_source_equality": False,
            "provenance_authenticated": False, "display_only": True}


def start_preview(root, *, setup_sha256, grant_sha256, generation, binding, recheck=native_recheck, adoption=None, bindings=None):
    """Only the trusted controller supplies scope, binding and evidence adapter.

    Caller verifies setup/approval before and after this function. Nonces bind
    this result; the confirmed handler recomputes it under the owner lock.
    """
    root = Path(root)
    m2b=bindings is not None
    if m2b and (type(bindings) is not dict or set(bindings)!={'codex','claude'} or
        bindings['codex']!=binding or bindings['codex'].get('kind')!='codex_queue' or
        bindings['claude'].get('kind')!='claude_file_inbox'):
        raise InspectionHeld('The preview needs both exact admitted recipients.')
    history = BootHistory(root)
    before = history.scan()
    path = safe_path(root / "messaging-state/messages.sqlite3", root, absent=True)
    if before["tip"] is None and path.exists():
        raise InspectionHeld("This message store has no matching boot history.")
    result = inspect_store(root, prior_boot=before["tip"], adoption=adoption)
    result.update(setup_sha256=setup_sha256, grant_sha256=grant_sha256,
                  dashboard_generation=generation, boot_index=before, native_evidence=[])
    if m2b:
        result.update(schema='ade-start-preview/3' if result['schema']=='ade-start-preview/3' else 'ade-start-preview/2',pause_by_recipient={})
    if result['schema']=='ade-start-preview/3':
        # Native slot readers must supply fresh proof after Start. Passive
        # preview never feeds slot UUIDs to the legacy recipient parser.
        result['pause_by_slot']={row['recipient']:'Waiting for exact native evidence; never resend.'
            for row in result['queued'] if row['recipient'] not in ('claude','codex') and row['state']!='SAVED'}
    if result["state"] == "INSPECTED":
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                deadline = time.monotonic() + .5
                db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
                rows = db.execute("SELECT * FROM deliveries WHERE state IN ('DISPATCH_INTENT','QUEUED','CONSUMED','DELIVERY_UNKNOWN','SOURCE_CONFLICT') ORDER BY rowid LIMIT 3").fetchall()
                recipients=[row['recipient'] for row in rows]
                if (m2b and (len(recipients)!=len(set(recipients)) or set(recipients)-set(bindings)) or
                    not m2b and (len(rows)>1 or set(recipients)-{'codex'})):
                    raise InspectionHeld("Multiple unresolved native deliveries need attention.")
                for row in rows:
                    seat=row['recipient'];label='Claude' if seat=='claude' else 'Codex'
                    try:
                        evidence = recheck(dict(row), bindings[seat] if m2b else binding)
                    except (OSError, ValueError, sqlite3.Error):
                        evidence = {"state": "UNKNOWN", "complete": False, "display_only": True}
                    result["native_evidence"].append({"id": row["message_id"], 'recipient':seat, **evidence})
                    pause="Paused: waiting to confirm whether message " + row["message_id"] + " reached " + label
                    if m2b:result['pause_by_recipient'][seat]=pause
                    else:result['pause']=pause
            finally:
                db.close()
        if inspect_store(root, prior_boot=before["tip"], adoption=adoption)["revision"] != result["revision"]:
            raise InspectionHeld("The queue changed; review it again.")
    if history.scan() != before:
        raise InspectionHeld("The boot history changed; review it again.")
    result["store_revision"] = result.pop("revision")
    result["revision"] = digest(result)
    return result


class PreviewTickets:
    """In-memory, one-use confirmation nonces; these confer no setup authority."""
    def __init__(self, *, clock=time.monotonic, seconds=120):
        if type(seconds) not in (int, float) or not 0 < seconds <= 120:
            raise InspectionHeld("Invalid preview confirmation lifetime.")
        self.clock, self.seconds = clock, seconds
        self.lock = threading.Lock()
        self.ticket = None

    def issue(self, preview):
        with self.lock:
            token = secrets.token_urlsafe(32)
            self.ticket = (token, digest(preview), self.clock())
            return token

    def consume(self, token, preview):
        with self.lock:
            ticket, self.ticket = self.ticket, None
            if ticket is None or not isinstance(token, str) or not secrets.compare_digest(token, ticket[0]):
                raise InspectionHeld("Review Start again before confirming.")
            elapsed = self.clock() - ticket[2]
            if not 0 <= elapsed <= self.seconds or digest(preview) != ticket[1]:
                raise InspectionHeld("The queue or setup changed; review it again.")
            return preview["revision"]


@contextmanager
def recovery_lock(root):
    """Own the existing outbox without importing or constructing Messaging.

    The caller also holds the controller's cross-process reservation mutex.
    Never creates a missing store or lock as part of recovery.
    """
    path = safe_path(Path(root)/'messaging-state/owner.lock', root)
    before = signature(path)
    if before[2] != 1:
        raise InspectionHeld('The message store owner lock needs attention.')
    with path.open('r+b') as stream:
        opened = os.fstat(stream.fileno())
        if [opened.st_dev, opened.st_ino] != before[:2]:
            raise InspectionHeld('The message store owner lock changed.')
        try:
            host.lock_byte(stream)
        except OSError as exc:
            raise InspectionHeld('Another workspace owns the message store.') from exc
        try:
            if signature(path)[:2] != before[:2]:
                raise InspectionHeld('The message store owner lock changed.')
            yield
        finally:
            stream.seek(0)
            host.unlock_byte(stream)


@contextmanager
def retain_journal(path):
    with host.retain_journal(path, error=InspectionHeld):
        yield


def recover_hot_journal(root, preview, *, guard, seconds=2.0, max_bytes=64 << 20, adoption=None):
    """An explicit recovery-only effect; never dispatches or creates a store.

    Trusted backend verifies the entire confirmed preview under its mutex,
    then runs this function in a contained recovery-only child. The parent
    enforces its absolute deadline because filesystem I/O can block outside
    SQLite's progress callback. This function supplies no launch authority.
    A local recovery result is NEVER a clean runtime shutdown receipt.
    """
    if (not callable(guard) or type(preview) is not dict
            or preview.get('state') != 'RECOVERY_REQUIRED'
            or preview.get('dispatch_allowed') is not False
            or type(seconds) not in (int,float) or not 0 < seconds <= 2
            or type(max_bytes) is not int or not 1024 <= max_bytes <= 64 << 20):
        raise InspectionHeld('An explicit bounded recovery preview is required.')
    host.require_supported()
    root = Path(root)
    path = safe_path(root/'messaging-state/messages.sqlite3', root)
    journal = safe_path(Path(str(path)+'-journal'), root)
    prior_boot = preview.get('previous',{}).get('boot')
    if prior_boot is None:
        raise InspectionHeld('Recovery requires an existing start reservation.')
    intent_id, result_id = str(uuid.uuid4()), str(uuid.uuid4())
    intent_path = root/'receipts'/(intent_id+'.json')
    result_path = root/'receipts'/(result_id+'.json')
    intent_written = False
    # No writer, Messaging, capture, native parser or native adapter imports.
    with recovery_lock(root), retain_journal(journal):
        guard('recovery_only')
        fresh = inspect_store(root,prior_boot=prior_boot,adoption=adoption)
        expected = preview.get('store_revision',preview.get('revision'))
        if (fresh['revision'] != expected or fresh['state'] != 'RECOVERY_REQUIRED'
                or fresh['file_identity'] != preview.get('file_identity')
                or fresh['journal_identity'] != preview.get('journal_identity')):
            raise InspectionHeld('The interrupted transaction changed; review it again.')
        db_before, journal_before = signature(path), signature(journal)
        if not 512 < journal_before[2] <= max_bytes or not 512 <= db_before[2] <= max_bytes:
            raise InspectionHeld('Recovery exceeds its bounded file-size policy.')
        with path.open('rb') as stream:
            header = stream.read(100)
        if header[:16] != b'SQLite format 3\0' or header[18:20] != b'\1\1':
            raise InspectionHeld('The interrupted store is not a rollback database.')
        with journal.open('rb') as stream:
            head = stream.read(28)
            stream.seek(-8,2)
            tail = stream.read(8)
        magic = bytes.fromhex('d9d505f920a163d7')
        if head[:8] != magic or tail == magic:
            raise InspectionHeld('The rollback journal is invalid or uses a super-journal.')
        page_size = int.from_bytes(header[16:18],'big')
        page_size = 65536 if page_size == 1 else page_size
        sector_size = int.from_bytes(head[20:24],'big')
        if (page_size < 512 or page_size > 65536 or page_size & (page_size-1)
                or int.from_bytes(head[24:28],'big') != page_size
                or sector_size < 512 or sector_size > 65536 or sector_size & (sector_size-1)):
            raise InspectionHeld('The rollback journal geometry is invalid.')
        guard('recovery_only')
        if signature(path) != db_before or signature(journal) != journal_before:
            raise InspectionHeld('The interrupted store changed during verification.')
        intent = {'schema':'ade-recovery-intent/1','id':intent_id,'result_id':result_id,
                  'prior_boot':prior_boot,'preview_revision':preview['revision'],
                  'file_identity':db_before,'journal_identity':journal_before,
                  'dispatch_allowed':False,'at':time.time()}
        create_record(intent_path,intent,root)
        intent_written = True
        started = time.monotonic()
        db = None
        try:
            guard('recovery_only')
            db = sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=.05)
            db.set_progress_handler(lambda:int(time.monotonic()-started>seconds),100)
            # These are connection-local controls; PERSIST precedes any schema
            # read. Deny DELETE at the OS handle even if SQLite behaves otherwise.
            # EXCLUSIVE is connection-local and can be set before SQLite reads
            # schema. Its rollback finalization retains the journal even while
            # the new connection still has its initial DELETE mode.
            if db.execute('PRAGMA locking_mode=EXCLUSIVE').fetchone() != ('exclusive',):
                raise InspectionHeld('Exclusive recovery was not established.')
            if db.execute('PRAGMA journal_mode=PERSIST').fetchone() != ('persist',):
                raise InspectionHeld('Persistent rollback recovery was not established.')
            db.execute('PRAGMA journal_size_limit=-1')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            def authorize(action,a,b,c,d):
                if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION):
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_PRAGMA and a in ('quick_check','foreign_key_check'):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            db.set_authorizer(authorize)
            # The first schema read completes SQLite's local hot rollback. No
            # application DDL, DML, migrations, native call or vault effect.
            db.execute('SELECT count(*) FROM sqlite_master').fetchone()
            verify_outbox(db,root,seconds=seconds,adoption=adoption)
            if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
                raise InspectionHeld('Recovered store integrity check failed.')
            if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise InspectionHeld('Recovered store contains broken references.')
            db.close()
            db = None
            guard('recovery_only')
            if (signature(path)[:2] != db_before[:2]
                    or signature(journal)[:2] != journal_before[:2]
                    or signature(journal)[2] < 28):
                raise InspectionHeld('Recovery did not retain the original files.')
            with journal.open('rb') as stream:
                if any(stream.read(28)):
                    raise InspectionHeld('The rollback journal is still active.')
            after = inspect_store(root,prior_boot=prior_boot,adoption=adoption)
            if after['state'] != 'INSPECTED' or time.monotonic()-started > seconds:
                raise InspectionHeld('Recovery did not finish within its inspection budget.')
            result = {'schema':'ade-recovery-result/1','id':result_id,'intent_id':intent_id,
                      'state':'RECOVERED_REVIEW_REQUIRED','prior_boot':prior_boot,
                      'before_revision':expected,'after_revision':after['revision'],
                      'dispatch_allowed':False,'new_confirmation_required':True,
                      'parent_exit_proven':False,'at':time.time()}
            create_record(result_path,result,root)
            return result
        except BaseException as exc:
            # Failure/partial recovery is evidence, never an implicit retry.
            if intent_written and not result_path.exists():
                create_record(result_path,{'schema':'ade-recovery-result/1','id':result_id,
                    'intent_id':intent_id,'state':'HELD','prior_boot':prior_boot,
                    'dispatch_allowed':False,'error_type':type(exc).__name__,'at':time.time()},root)
            raise
        finally:
            if db is not None:
                db.close()
