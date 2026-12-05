"""Opt-in local ADE messaging. No fixture activation, vault writes, or model polling.

Reuses the existing workspace/readers and installed native queue command. The
outbox applies the prior CHR intent-before-effect/uncertain-no-retry contract.
The server's same-origin UI is the input port; caller-supplied author/route fields
are never accepted. Local record integrity is not protection from the OS owner.
"""
from live_prefix import LiveSourceDefer
import platform_api as host
from contextlib import contextmanager, nullcontext, closing
from datetime import datetime, timezone
from pathlib import Path
import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import uuid
# serve.py verifies and executes frozen package bytes before this import. Direct
# imports retain ordinary messaging behavior but cannot attest or enable the
# follower; Follower checks this loader's completed module evidence itself.
FOLLOWER_SNAPSHOT_LOADER = (__loader__ if getattr(__loader__,'snapshot_schema',None)
    == 'ade-follower-loaded-snapshot/1' else None)
import claude_adapter
import messaging_lineage
import messaging_extras as extras
import message_request_v2 as request_v2
import message_store_v2 as store_v2
import workspace_policy
import seat_transfer
from native_titles import title_for
from ade_capture import ADECapture
from context_monitor import ContextMonitor

EVERYDAY_RECIPIENT = '00000000-0000-4000-8000-000000000001'
MAX_BYTES = 24000
SPECS_KIND = 'cairn_bridge'
SPECS_REPLY_LIMIT = 50   # accepted replies per message
SPECS_PAGE = 200         # vault rows per page
SPECS_SCAN_PAGES = 50    # hard bound: 10,000 scoped rows per reconcile
UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')

def now(): return datetime.now(timezone.utc).isoformat()
def encoded(value): return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
def digest(value): return hashlib.sha256(value.encode('utf-8')).hexdigest()

def capture_runtime_view(config_path, config):
    """Resolve install-managed capture pins without changing the transfer revision.

    Only two pins may change. The hash binds the complete raw capture block,
    including enablement, account, vault, source root and old pins. Return one
    private effective view and the policy byte hash for startup admission.
    A present invalid policy never falls back to the raw configuration.
    """
    path=Path(config_path).parent/'seat-transfer-policy.json'
    try:raw=path.read_bytes()
    except FileNotFoundError:return config,None
    try:
        policy=json.loads(raw)
        if not isinstance(policy,dict):raise ValueError('policy must be an object')
        if 'capture_runtime' not in policy:return config,None
        override=policy['capture_runtime']
        if (not isinstance(override,dict) or set(override)!={'schema','raw_capture_sha256','pins'}
                or override['schema']!='ade-capture-runtime/1'):
            raise ValueError('invalid capture_runtime structure')
        cap=config.get('cairn_capture')
        if not isinstance(cap,dict) or cap.get('enabled') is not True or not isinstance(cap.get('pins'),dict):
            raise ValueError('enabled raw capture identity required')
        identity=json.dumps(cap,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
        expected=override['raw_capture_sha256'];pins=override['pins']
        if not isinstance(expected,str) or not re.fullmatch(r'[0-9a-f]{64}',expected) or digest(identity)!=expected:
            raise ValueError('raw capture identity differs from policy')
        if (not isinstance(pins,dict) or set(pins)!={'redact.py','vault.py'}
                or any(not isinstance(v,str) or not re.fullmatch(r'[0-9a-f]{64}',v) for v in pins.values())):
            raise ValueError('capture_runtime permits exactly two lowercase sha256 pins')
        effective=dict(config)
        effective['cairn_capture']={**cap,'pins':{**cap['pins'],**pins}}
        return effective,hashlib.sha256(raw).hexdigest()
    except (ValueError,TypeError,KeyError) as exc:
        raise ValueError('Invalid capture runtime policy: '+str(exc)) from exc

def transfer_policy(app):
    """Reviewed transfer-package pins. They live in seat-transfer-policy.json beside the
    config so a code install never rewrites messaging-config.json, whose revisions must
    stay a contiguous chain of committed seat transfers (recover/capture_rebind).
    The old config block is the fallback until that file exists."""
    path=Path(app.config_path).parent/'seat-transfer-policy.json'
    if path.exists():return json.loads(path.read_bytes())
    return app.config.get('seat_transfer',{})

def queue_executable(app, binding):
    """(path, sha256) for `codex queue`. A Codex app update moves codex.exe to a new
    bin folder; the binding pin can't change outside a seat transfer, so a reviewed
    'codex_executable' entry in seat-transfer-policy.json takes precedence."""
    if getattr(app,'everyday',None) is not None:
        return binding['executable'], binding['executable_sha256']
    policy = transfer_policy(app)
    if 'codex_executable' not in policy:
        return binding['executable'], binding['executable_sha256']
    pin = policy['codex_executable']
    # A present but malformed override never falls back to the old pin: fail closed.
    if (not isinstance(pin, dict) or set(pin) != {'path', 'sha256'} or not isinstance(pin['path'], str)
            or not Path(pin['path']).is_absolute() or not isinstance(pin['sha256'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', pin['sha256'])):
        raise ValueError('Invalid codex_executable pin in seat-transfer-policy.json.')
    return pin['path'], pin['sha256']

def file_digest(path):
    with open(path, 'rb') as f: return hashlib.file_digest(f, 'sha256').hexdigest()

class Refused(ValueError): pass

class NotSaved(Refused):
    """Issued only after a durable refusal tombstone commits under owner lock."""
    def __init__(self, mid, fingerprint, reason):
        super().__init__(reason)
        self.receipt = {'id':mid, 'save_state':'NOT_SAVED', 'no_save_guarantee':True,
                        'request_sha256':fingerprint}


def follower_gate(c, recipient, binding, policy_path=None, now=None, boot=None, failed=None):
    """Stage B D5 (HOLD2): None if this exact binding may be sent to now, else a reason.
    Engagement comes from the policy file: while an enabled policy names the seat, only a
    FRESH ELIGIBLE gate for this native id, bound to the current policy and roster bytes,
    sends. No policy file: manual routing only if the seat was never engaged or was
    explicitly disengaged. Called inside the DISPATCH_INTENT write transaction."""
    import time
    now = time.time() if now is None else now
    row = None
    journal = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='seat_follower_events'").fetchone())
    if journal:
        row = c.execute("SELECT state,body FROM seat_follower_events WHERE attempt=? ORDER BY seq DESC LIMIT 1", ('dispatch-hold:'+recipient,)).fetchone()
    try: body = json.loads(row[1]) if row else {}
    except (TypeError, ValueError): return 'Follower gate record is unreadable; held.'
    if not isinstance(body, dict): return 'Follower gate record is unreadable; held.'
    manual = row is None or row[0] == 'DISENGAGED'
    if failed: return 'Follower could not record a hold or engagement (' + str(failed) + '); held in this process.'
    raw = None
    if policy_path is not None:
        try: raw = Path(policy_path).read_bytes()
        except FileNotFoundError: raw = None
        except OSError: return 'Follower policy is unreadable; held.'
    if raw is None:
        # Codex78 R4 / Codex79 R5 P1: once the follower has run, rows alone cannot prove the
        # owner's mode (a re-enable whose first write failed looks like an old release).
        # Manual routing then needs a PRESENT enabled:false policy; a missing file holds.
        if journal: return 'Follower policy is missing; held until the owner restores it or saves it with enabled:false.'
        return None
    try: policy = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError): return 'Follower policy is unreadable; held.'
    if not isinstance(policy, dict): return 'Follower policy is unreadable; held.'
    seats = policy.get('seats')
    if policy.get('enabled') is False or (policy.get('enabled') is True and isinstance(seats, list) and recipient not in seats):
        return None if manual else 'Waiting for the follower to record the disable; held.'
    if policy.get('enabled') is not True or not isinstance(seats, list): return 'Follower policy is invalid; held.'
    if failed: return 'Follower could not record a hold (' + str(failed) + '); held in this process.'
    if row is None or row[0] != 'ELIGIBLE' or body.get('native_id') != binding.get('native_id'):
        return body.get('reason') or 'The follower has not confirmed this chat yet; held.'
    if type(body.get('expires_unix')) not in (int, float) or now >= body['expires_unix']:
        return 'Follower confirmation is stale; held until the follower confirms the chat again.'
    if body.get('boot') != boot: return 'Follower has not confirmed this chat since the server started; held.'
    if body.get('policy_sha256') != hashlib.sha256(raw).hexdigest(): return 'Follower policy changed since confirmation; held.'
    try: roster_raw = Path(policy.get('roster_path', '')).read_bytes() if policy.get('roster_path') else b''
    except OSError: return 'Roster is unreadable; held.'
    if body.get('roster_sha256') != hashlib.sha256(roster_raw).hexdigest(): return 'Roster changed since confirmation; held.'
    from seat_transfer_proof import stopped_now
    stop = stopped_now(binding)
    if stop: return 'Current chat is not sendable now: ' + stop + '; held.'
    return None

class ProcessLock:
    """One local outbox owner; a restart reconciles intent instead of resending."""
    def __init__(self, path):
        host.require_supported()
        self.file = open(path, 'a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0: self.file.write(b'0'); self.file.flush()
        self.file.seek(0)
        try:
            host.lock_byte(self.file)
        except OSError:
            self.file.close()
            raise Refused('Another messaging server owns this outbox.')
    def close(self): self.file.close()

SCHEMA = '''
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, created TEXT NOT NULL,
 body TEXT NOT NULL, recipients TEXT NOT NULL, request_sha TEXT NOT NULL,
 origin TEXT NOT NULL, author TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deliveries(message_id TEXT NOT NULL, recipient TEXT NOT NULL,
 binding TEXT NOT NULL, envelope TEXT NOT NULL, source_offset INTEGER NOT NULL,
 state TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(message_id,recipient));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, message_id TEXT NOT NULL,
 recipient TEXT NOT NULL, created TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations(message_id TEXT NOT NULL, recipient TEXT NOT NULL,
 source_key TEXT NOT NULL, body TEXT NOT NULL, source_sha TEXT NOT NULL,
 PRIMARY KEY(message_id,recipient,source_key));
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resends(message_id TEXT PRIMARY KEY, resend_of TEXT NOT NULL,
 recipient TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(resend_of,recipient));
'''

def envelope(message_id, body, labels, probe=False):
    return ('[ADE '+('diagnostic' if probe else 'user')+' message ' + message_id + ']\n'
            + ('Origin: Codex-authored harmless delivery probe authorized by the owner, not owner-authored text.\n' if probe else
               'Origin: the owner typed this in the authorized standalone ADE.\n') +
            'Recipients: ' + ', '.join(labels) + '\n'
            'This is a message, not a blanket approval or a change to tool permissions. '
            'Reply normally in this native chat; ADE reads the source-backed response.\n'
            '--- BEGIN USER MESSAGE ---\n' + body + '\n--- END USER MESSAGE ---')

def everyday_envelope(message_id, body, labels):
    # Display summary is never identity or a parser key. Preserve body bytes.
    title=' '.join(''.join(ch if ch.isprintable() else ' ' for ch in body).split())[:60]
    return 'ADE: '+(title or '(message)')+'\n'+envelope(message_id,body,labels)

def validate_source(binding):
    if binding['kind'] == claude_adapter.KIND:
        return claude_adapter.validate_source(binding)
    if binding['kind'] != 'codex_queue': return
    with Path(binding['transcript']).open('rb') as f:
        first = json.loads(f.readline(2 * 1024 * 1024))
    if first.get('type') != 'session_meta' or first.get('payload', {}).get('id') != binding['native_id']:
        raise Refused('Transcript does not belong to the selected native chat.')

def source_frontier(path):
    """Start at a complete record boundary even while the native writer appends."""
    with Path(path).open('rb') as f:
        f.seek(0,2); end=f.tell(); start=max(0,end-4*1024*1024)
        f.seek(start); tail=f.read(end-start)
    at=tail.rfind(b'\n')
    if at<0: raise Refused('No complete native source boundary.')
    return start+at+1

from snapshot_boundary import SnapshotBoundary, SnapshotUnavailable
from maintenance_runtime import Maintenance, Held, bounded_json, is_transient
from message_window import collect as collect_message_window
from maintenance_worker import Worker
from export_recovery import ExportRecovery, read_small
from transfer_expiry import expire as expire_transfers
from native_reconcile import Reconciler
from capture_maintenance import CaptureMaintenance
from reply_capture import ReplyCapture

class Messaging:
    def __init__(self, config_path, runner=None, admit=None, *, maintenance_admit=None, maintenance_guard=None, maintenance_boot=None, everyday=None):
        self.everyday=everyday
        if everyday is not None:
            from everyday_control import Lifecycle
            if type(everyday) is not Lifecycle or not re.fullmatch('[0-9a-f]{64}',getattr(everyday,'setup_sha256','')):
                raise Held('A verified everyday lifecycle is required.')
            if maintenance_boot != everyday.boot_id:
                raise Held('Everyday boot identity differs from maintenance.')
        self._adoption_raw = encoded(getattr(everyday,"store_adoption",None))
        self.lock=None
        self.capture=self.context_monitor=self.seat_follower=None
        self.maintenance=Maintenance(self.connection, maintenance_admit,guard=maintenance_guard,boot_id=maintenance_boot)
        self.maintenance.require('startup')
        if not callable(admit):raise Held('Explicit configuration admission is required.')
        self._snapshot_boundary=SnapshotBoundary()
        try:self._initialize(config_path,runner,admit)
        except BaseException:
            if self.lock is not None:self.lock.close()
            raise

    def _initialize(self, config_path, runner=None, admit=None):
        self.config_path = Path(config_path).resolve()
        # Hold the exclusive owner lock for this runtime; recovery is explicit.
        early_root=self.config_path.parent/'messaging-state'
        self.maintenance.require('startup')
        early_root.mkdir(exist_ok=True)
        self.lock = ProcessLock(early_root/'owner.lock')
        # Recovery is an explicit maintenance effect, never a constructor effect.
        config_raw=read_small(self.config_path)
        self.config = json.loads(config_raw.decode('utf-8-sig'))
        self.config_revision = hashlib.sha256(config_raw).hexdigest()
        # Admit the exact loaded config before outbox initialization. If explicit
        # recovery later changes it, stop and require a newly admitted runtime.
        admitted=admit(self.config)
        if not isinstance(admitted,dict):raise Held('Configuration admission did not return an effective configuration.')
        effective=admitted
        self.request_version=workspace_policy.version(effective)
        self.request_v2=self.request_version==2
        self.request_v3=self.request_version==3
        if self.request_version>=2 and (self.everyday is None or effective.get('workspace_features')!=self.config.get('workspace_features')
                or effective.get('schema')!=self.config.get('schema')):
            raise Held('M2B requires the exact admitted Everyday workspace policy.')
        self._admit=admit; self.restart_required=None
        self.effective_capture=effective.get('cairn_capture')
        self.dispatch_enabled=False
        self.capture_maintenance=None
        self.reply_capture=None
        if self.config.get('schema') != ('ade-local-messaging/2' if self.request_v3 else 'ade-local-messaging/1'):
            raise Refused('Invalid messaging configuration.')
        self.members = self.config['members']
        if self.everyday is not None:
            if (set(self.members)!={'codex','claude'} or self.members['claude'].get('kind')!=('claude_file_inbox' if self.request_version>=2 else 'unavailable')
                    or self.members['codex'].get('kind')!='codex_queue'
                    or self.members['codex'].get('native_id')!=EVERYDAY_RECIPIENT):
                raise Held('The fixed Everyday recipients differ from the admitted policy.')
        if not {'codex', 'claude'} <= set(self.members) <= {'codex', 'claude', 'specs'}: raise Refused('Expected the Codex and Claude seats, plus optional Specs.')
        for name, member in self.members.items():
            if member['kind'] not in ('codex_queue', 'unavailable', claude_adapter.KIND, SPECS_KIND): raise Refused('Unsupported delivery route.')
            if member['kind'] == claude_adapter.KIND:
                if name != 'claude': raise Refused('Invalid Claude binding.')
                if Path(member['inbox']).resolve() != self.config_path.parent / 'messaging-state' / 'claude-inbox':
                    raise Refused('Claude inbox must belong to this outbox.')
            if member['kind'] == 'codex_queue':
                if name != 'codex' or not UUID.fullmatch(member['native_id']): raise Refused('Invalid Codex binding.')
            if member['kind'] == SPECS_KIND and name != 'specs': raise Refused('Invalid Specs binding.')
        # A missing/archived native source or a changed queue executable makes
        # that seat unavailable; it never stops the ADE for the other seats.
        self.problems = {name: 'Native availability has not been audited.' for name in self.members}
        self.root = Path(self.config['store_directory']).resolve()
        # The store must be a dedicated sibling of this candidate, not a live vault.
        if self.root.parent != self.config_path.parent or self.root.name != 'messaging-state':
            raise Refused('Outbox must use the dedicated candidate messaging-state directory.')
        self.root.mkdir(exist_ok=True)
        self.db = self.root / 'messages.sqlite3'
        self.mutex = threading.RLock()
        self.dispatch_mutex = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.runner = runner or subprocess.run
        self.capture = None
        self.context_monitor = None
        self.seat_follower = None
        self.follower_snapshot_loader = FOLLOWER_SNAPSHOT_LOADER
        if self.everyday is not None and not self.db.exists() and (json.loads(self._adoption_raw) or {}).get('pins'):
            from store_adoption import AdoptionHeld
            raise AdoptionHeld('ADOPTION_INVALID')
        if self.request_version>=2:
            # Do not create or migrate a store in the constructor. The exact
            # additive schema must already pass the read-only pre-Start gate.
            from everyday_consistency import OUTBOX_SCHEMA_SHA256
            if not self.db.exists():raise Held('The reviewed request store must exist before Start.')
            with closing(sqlite3.connect(self.db.as_uri()+'?mode=ro',uri=True)) as c:
                c.execute('PRAGMA query_only=ON')
                import message_store_v3
                if message_store_v3.schema_version(c,OUTBOX_SCHEMA_SHA256)!=self.request_version:
                    raise Held('The reviewed additive request migration is required before Start.')
        if self.everyday is not None and self.db.exists():
            # Verify existing ownership/schema before any initialization DDL.
            from everyday_consistency import inspect_store
            inspected=inspect_store(self.config_path.parent,adoption=json.loads(self._adoption_raw))
            if inspected['state']!='INSPECTED':
                raise Held('Explicit recovery and a fresh Start preview are required.')
        with self.connection() as c:
            c.executescript(SCHEMA)
            c.execute("INSERT OR IGNORE INTO metadata VALUES('collaboration_id',?)",(str(uuid.uuid4()),))
            self.collaboration_id=c.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()[0]
            if self.everyday is not None:
                owner=encoded({'schema':'ade-everyday-store/1','config_sha256':self.config_revision,
                               'store_directory':str(self.root),'collaboration_id':self.collaboration_id})
                old=c.execute("SELECT value FROM metadata WHERE key='everyday_owner'").fetchone()
                if old:
                    from store_adoption import verify_owner
                    verify_owner(old[0],self.collaboration_id,self.config_path.parent,config_raw,
                                 json.loads(self._adoption_raw))
                c.execute("INSERT OR IGNORE INTO metadata VALUES('everyday_owner',?)",(owner,))
                for action in ('UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_everyday_owner_{action} BEFORE {action} ON metadata WHEN OLD.key IN ('everyday_owner','collaboration_id') BEGIN SELECT RAISE(ABORT,'immutable everyday owner'); END")
            for table in ('messages', 'events', 'observations'):
                for action in ('UPDATE', 'DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'append-only record'); END")
        if self.everyday is not None:
            with self.connection() as c:
                c.execute('CREATE TABLE IF NOT EXISTS everyday_refusals '
                          '(id TEXT PRIMARY KEY, request_sha TEXT NOT NULL, reason TEXT NOT NULL, created TEXT NOT NULL)')
                for action in ('UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_everyday_refusals_{action} BEFORE {action} ON everyday_refusals BEGIN SELECT RAISE(ABORT,'append-only refusal'); END")
        extras.initialize(self,now())
        self.transfer_export_pending=False
        self.transfers=seat_transfer.Transfers(self)
        # Stage B D5: gates confirmed by an earlier server process never count here;
        # a failed follower hold write stops followed seats in this process at once.
        self.gate_boot=secrets.token_hex(16);self.follower_gate_failed=None
        # No capture, context monitor, follower or dispatch starts implicitly.
        # Each still requires its own reviewed implementation and admission.
        self.maintenance.initialize()
        self.export_recovery=ExportRecovery(self)
        self.export_recovery.initialize()
        self.native_reader=Reconciler(self)
        self.native_reader.initialize()
        if self.everyday is not None:
            from everyday_runtime import Worker as EverydayWorker
            self.maintenance_worker=EverydayWorker(self)
        else:
            self.maintenance_worker=Worker(self)
        self.maintenance.require('startup')

    @contextmanager
    def read_connection(self):
        # GET readers must never create a store or alter its journal mode.
        with closing(sqlite3.connect(self.db.as_uri()+'?mode=ro',uri=True,timeout=.1)) as c:
            c.row_factory=sqlite3.Row
            c.execute('PRAGMA query_only=ON')
            with self.maintenance.bounded(c):
                c.execute('BEGIN')
                yield c

    @contextmanager
    def connection(self, after_commit=None, *, timeout=5):
        c = sqlite3.connect(self.db, timeout=timeout)
        c.row_factory = sqlite3.Row
        try:
            if getattr(self,'everyday',None) is not None:c.execute('PRAGMA journal_mode=PERSIST')
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('PRAGMA synchronous=FULL')
            yield c
            c.commit()
            if after_commit is not None:after_commit()
        except BaseException:
            c.rollback()
            raise
        finally: c.close()

    def source_problem(self, binding):
        """None when the seat can receive now; otherwise a plain reason. Read-only."""
        if binding['kind'] == 'unavailable': return binding.get('reason', 'Recipient unavailable.')
        if binding['kind'] == SPECS_KIND:
            capture = self.config.get('cairn_capture') or {}
            if capture.get('enabled') is not True or getattr(self, 'capture', None) is None:
                return 'Specs reads ADE messages through Cairn capture, which is not running in this ADE.'
            if not Path(capture.get('vault_path', '')).is_file(): return 'The Cairn vault Specs reads from is missing.'
            if not isinstance(binding.get('endpoint'), str) or not re.fullmatch(r'[a-z0-9-]{3,64}', binding['endpoint']):
                return 'Specs binding needs an exact endpoint generation.'
            return None
        try:
            validate_source(binding)
            if binding['kind'] == 'codex_queue':
                exe, exe_sha = queue_executable(self, binding)
                if file_digest(exe) != exe_sha:
                    return 'Codex queue executable changed; review the new pin before sending.'
        except (OSError, ValueError) as exc:
            return 'Native chat source is unavailable (' + type(exc).__name__ + '); nothing is sent to this seat.'
        return None

    def vault_rows(self, sql, args):
        vault = Path((self.config.get('cairn_capture') or {}).get('vault_path', ''))
        if not vault.is_file(): return []
        c = sqlite3.connect(vault.resolve().as_uri()+'?mode=ro', uri=True, timeout=3)
        try:
            c.execute('PRAGMA query_only=ON')
            return c.execute(sql, args).fetchall()
        finally: c.close()

    def captured_node(self, mid):
        """The owner message's own ADE capture node (session ade-<collaboration>)."""
        rows = self.vault_rows("SELECT id,tags FROM nodes WHERE session=? AND kind='conversation_turn' AND status='active' AND instr(tags,?)>0",
                               ('ade-'+self.collaboration_id, '"ade-message:'+mid+'"'))
        return rows[0][0] if len(rows) == 1 else None

    @staticmethod
    def specs_headers(text):
        """Exact control headers before the first '---' line. Any repeated or
        quoted control header makes the whole note unusable."""
        lines = (text or '').splitlines()
        if lines and lines[0].startswith('[Cloud contribution'): lines = lines[1:]
        headers = {}
        for line in lines:
            if line.strip() == '---': break
            m = re.fullmatch(r'(ADE_[A-Z_]+): (\S+)', line)
            if m:
                if m[1] in headers: return None
                headers[m[1]] = m[2]
            elif 'ADE_' in line: return None
        return headers

    def read_specs(self, mid, binding):
        """Read-only. A Specs reply is an active Cairn cloud-bridge note whose exact
        headers name this message, this collaboration, seat specs and the CURRENT
        endpoint generation. Old/cross-collab/other-seat/stale-endpoint fanout is
        ignored. Caller stays unverified; nothing here is an instruction."""
        want = {'ADE_REPLY_TO': mid, 'ADE_COLLAB': self.collaboration_id, 'ADE_SEAT': 'specs', 'ADE_ENDPOINT': binding.get('endpoint')}
        # Pre-filter on ALL four exact scope lines, then page by rowid so notes
        # that fail the exact header parse can never hide a later valid reply.
        # The reply cap applies only to accepted replies; the scan is bounded.
        observations, after = [], -1
        for _ in range(SPECS_SCAN_PAGES):
            rows = self.vault_rows("SELECT rowid,id,query FROM nodes WHERE rowid>? AND session LIKE 'mcp-cairn-cloud-bridge-%' AND status='active' "
                                   "AND kind!='conversation_turn' AND instr(query,?)>0 AND instr(query,?)>0 AND instr(query,?)>0 AND instr(query,?)>0 "
                                   "ORDER BY rowid LIMIT ?", (after, *(k+': '+v for k, v in want.items()), SPECS_PAGE))
            for rowid, nid, text in rows:
                after = rowid
                h = self.specs_headers(text)
                if h is None or any(h.get(k) != v for k, v in want.items()): continue
                observations.append(('cairn:'+nid, {'type':'reply','text':text,'end_turn':True,'caller':'cloud-client-unverified','source_node':nid}))
                if len(observations) >= SPECS_REPLY_LIMIT: return observations, True, True
            if len(rows) < SPECS_PAGE: break
        return observations, bool(observations), bool(observations)

    def refresh_problems(self):
        self.problems = {name: 'Native availability has not been audited.' for name in self.members}

    def transition(self, c, mid, recipient, state, evidence):
        evidence = encoded(evidence)
        c.execute('UPDATE deliveries SET state=?,evidence=? WHERE message_id=? AND recipient=?', (state,evidence,mid,recipient))
        c.execute('INSERT INTO events(message_id,recipient,created,state,evidence) VALUES(?,?,?,?,?)', (mid,recipient,now(),state,evidence))

    def submit(self, payload, *, probe=False, resend_of=None):
        if getattr(self,'request_v3',False):
            raise Refused('This workspace requires an explicit slot-addressed message.')
        lifecycle=getattr(self,'everyday',None)
        if lifecycle is None:return self._submit(payload,probe=probe,resend_of=resend_of)
        m2b=getattr(self,'request_v2',False)
        if (probe or resend_of is not None or not isinstance(payload,dict)
                or (not m2b and (set(payload)!={'id','text','recipients'} or payload.get('recipients')!=['codex']))
                or (m2b and (not {'id','text','recipients'}<=set(payload) or
                            set(payload)-{'id','text','recipients','conversation_id','attachments'}))):
            raise Refused('Everyday M1 permits text to the fixed Codex chat only.')
        try:
            lifecycle.preflight('save')
            with lifecycle.operation('save'), self.mutex:
                try:
                    return self._submit_v2(payload) if m2b else self._submit(payload)
                except NotSaved:
                    raise
                except Refused as exc:
                    # _submit has exited/rolled back its transaction. Serialize
                    # against every submit, and commit a terminal refusal before
                    # allowing the client to retire this particular request ID.
                    receipt=self._retire_unsaved(payload, str(exc))
                    if receipt is not None:
                        raise NotSaved(payload['id'], receipt, str(exc)) from exc
                    raise
        except (sqlite3.Error, OSError) as exc:
            # Preserve unknown save outcome and pending ID. Never issue a new save.
            if not is_transient(exc):self.maintenance_worker.fail(exc)
            raise

    def _retire_unsaved(self, payload, reason):
        if getattr(self,'request_v2',False):
            try:value=store_v2.owner(payload,extras.validate(payload,strict=True),self.collaboration_id)
            except (ValueError,KeyError,TypeError):return None
            mid=value['id'];fingerprint=digest(request_v2.encoded(value))
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if c.execute('SELECT 1 FROM messages WHERE id=?',(mid,)).fetchone():return None
                row=c.execute('SELECT request_sha FROM everyday_refusals WHERE id=?',(mid,)).fetchone()
                if row and row[0]!=fingerprint:return None
                if not row:c.execute('INSERT INTO everyday_refusals VALUES(?,?,?,?)',(mid,fingerprint,reason[:512],now()))
                self.maintenance.require('save_commit')
            return fingerprint
        mid,body=payload.get('id'),payload.get('text')
        if (not isinstance(mid,str) or not UUID.fullmatch(mid) or not isinstance(body,str)
                or len(body.encode('utf-8'))>MAX_BYTES or payload.get('recipients')!=['codex']):
            return None
        fingerprint=digest(encoded({'text':body,'recipients':['codex'],'probe':False}))
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM messages WHERE id=?',(mid,)).fetchone():return None
            row=c.execute('SELECT request_sha FROM everyday_refusals WHERE id=?',(mid,)).fetchone()
            if row and row[0]!=fingerprint:return None
            if not row:c.execute('INSERT INTO everyday_refusals VALUES(?,?,?,?)',
                                 (mid,fingerprint,reason[:512],now()))
            self.maintenance.require('save_commit')
        return fingerprint

    def saved_request(self,mid):
        if not isinstance(mid,str) or not UUID.fullmatch(mid):raise Refused('Invalid message ID.')
        with self.mutex,self.connection() as c:
            row=c.execute('SELECT request_sha FROM messages WHERE id=?',(mid,)).fetchone()
            if not row and getattr(self,'everyday',None) is not None:
                refused=c.execute('SELECT request_sha,reason FROM everyday_refusals WHERE id=?',(mid,)).fetchone()
                if refused:return {'id':mid,'save_state':'NOT_SAVED','no_save_guarantee':True,
                                   'request_sha256':refused[0],'error':refused[1]}
            return {'id':mid,'state':'SAVED' if row else 'UNCONFIRMED','request_sha256':row[0] if row else None}

    def _after_save(self, mid, control):
        if control is not None:
            control.saved(mid)
        if getattr(self, 'everyday', None) is not None:
            self.maintenance_worker.notify_saved()

    def _submit_v2(self, payload):
        """One atomic owner/context/envelope save; retries never select again."""
        try:
            try:images=extras.validate(payload,strict=True)
            except ValueError as exc:raise Refused(str(exc)) from exc
            value=store_v2.owner(payload,images,self.collaboration_id)
            mid=value['id'];owner_sha=digest(request_v2.encoded(value))
            with self.mutex,self.connection(after_commit=lambda:self._after_save(mid,None)) as c:
                c.execute('BEGIN IMMEDIATE')
                if self.transfer_export_pending:raise Refused('Transfer recovery is pending; your draft has not been sent.')
                old=c.execute('SELECT body,recipients,request_sha FROM messages WHERE id=?',(mid,)).fetchone()
                if old:
                    saved=request_v2.retry(c,value)
                    if saved is None:
                        # Exact retained M1 retry; never convert its fingerprint
                        # or create a v2 row. Room membership is still checked.
                        legacy=digest(encoded({'text':value['text'],'recipients':['codex'],'probe':False}))
                        room=c.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(mid,)).fetchone()
                        if (value['recipients']!=['codex'] or value['attachments'] or
                                tuple(old)!=(value['text'],'["codex"]',legacy) or
                                value['conversation_id']!=(room[0] if room else self.collaboration_id)):
                            raise Refused('Message ID already belongs to different content.')
                    else:
                        with self.maintenance.bounded(c):store_v2.verify(c,saved,self.members,extras.image_root(self))
                    return mid
                refused=c.execute('SELECT request_sha,reason FROM everyday_refusals WHERE id=?',(mid,)).fetchone()
                if refused:
                    if refused[0]!=owner_sha:raise Refused('Message ID already belongs to different content.')
                    raise NotSaved(mid,owner_sha,refused[1])
                cid=extras.conversation(c,self,payload)
                for recipient in value['recipients']:
                    problem=self.source_problem(self.members[recipient])
                    if problem:raise Refused(problem+' Your draft has not been sent.')
                    if self.transfers.active(c,recipient) is not None:raise Refused('A seat change is in progress; nothing was saved.')
                with self.maintenance.bounded(c):
                    saved,envelopes=store_v2.prepare(c,value,self.members,extras.image_root(self))
                fingerprint=digest(request_v2.encoded(saved))
                c.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?)',(mid,now(),value['text'],encoded(value['recipients']),
                    fingerprint,'local_same_origin_ade','Owner'))
                extras.persist(c,self,mid,cid,images)
                request_v2.save(c,saved)
                for recipient in value['recipients']:
                    binding=self.members[recipient];offset=source_frontier(binding['transcript'])
                    c.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',(mid,recipient,encoded(binding),
                        envelopes[recipient],offset,'SAVED','{}'))
                    self.transition(c,mid,recipient,'SAVED',{'origin':'local_same_origin_ade','request_sha256':fingerprint})
                self.maintenance.require('save_commit')
            return mid
        except request_v2.Refused as exc:
            raise Refused(str(exc)) from exc

    def _submit(self, payload, *, probe=False, resend_of=None):
        trial=getattr(self,'dispatch_after_position',None) is not None
        if trial:self.maintenance.preflight('dispatch')
        control=getattr(self,'trial_control',None)
        if control is not None and isinstance(payload,dict):control.validate(payload)
        if not isinstance(payload,dict) or not {'id','text','recipients'}<=set(payload) or set(payload)-{'id','text','recipients','attachments','conversation_id'}:raise Refused('Unexpected message fields.')
        images=extras.validate(payload)
        mid, body, recipients = payload['id'], payload['text'], payload['recipients']
        if not isinstance(mid,str) or not UUID.fullmatch(mid): raise Refused('Invalid message ID.')
        if not isinstance(body,str) or (not body.strip() and not images) or '\x00' in body: raise Refused('Write a message or attach a picture first.')
        if len(body.encode('utf-8')) > MAX_BYTES: raise Refused('Message exceeds the 24 KB native-route limit; nothing was sent.')
        if not isinstance(recipients,list) or not recipients or any(not isinstance(r,str) for r in recipients): raise Refused('Choose a recipient.')
        if len(set(recipients)) != len(recipients) or any(r not in self.members for r in recipients): raise Refused('Unknown or repeated recipient.')
        recipients = sorted(recipients)
        if trial and (recipients != ['codex'] or probe or resend_of is not None):
            raise Refused('This trial admits one owner message to the dedicated Codex TEST chat only.')
        request={'text':body,'recipients':recipients,'probe':probe}
        if images or 'conversation_id' in payload:request.update(attachments=[extras.public(i) for i in images],conversation_id=payload.get('conversation_id',self.collaboration_id))
        request_sha=digest(encoded(request))
        with self.mutex, self.connection(after_commit=lambda:self._after_save(mid, control)) as c:
            if control is not None:control.validate(payload)
            if self.transfer_export_pending:raise Refused('Transfer recovery is pending; your draft has not been sent.')
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT request_sha FROM messages WHERE id=?', (mid,)).fetchone()
            link = c.execute('SELECT resend_of,recipient FROM resends WHERE message_id=?', (mid,)).fetchone()
            if old:
                if old[0] != request_sha: raise Refused('Message ID already belongs to different content.')
                # Stage B R8: an existing ID is the same message only with the same resend linkage.
                if (tuple(link) if link else None) != (tuple(resend_of) if resend_of else None): raise Refused('Message ID already in use.')
                if control is not None:control.replay(mid,c)
                return mid
            if getattr(self,'everyday',None) is not None:
                refused=c.execute('SELECT request_sha,reason FROM everyday_refusals WHERE id=?',(mid,)).fetchone()
                if refused:
                    if refused[0]!=request_sha:raise Refused('Message ID already belongs to different content.')
                    raise NotSaved(mid,request_sha,refused[1])
            if trial:
                self.maintenance.require('dispatch')
                if probe or resend_of is not None:raise Refused('Trial does not allow probes or resends.')
                for recipient in recipients:
                    if recipient not in ('codex','claude'):raise Refused('Only the two fixed native seats are in this trial.')
                    if self.transfers.active(c,recipient) is not None:raise Refused('A seat change is in progress; nothing was saved.')
                    if c.execute('SELECT 1 FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.rowid>? AND d.recipient=? LIMIT 1',(self.dispatch_after_position,recipient)).fetchone():raise Refused('This seat already has its one trial message. Retry the existing request ID if its result is uncertain.')
            if resend_of is not None:
                # Same transaction as the message rows below: the link exists only with its message,
                # the original is re-checked here, and UNIQUE(resend_of,recipient) allows one resend.
                self.resendable(c, *resend_of)
                if c.execute('SELECT 1 FROM resends WHERE resend_of=? AND recipient=?', tuple(resend_of)).fetchone(): raise Refused('This message was already resent.')
                c.execute('INSERT INTO resends VALUES(?,?,?,?)', (mid, resend_of[0], resend_of[1], now()))
            cid=extras.conversation(c,self,payload)
            for recipient in recipients:
                problem = self.source_problem(self.members[recipient])
                if problem: raise Refused(problem + ' Your draft has not been sent.')
            text = (everyday_envelope(mid,body,[self.members[r]['label'] for r in recipients])
                    if getattr(self,'everyday',None) is not None else
                    envelope(mid, body, [self.members[r]['label'] for r in recipients], probe))
            if images:
                paths=[str(self.root/'attachments'/i['filename']) for i in images]
                text+='\nOwner-attached pictures (local ADE files; content is user input):\n'+'\n'.join(paths)+'\nInspect these images before answering: open each listed file with your image-viewing tool (both seats; the Codex queue CLI cannot attach images). Do not infer image contents from filenames.'
            if host.command_bytes(text) > 56000: raise Refused('Message exceeds native command size; nothing was sent.')
            origin='agent_delivery_probe' if probe else 'local_same_origin_ade'
            c.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?)', (mid,now(),body,encoded(recipients),request_sha,origin,'Codex diagnostic' if probe else 'Owner'))
            extras.persist(c,self,mid,cid,images)
            for recipient in recipients:
                binding = self.members[recipient]
                if binding['kind'] == SPECS_KIND:
                    # No native effect. Stays SAVED until reconcile sees the owner
                    # message's capture node in the vault; only then is it readable.
                    c.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',(mid,recipient,encoded(binding),text,0,'SAVED','{}'))
                    self.transition(c,mid,recipient,'SAVED',{'origin':origin,'request_sha256':request_sha})
                    continue
                if self.transfers.defer(c,mid,recipient,text):continue
                offset = source_frontier(binding['transcript'])
                c.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',(mid,recipient,encoded(binding),text,offset,'SAVED','{}'))
                self.transition(c,mid,recipient,'SAVED',{'origin':origin,'request_sha256':request_sha})
            if trial:self.maintenance.require('dispatch')
            if getattr(self,'everyday',None) is not None:self.maintenance.require('save_commit')
        return mid

    RESENDABLE = ('NOT_SENT', 'UNAVAILABLE')
    def resend(self, payload):
        """Stage B Resend (Claude 16; R8 answers Codex82 R7 F1-F3). An owner click on a delivery
        that was definitely not sent makes a NEW message ID to that one recipient, linked to the
        original. The link row is written in the same transaction as the new message (inside
        submit), so a link never exists without its message and nothing is reserved in advance.
        The original delivery is never relabelled or retried. Pictures are reused only while the
        stored file still matches its hash; otherwise the owner re-attaches. DELIVERY_UNKNOWN and
        every other state are refused. One original/recipient pair is resent at most once
        (UNIQUE in that transaction); a retry of a committed resend with the same new ID returns
        it without re-reading pictures. Nothing here runs automatically."""
        if getattr(self,'everyday',None) is not None:raise Refused('Resend is not enabled in Everyday M1.')
        if not isinstance(payload,dict) or set(payload)!={'id','resend_of','recipient'}:raise Refused('Resend needs a new ID, the original message ID and one recipient.')
        mid,old,recipient=payload['id'],payload['resend_of'],payload['recipient']
        if not all(isinstance(v,str) for v in (mid,old,recipient)) or not UUID.fullmatch(mid) or not UUID.fullmatch(old) or mid==old:raise Refused('Invalid resend IDs.')
        with self.connection() as c:
            link=c.execute('SELECT resend_of,recipient FROM resends WHERE message_id=?',(mid,)).fetchone()
            if link:
                if (link['resend_of'],link['recipient'])==(old,recipient):return mid  # committed retry (F2)
                raise Refused('Message ID already in use.')
            if c.execute('SELECT 1 FROM messages WHERE id=?',(mid,)).fetchone():raise Refused('Message ID already in use.')
            done=c.execute('SELECT message_id FROM resends WHERE resend_of=? AND recipient=?',(old,recipient)).fetchone()
            if done:raise Refused('This message was already resent as '+done[0]+'.')
            source=c.execute('SELECT * FROM messages WHERE id=?',(old,)).fetchone()
            if source is None:raise Refused('Unknown original message.')
            if source['origin']!='local_same_origin_ade':raise Refused('Only your own messages can be resent.')
            self.resendable(c,old,recipient)
            pictures=[dict(r) for r in c.execute('SELECT name,mime,sha256,filename FROM attachments WHERE message_id=? ORDER BY position',(old,))]
            conv=c.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(old,)).fetchone()
            body=source['body']
        attachments=[]
        for r in pictures:
            try:raw=(self.root/'attachments'/r['filename']).read_bytes()
            except OSError:raise Refused('A picture from the original message is missing; re-attach it in a new message.')
            if hashlib.sha256(raw).hexdigest()!=r['sha256']:raise Refused('A picture from the original message changed; re-attach it in a new message.')
            attachments.append({'name':r['name'],'mime':r['mime'],'data':base64.b64encode(raw).decode('ascii')})
        request={'id':mid,'text':body,'recipients':[recipient]}
        if attachments:request['attachments']=attachments
        if conv:request['conversation_id']=conv[0]
        return self.submit(request,resend_of=(old,recipient))
    def resendable(self,c,old,recipient):
        d=c.execute('SELECT state FROM deliveries WHERE message_id=? AND recipient=?',(old,recipient)).fetchone()
        if d is None or d['state'] not in self.RESENDABLE:
            raise Refused('Resend is only for a message that was definitely not sent; this delivery is '+(d['state'] if d else 'missing')+'.')

    def configure_effects(self, *, capture=False, dispatch=False):
        """Explicit owning integration only; config enablement alone grants nothing."""
        if type(capture) is not bool or type(dispatch) is not bool:raise Held('Invalid effect admission.')
        if capture:
            self.maintenance.preflight('enable_capture')
            if not self.effective_capture or self.effective_capture.get('enabled') is not True:raise Held('Capture configuration is not enabled.')
            if self.capture is None:
                self.capture=ADECapture(self.effective_capture,self.collaboration_id,admit=self.maintenance.require,before_effect=self.maintenance.preflight)
                self.capture_maintenance=CaptureMaintenance(self,self.capture)
                self.capture_maintenance.initialize()
                self.reply_capture=ReplyCapture(self,self.effective_capture['vault_path'],
                    redacted_reader=getattr(self,'everyday',None) is not None,
                    claude_reader=getattr(self,'claude_capture_reader',None))
                self.reply_capture.initialize()
        if dispatch:
            self.maintenance.preflight('enable_dispatch')
            self.dispatch_enabled=True

    def dispatch_pending(self):
        lifecycle=getattr(self,'everyday',None)
        if lifecycle is None:return self._dispatch_pending()
        lifecycle.preflight('dispatch')
        with lifecycle.operation('native'):
            return self._dispatch_pending()

    def _dispatch_pending(self):
        # Config/2 retains the old fixed bindings for history only. Even a
        # stale caller cannot reactivate that delivery lane after adoption.
        if getattr(self,'request_v3',False):return
        self.maintenance.require('dispatch')
        if not self.maintenance.recovery_complete():raise Held('Startup recovery must finish before dispatch.')
        if self.transfer_export_pending:return
        if not self.dispatch_mutex.acquire(blocking=False): return
        try:
            with self.connection() as c:
                # One oldest saved row per native seat; busy Claude cannot starve Codex.
                pending=[]
                for seat in ('codex','claude'):
                    if getattr(self,'everyday',None) is not None:
                        m2b=getattr(self,'request_v2',False)
                        if seat!='codex' and not m2b:continue
                        if seat=='claude' and not callable(getattr(self,'claude_delivery',None)):continue
                        if c.execute("SELECT 1 FROM deliveries WHERE recipient=? AND state NOT IN ('SAVED','REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') LIMIT 1",(seat,)).fetchone():continue
                    frontier=getattr(self,'dispatch_after_position',None)
                    if frontier is not None:
                        if c.execute('SELECT 1 FROM maintenance_trial_dispatch WHERE boot=? AND recipient=?',(self.maintenance.boot_id,seat)).fetchone():continue
                        row=c.execute("SELECT d.* FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE d.recipient=? AND d.state='SAVED' AND m.rowid>? AND m.author='Owner' AND m.origin='local_same_origin_ade' ORDER BY d.rowid LIMIT 1",(seat,frontier)).fetchone()
                    else:row=c.execute("SELECT * FROM deliveries WHERE recipient=? AND state='SAVED' ORDER BY rowid LIMIT 1",(seat,)).fetchone()
                    if row is not None:
                        if getattr(self,'everyday',None) is not None:
                            from capture_maintenance import dispatch_ready
                            if not dispatch_ready(c,row['message_id'],self.collaboration_id,self.maintenance.boot_id):continue
                        pending.append(row)
            for row in pending:
                worker=getattr(self,'maintenance_worker',None)
                if worker is not None and worker.stop_event.is_set():return
                if self.transfer_export_pending:return
                mid, recipient = row['message_id'], row['recipient']
                binding = json.loads(row['binding'])
                if binding['kind'] == SPECS_KIND: continue  # no native effect; reconcile owns it
                if binding['kind'] == claude_adapter.KIND:
                    with self.connection() as c:
                        busy=c.execute("SELECT 1 FROM deliveries WHERE recipient='claude' AND state IN ('DISPATCH_INTENT','QUEUED','CONSUMED','DELIVERY_UNKNOWN') LIMIT 1").fetchone()
                    if busy: continue
                if binding != self.members.get(recipient):
                    with self.connection() as c: self.transition(c,mid,recipient,'UNAVAILABLE',{'reason':'Binding changed; not sent.'})
                    continue
                try:
                    image_paths=extras.image_paths(self,mid)
                    validate_source(binding)
                    if binding['kind']=='codex_queue':
                        exe,exe_sha=queue_executable(self,binding)
                        if file_digest(exe) != exe_sha: raise Refused('Queue executable changed.')
                except (OSError,ValueError) as exc:
                    with self.connection() as c: self.transition(c,mid,recipient,'UNAVAILABLE',{'reason':str(exc)})
                    continue
                # Expensive live proof precedes intent. A DEFER leaves the row SAVED.
                self.maintenance.preflight('native_dispatch')
                if binding['kind']==claude_adapter.KIND:
                    self._dispatch_claude(row)
                    continue
                # Commit intention BEFORE crossing the native side-effect boundary.
                with self.mutex, self.connection() as c:
                    if self.transfer_export_pending:continue
                    c.execute('BEGIN IMMEDIATE')
                    if binding != self.members.get(recipient):continue
                    # Stage B locking (Codex68 #2): re-check the DURABLE transfer record in
                    # this same write transaction. A prepare that landed after the SAVED
                    # snapshot holds the row as SAVED: no intent, no native effect.
                    if self.transfers.active(c,recipient) is not None:continue
                    if follower_gate(c,recipient,binding,self.config_path.parent/'seat-follower-policy.json',boot=getattr(self,'gate_boot',None),failed=getattr(self,'follower_gate_failed',None)) is not None:continue  # D5: durable hold, stays SAVED
                    current = c.execute('SELECT state,binding,envelope,source_offset FROM deliveries WHERE message_id=? AND recipient=?',(mid,recipient)).fetchone()
                    if current is None or current[0] != 'SAVED': continue
                    if tuple(current[1:])!=(row['binding'],row['envelope'],row['source_offset']):
                        raise Held('The selected delivery changed before dispatch intent.')
                    if getattr(self,'everyday',None) is not None:
                        from capture_maintenance import dispatch_ready
                        if not dispatch_ready(c,mid,self.collaboration_id,self.maintenance.boot_id):continue
                        if c.execute("SELECT 1 FROM deliveries WHERE recipient=? AND message_id!=? AND state NOT IN ('SAVED','REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') LIMIT 1",(recipient,mid)).fetchone():continue
                        if getattr(self,'request_v2',False):
                            saved=store_v2.load(c,mid)
                            if saved is not None:
                                with self.maintenance.bounded(c):store_v2.verify(c,saved,self.members,extras.image_root(self))
                    self.maintenance.require('dispatch_intent')
                    if getattr(self,'dispatch_after_position',None) is not None:
                        if c.execute('SELECT 1 FROM maintenance_trial_dispatch WHERE boot=? AND recipient=?',(self.maintenance.boot_id,recipient)).fetchone():continue
                        c.execute('INSERT INTO maintenance_trial_dispatch VALUES(?,?,?)',(self.maintenance.boot_id,recipient,mid))
                    self.transition(c,mid,recipient,'DISPATCH_INTENT',{'native_id':binding['native_id']})
                    self.maintenance.require('dispatch_intent')
                env = host.child_environment(os.environ)
                try:
                    self.maintenance.preflight('native_dispatch')
                except Exception as exc:
                    # The native boundary has not been crossed. Keep the durable
                    # trial attempt consumed, but report certain non-delivery.
                    with self.connection() as c:
                        self.transition(c,mid,recipient,'NOT_SENT',{'reason':'Delivery check refused before native delivery; nothing was sent.','check':type(exc).__name__})
                    continue
                try:
                    if recipient != 'codex' and not (getattr(self,'request_v2',False) and recipient=='claude'):
                        raise Refused('Only the admitted fixed native recipients may receive messages.')
                    # `codex queue` rejects --image ("does not support image attachments",
                    # though --help lists it); the envelope names each validated file instead.
                    result = host.run_hidden(self.runner,[exe,'queue','--thread',binding['native_id'],'--message',row['envelope']],
                        cwd=str(self.config_path.parent),env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',
                        timeout=30,check=False)
                    match = re.fullmatch(r'Queued message ([0-9a-f-]{36}) for thread '+re.escape(binding['native_id'])+r'\.\s*',result.stdout.strip())
                    ok = result.returncode == 0 and match and UUID.fullmatch(match[1])
                    evidence = {'exit_code':result.returncode,'stdout_sha256':digest(result.stdout),'stderr_sha256':digest(result.stderr),
                                'queue_id':match[1] if ok else None}
                    state = 'QUEUED' if ok else 'DELIVERY_UNKNOWN'
                except LiveSourceDefer:
                    state,evidence='NOT_SENT',{'reason':'Delivery check refused before native delivery; nothing was sent.'}
                except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
                    state,evidence='DELIVERY_UNKNOWN',{'reason':type(exc).__name__+'; native acceptance unknown; no retry.'}
                with self.connection() as c:
                    if getattr(self,'everyday',None) is not None:self.maintenance.require('dispatch_receipt')
                    self.transition(c,mid,recipient,state,evidence)
        finally: self.dispatch_mutex.release()

    def _dispatch_claude(self,row):
        """One serialized handoff; no callback/transaction can expose live intent.

        Lock order: dispatch_mutex -> app mutex -> transport effect gate ->
        short SQLite transaction. Maintenance admission re-enters the SAME gate,
        then lifecycle condition. No guard/sleep or app mutex acquisition while
        holding the gate; no SQLite transaction crosses immutable inbox I/O.
        """
        mid,recipient=row['message_id'],row['recipient']
        binding=json.loads(row['binding'])
        if recipient!='claude' or not getattr(self,'request_v2',False) or getattr(self,'everyday',None) is None:
            raise Refused('Only admitted M2B Claude handoffs are supported.')
        with self.mutex:
            try:
                handoff=getattr(self,'claude_handoff',None)
                if not callable(handoff):
                    raise Refused('The admitted Claude handoff is unavailable.')
                # Trusted runtime supplies Transport.handoff, never an HTTP callback.
                with handoff(binding,mid,row['envelope']) as publish:
                    with self.connection(timeout=.05) as c,self.maintenance.bounded(c):
                        c.execute('BEGIN IMMEDIATE')
                        if self.transfer_export_pending or binding!=self.members.get(recipient):return
                        if self.transfers.active(c,recipient) is not None:return
                        if follower_gate(c,recipient,binding,self.config_path.parent/'seat-follower-policy.json',
                                boot=getattr(self,'gate_boot',None),failed=getattr(self,'follower_gate_failed',None)) is not None:return
                        current=c.execute('SELECT state,binding,envelope,source_offset FROM deliveries '
                            'WHERE message_id=? AND recipient=?',(mid,recipient)).fetchone()
                        if current is None or current[0]!='SAVED':return
                        if tuple(current[1:])!=(row['binding'],row['envelope'],row['source_offset']):
                            raise Held('The selected delivery changed before dispatch intent.')
                        from capture_maintenance import dispatch_ready
                        if not dispatch_ready(c,mid,self.collaboration_id,self.maintenance.boot_id):return
                        if c.execute("SELECT 1 FROM deliveries WHERE recipient=? AND message_id!=? "
                            "AND state NOT IN ('SAVED','REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') LIMIT 1",
                            (recipient,mid)).fetchone():return
                        saved=store_v2.load(c,mid)
                        if saved is not None:store_v2.verify(c,saved,self.members,extras.image_root(self))
                        self.maintenance.require('dispatch_intent')
                        if getattr(self,'dispatch_after_position',None) is not None:
                            if c.execute('SELECT 1 FROM maintenance_trial_dispatch WHERE boot=? AND recipient=?',
                                    (self.maintenance.boot_id,recipient)).fetchone():return
                            c.execute('INSERT INTO maintenance_trial_dispatch VALUES(?,?,?)',
                                (self.maintenance.boot_id,recipient,mid))
                        self.transition(c,mid,recipient,'DISPATCH_INTENT',{'native_id':binding['native_id']})
                        self.maintenance.require('dispatch_intent')
                    # Durable intent is committed and its connection CLOSED here.
                    state,evidence=publish()
                    if state!='QUEUED' or not isinstance(evidence,dict) or len(encoded(evidence).encode())>8192:
                        raise Refused('The Claude handoff returned no bounded queue receipt.')
                    # PERSIST readers may block commit; 1s is bounded, not the
                    # pre-intent 50ms. Helper acquisition has a separate busy bound.
                    with self.connection(timeout=1.0) as c:
                        self.maintenance.require('dispatch_receipt')
                        self.transition(c,mid,recipient,state,evidence)
            except Exception as exc:
                # Inspect durable state, not a Python flag: commit outcomes can
                # be uncertain. Never downgrade a completed receipt or replay.
                with self.connection(timeout=1.0) as c:
                    current=c.execute('SELECT state,binding,envelope,source_offset FROM deliveries '
                        'WHERE message_id=? AND recipient=?',(mid,recipient)).fetchone()
                    if current is None or tuple(current[1:])!=(row['binding'],row['envelope'],row['source_offset']):
                        raise Held('The refused delivery changed; review required.') from None
                    if current[0]=='SAVED':
                        if isinstance(exc,LiveSourceDefer):raise
                        self.transition(c,mid,recipient,'NOT_SENT',
                            {'reason':'Claude admission refused before intent; nothing was sent.','check':type(exc).__name__})
                    elif current[0]=='DISPATCH_INTENT':
                        self.transition(c,mid,recipient,'DELIVERY_UNKNOWN',
                            {'reason':'Claude handoff incomplete; no automatic retry.','check':type(exc).__name__})
                    else:raise
                # Errors after durable intent are deliberately not retryable.

    def reconcile(self):
        return self.native_reader.step()

    def check_config_identity(self):
        if self.restart_required: raise Held(self.restart_required)
        try:
            raw=read_small(self.config_path)
            if hashlib.sha256(raw).hexdigest()!=self.config_revision:
                raise ValueError('Changed config')
            effective=self._admit(self.config)
            if effective.get('cairn_capture')!=self.effective_capture:
                raise ValueError('Changed capture identity')
        except LiveSourceDefer:
            raise
        except Exception as exc:
            self.restart_required='Configuration changed or admission failed; restart ADE after review.'
            self.dispatch_enabled=False
            raise Held(self.restart_required) from exc

    def outbox_history(self, query):
        """Read-only bounded keyset pages. No vault, native reads or maintenance.

        Reply observations are read one at a time (under the existing 1MB SQL
        length bound) and displayed in 8192-character chunks. Cursors are not
        authority: every query rechecks the fixed delivery and outbox identity.
        """
        if getattr(self,'everyday',None) is None:raise Refused('Everyday history only.')
        if getattr(self,'request_v2',False) or getattr(self,'request_v3',False):return extras.history(self,query)
        def number(value, minimum=0):
            if not isinstance(value,str) or not re.fullmatch(r'0|[1-9][0-9]{0,18}',value):
                raise Refused('Invalid history position.')
            n=int(value)
            if not minimum<=n<9223372036854775807:raise Refused('Invalid history position.')
            return n
        if type(query) is not dict or any(len(v)!=1 for v in query.values()):raise Refused('Invalid history query.')
        q={k:v[0] for k,v in query.items()}
        if set(q) not in (set(),{'before'},{'after'},{'message','position','offset'}):
            raise Refused('Invalid history query.')
        result={'schema':'ade-outbox-history/1','recipient':EVERYDAY_RECIPIENT,
                'scope':self.everyday.setup_sha256+':'+self.collaboration_id+':'+EVERYDAY_RECIPIENT}
        # mode=ro does not create a missing database or change its journal mode.
        with closing(sqlite3.connect(self.db.as_uri()+'?mode=ro',uri=True,timeout=.1)) as c,self.maintenance.bounded(c):
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            owner=c.execute("SELECT value FROM metadata WHERE key='everyday_owner'").fetchone()
            expected=encoded({'schema':'ade-everyday-store/1','config_sha256':self.config_revision,
                              'store_directory':str(self.root),'collaboration_id':self.collaboration_id})
            if not owner:raise Refused('The message store identity changed.')
            from store_adoption import verify_owner
            raw=read_small(self.config_path)
            if hashlib.sha256(raw).hexdigest()!=self.config_revision:raise Refused('The message configuration changed.')
            verify_owner(owner[0],self.collaboration_id,self.config_path.parent,raw,json.loads(self._adoption_raw))
            fixed="d.recipient='codex' AND json_extract(d.binding,'$.native_id')=? AND m.recipients='[\"codex\"]'"
            if 'message' in q:
                mid=q['message'];position=number(q['position']);offset=number(q['offset'])
                if not UUID.fullmatch(mid) or offset>1048576:raise Refused('Invalid reply selection.')
                match=c.execute('SELECT 1 FROM messages m JOIN deliveries d ON d.message_id=m.id WHERE m.id=? AND '+fixed,
                                (mid,EVERYDAY_RECIPIENT)).fetchone()
                if not match:raise Refused('Message is outside this workspace.')
                row=c.execute("SELECT rowid,body FROM observations WHERE message_id=? AND recipient='codex' AND rowid>=? ORDER BY rowid LIMIT 1",
                              (mid,position)).fetchone()
                result.update(kind='reply',message=mid,observation=None,next=None)
                if row:
                    pos,raw=row
                    if pos!=position and offset:raise Refused('Reply cursor changed.')
                    value=json.loads(raw);payload=value.get('payload',{});text='';phase=None
                    if value.get('type')=='reply':text=value.get('text') or '';phase='final_answer' if value.get('end_turn') else 'commentary'
                    elif value.get('type')=='response_item' and payload.get('type')=='message' and payload.get('role')=='assistant':
                        text='\n'.join(x.get('text','') for x in payload.get('content',[]) if x.get('type')=='output_text');phase=payload.get('phase')
                    if type(text) is not str or offset>len(text):raise Refused('Invalid reply text or cursor.')
                    end=min(len(text),offset+8192)
                    result['observation']={'position':pos,'offset':offset,'text':text[offset:end],
                        'phase':phase,'event':str(value.get('type','observation'))[:80],
                        'continued':end<len(text),'capture':{'state':'NOT_VERIFIED','detail':'Retained outbox observation; capture not re-audited by this read.'}}
                    if end<len(text):result['next']={'position':pos,'offset':end}
                    elif c.execute("SELECT 1 FROM observations WHERE message_id=? AND recipient='codex' AND rowid>? LIMIT 1",(mid,pos)).fetchone():
                        result['next']={'position':pos+1,'offset':0}
                return result
            direction='after' if 'after' in q else 'before'
            cursor=number(q[direction],1) if direction in q else 9223372036854775807
            op='>' if direction=='after' else '<';order='ASC' if direction=='after' else 'DESC'
            rows=c.execute('SELECT m.rowid,m.id,m.created,m.body,d.state FROM messages m JOIN deliveries d ON d.message_id=m.id WHERE '+fixed+
                ' AND m.rowid'+op+'? ORDER BY m.rowid '+order+' LIMIT 8',(EVERYDAY_RECIPIENT,cursor)).fetchall()
            result.update(kind='messages',messages=[],older=None,newer=None)
            for pos,mid,created,body,state in sorted(rows):
                if len(body.encode('utf-8'))>MAX_BYTES:raise Refused('Saved message exceeds the approved text limit.')
                result['messages'].append({'position':pos,'id':mid,'created':created,'body':body,'recipients':['codex'],
                    'capture':{'detail':'Retained message; capture not re-audited by this read.'},
                    'deliveries':[{'recipient':'codex','native_id':EVERYDAY_RECIPIENT,'state':state,'replies':[]}]})
            if rows:
                low=min(r[0] for r in rows);high=max(r[0] for r in rows)
                for key,op,pos in (('older','<',low),('newer','>',high)):
                    if c.execute('SELECT 1 FROM messages m JOIN deliveries d ON d.message_id=m.id WHERE '+fixed+' AND m.rowid'+op+'? LIMIT 1',
                                 (EVERYDAY_RECIPIENT,pos)).fetchone():result[key]=pos
            return result

    def snapshot(self):
        value=self._snapshot_boundary.read()
        value['restart_required']=self.restart_required
        worker=getattr(self,'maintenance_worker',None)
        if worker is not None:value['maintenance_worker']=worker.snapshot()
        if hasattr(self,'transfer_export_pending'):value['transfer_export_pending']=self.transfer_export_pending
        return value

    def maintain_snapshot(self, *, admit):
        self.maintenance.require('publication')
        return self._snapshot_boundary.refresh(self._maintenance_snapshot, admit=admit, retain_on=is_transient)

    def expire_transfers(self):
        if getattr(self,'everyday',None) is not None:return {'state':'DISABLED'}
        return expire_transfers(self)

    def maintenance_step(self):
        return self.maintenance.recover_intents(self.transition)

    def _maintenance_snapshot(self):
        result=collect_message_window(self)
        if getattr(self,'request_v3',False):
            from workspace_policy import HYBRID_POLICY
            from image_storage import Store
            result['everyday']={'schema':'ade-everyday-ui/3','setup_sha256':self.everyday.setup_sha256,
                'phase':self.everyday.phase,'text_only':False,'request_schema':'ade-message-request/3',
                'draft_scope':self.everyday.setup_sha256+':'+self.collaboration_id,
                'default_room':self.collaboration_id,'garden_origin':self.garden_origin,
                'policy':json.loads(encoded(HYBRID_POLICY))}
            result['attachment_usage']=Store(extras.image_root(self)).usage()
            # Retained fixed seats are history only. Slot readiness is obtained
            # from the hybrid service; never report an old native seat ready.
            for member in result['members']:
                member.update(available=False,reason='Select an admitted room slot.')
            result['dispatch_by_recipient']={}
            return result
        if getattr(self,'everyday',None) is not None:
            m2b=getattr(self,'request_v2',False)
            seats=('claude','codex') if m2b else ('codex',)
            result['members']=[m for m in result['members'] if m['id'] in seats]
            result['everyday']={'schema':'ade-everyday-ui/1','setup_sha256':self.everyday.setup_sha256,
                'phase':self.everyday.phase,'recipient':EVERYDAY_RECIPIENT,'text_only':True,
                'draft_scope':self.everyday.setup_sha256+':'+self.collaboration_id+':'+EVERYDAY_RECIPIENT}
            if m2b:
                from workspace_policy import POLICY
                from image_storage import Store
                result['attachment_usage']=Store(extras.image_root(self)).usage()
                result['everyday']={'schema':'ade-everyday-ui/2','setup_sha256':self.everyday.setup_sha256,
                    'phase':self.everyday.phase,'recipients':{s:self.members[s]['native_id'] for s in seats},
                    'text_only':False,'request_schema':'ade-message-request/2',
                    'draft_scope':self.everyday.setup_sha256+':'+self.collaboration_id,
                    'default_room':self.collaboration_id,'policy':json.loads(encoded(POLICY))}
                result['dispatch_by_recipient']={}
            with self.connection() as c,self.maintenance.bounded(c):
                c.execute('PRAGMA query_only=ON')
                c.execute('BEGIN')
                for seat in seats:
                    held=c.execute("SELECT message_id,state FROM deliveries WHERE recipient=? AND state NOT IN ('SAVED','REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') ORDER BY rowid LIMIT 1",(seat,)).fetchone()
                    if held:
                        label='Claude' if seat=='claude' else 'Codex'
                        uncertain=held[1] in ('DISPATCH_INTENT','DELIVERY_UNKNOWN','SOURCE_CONFLICT')
                        detail=('Paused: waiting to confirm whether message '+held[0]+' reached '+label
                                if uncertain else 'Waiting for message '+held[0]+' to finish in '+label)
                        held_value={'state':'PAUSED','message_id':held[0],'detail':detail}
                        if m2b:held_value.update(recipient=seat,delivery_state=held[1],
                            activity='UNCERTAIN' if uncertain else 'AWAITING_REPLY')
                        if m2b:result['dispatch_by_recipient'][seat]=held_value
                        else:result['dispatch_held']=held_value
                    elif m2b:
                        result['dispatch_by_recipient'][seat]={'state':'CLEAR','recipient':seat,'activity':'IDLE'}
                from everyday_timing import delivery_timing
                for message in result['messages']:
                    if not m2b:message['timing'] = delivery_timing(c, message['id'])
                    for delivery in message['deliveries']:
                        seat=delivery['recipient']
                        if seat not in seats:raise Refused('Unexpected snapshot recipient.')
                        if m2b:delivery['timing']=delivery_timing(c,message['id'],recipient=seat)
                        if delivery['state']=='SAVED':
                            delivery['queue_position']=c.execute("SELECT count(*) FROM deliveries WHERE recipient=? AND state='SAVED' AND rowid<=(SELECT rowid FROM deliveries WHERE message_id=? AND recipient=?)",(seat,message['id'],seat)).fetchone()[0]
        if 'everyday' in result:
            result['everyday']['garden_origin']=getattr(self,'garden_origin',None)
        return result

    def close(self):
        if getattr(self,'everyday',None) is not None:
            # Never release exclusive ownership while an admitted save/native
            # call can still be completing. Parent containment handles a hang.
            self.everyday.stop()
            if getattr(self,'maintenance_worker',None) is not None:self.maintenance_worker.close()
            if not self.everyday.wait_for_operations():raise Held('Operations did not drain.')
        elif getattr(self,'maintenance_worker',None) is not None:self.maintenance_worker.close()
        if self.seat_follower is not None: self.seat_follower.close()
        if self.context_monitor is not None: self.context_monitor.close()
        if self.capture is not None: self.capture.close()
        self.lock.close()

def read_codex(binding, offset, expected):
    from codex_frontier import inspect,resolve_source
    # Existing pinned records remain unchanged if an owner archives the source.
    if not Path(binding['transcript']).exists():
        resolved,_=resolve_source(binding['transcript'],binding['native_id'])
        binding={**binding,'transcript':str(resolved)}
    validate_source(binding)
    path=Path(binding['transcript'])
    before=path.stat()
    if path.stat().st_size<offset: raise Refused('Native source shrank.')
    observations=[]; consumed=False; final=False; current=None; consumed_turn=None; superseded=False; aborted=None
    with path.open('rb') as f:
        # Recover only turn identity before the dispatch offset; emit no history.
        while f.tell()<offset:
            raw=f.readline(4*1024*1024)
            if not raw or not raw.endswith(b'\n') or f.tell()>offset:raise Refused('Invalid source offset.')
            obj=json.loads(raw);p=obj.get('payload',{})
            if obj.get('type')=='turn_context' or (obj.get('type')=='event_msg' and p.get('type')=='task_started'):
                current=p.get('turn_id') or current
        for _ in range(20000):
            pos=f.tell(); raw=f.readline(4*1024*1024)
            if not raw or not raw.endswith(b'\n'): break
            obj=json.loads(raw); p=obj.get('payload',{})
            if obj.get('type')=='turn_context' or (obj.get('type')=='event_msg' and p.get('type')=='task_started'):
                current=p.get('turn_id') or current
            if consumed_turn and current and current!=consumed_turn:
                superseded=True
                break
            user_text=None
            if obj.get('type')=='event_msg' and p.get('type')=='user_message': user_text=p.get('message')
            if obj.get('type')=='response_item' and p.get('type')=='message' and p.get('role')=='user':
                user_text='\n'.join(x.get('text','') for x in p.get('content',[]) if x.get('type')=='input_text')
            if user_text is not None:
                # Native response_item user records can append one LF when a
                # queued message steers an active turn. Preserve the envelope
                # byte-for-byte otherwise; substring matching is not evidence.
                matches = user_text==expected or (obj.get('type')=='response_item' and user_text==expected+'\n')
                if matches:
                    consumed=True
                    consumed_turn=consumed_turn or p.get('turn_id') or current
                elif consumed:
                    # Multiple queued requests can steer the SAME native turn.
                    # Share only its eventual source-backed reply, never the
                    # subsequent user's envelope. Unknown turn identity blocks.
                    if consumed_turn and current==consumed_turn:continue
                    break
            if not consumed: continue
            # Keep complete exposed records; private reasoning is not exposed in the UI or copied.
            if obj.get('type')=='response_item' and p.get('type')=='reasoning': continue
            observations.append((str(pos),obj))
            if obj.get('type')=='response_item' and p.get('type')=='message' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):
                final=True
            if obj.get('type')=='event_msg' and p.get('type') in ('task_complete','turn_aborted','task_aborted'):
                if consumed_turn and p.get('turn_id') not in (None,consumed_turn):continue
                if consumed_turn and p.get('turn_id')==consumed_turn and p.get('type') in ('turn_aborted','task_aborted'):
                    aborted={'classification':'native_aborted','turn_id':consumed_turn,'abort_source_key':str(pos),'aborted_at':obj.get('timestamp')}
                break
    if consumed and consumed_turn and not final and (superseded or aborted):
        frontier=inspect(path)
        turn=frontier['turns'].get(consumed_turn,{})
        proof=next((d for d in frontier['dead_no_final'] if d['turn_id']==consumed_turn),None) if superseded else None
        if aborted and turn.get('root') and turn.get('started') and turn.get('aborted') and not turn.get('final') and not turn.get('completed'):
            proof=aborted
        if proof:
            observations.append(('interrupted:'+consumed_turn,{'type':'interrupted','native_id':binding['native_id'],**proof,'detail':'This chat stopped before answering one message.'}))
        after=path.stat()
        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise Refused('Native source changed during delivery audit.')
    return observations,consumed,final

def request(handler):
    from urllib.parse import urlsplit,parse_qs
    parsed=urlsplit(handler.path)
    transfer_paths=('/api/messages/transfer/prepare','/api/messages/transfer/commit','/api/messages/transfer/cancel')
    if parsed.path not in ('/api/messages','/api/messages/send','/api/messages/resend','/api/messages/probe','/api/messages/history','/api/messages/outbox','/api/messages/conversation','/api/messages/image','/api/messages/follower')+transfer_paths: return False
    app=getattr(handler.server,'messaging',None)
    def respond(value,status=200): handler.respond(encoded(value).encode('utf-8'),'application/json; charset=utf-8',status=status)
    if app is None: respond({'error':'Messaging is not enabled.'},503); return True
    everyday=getattr(app,'everyday',None) is not None
    m2b=everyday and (getattr(app,'request_v2',False) is True or getattr(app,'request_v3',False) is True)
    hosts={f'127.0.0.1:{handler.server.server_port}'} if everyday else {f'127.0.0.1:{handler.server.server_port}',f'localhost:{handler.server.server_port}'}
    posts=('/api/messages/send','/api/messages/conversation') if m2b else ('/api/messages/send',)
    if everyday and (handler.client_address[0]!='127.0.0.1' or (handler.command=='POST' and handler.path not in posts)):
        respond({'error':'This operation is not admitted.','save_state':'UNCONFIRMED'},403);return True
    host=handler.headers.get('Host')
    if (len(handler.headers.get_all('Host',[]))!=1 or host not in hosts or
        len(handler.headers.get_all('Origin',[]))>1 or handler.headers.get('Origin') not in (None,'http://'+host) or
        handler.headers.get('Sec-Fetch-Site') not in (None,'none','same-origin')):
        respond({'error':'Same-origin local requests only.'},403); return True
    gets=('/api/messages','/api/messages/outbox','/api/messages/image','/api/messages/conversation') if m2b else ('/api/messages','/api/messages/outbox')
    if everyday and handler.command=='GET' and parsed.path not in gets:
        respond({'error':'This reader is not enabled in Everyday M1.'},403);return True
    if handler.command=='GET' and parsed.path=='/api/messages/outbox':
        try:
            if not everyday or len(parsed.query)>(256 if m2b else 160):raise Refused('Invalid history request.')
            q=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=5 if m2b else 3)
            respond(app.outbox_history(q))
        except (ValueError,sqlite3.Error,OSError):
            respond({'error':'This history page could not be read. Retained records were not changed.'},400)
        return True
    if handler.command=='GET' and parsed.path=='/api/messages/conversation' and m2b:
        try:
            if len(parsed.query)>32:raise Refused('Invalid room request.')
            respond(extras.rooms(app,parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=1)))
        except (ValueError,sqlite3.Error,OSError):respond({'error':'Rooms could not be read. Nothing changed.'},400)
        return True
    if handler.command=='GET' and handler.path=='/api/messages/follower':
        respond(app.seat_follower.snapshot() if app.seat_follower else {'state':'DISABLED'});return True
    if handler.command=='GET' and handler.path=='/api/messages':
        try: respond(app.snapshot())
        except SnapshotUnavailable as exc:
            worker=getattr(app,'maintenance_worker',None)
            health=worker.snapshot() if worker is not None else {'state':'NOT_STARTED'}
            detail=' '+health.get('detail','') if health.get('attention_required') else ''
            respond({'error':(getattr(app,'restart_required',None) or str(exc))+detail,'restart_required':getattr(app,'restart_required',None),'maintenance_worker':health},503)
        return True
    if handler.command=='GET' and parsed.path=='/api/messages/image':
        try:
            if len(parsed.query)>128:raise ValueError('Invalid picture selection.')
            extras.serve_image(app,handler,parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=2))
        except (ValueError,sqlite3.Error,OSError,IndexError):respond({'error':'Picture unavailable.'},400)
        return True
    if handler.command=='GET' and parsed.path=='/api/messages/history':
        try:
            if len(parsed.query)>512:raise ValueError('Invalid saved-chat query.')
            q=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
            if set(q)!={'seat','native_id','after'} or any(len(v)!=1 for v in q.values()):raise ValueError('Invalid saved-chat query.')
            respond(messaging_lineage.read_saved(app,q['seat'][0],q['native_id'][0],int(q['after'][0])))
        except (ValueError,sqlite3.Error,OSError):respond({'error':'Saved turns are unavailable for this selection. Nothing changed.'},400)
        return True
    if handler.command!='POST' or handler.path not in ('/api/messages/send','/api/messages/resend','/api/messages/probe','/api/messages/conversation')+transfer_paths: respond({'error':'Method not allowed.'},405); return True
    if (handler.headers.get('Origin')!='http://'+host or handler.headers.get('X-ADE-CSRF')!=app.token or
        handler.headers.get('Content-Type')!='application/json' or handler.headers.get('Transfer-Encoding') or
        len(handler.headers.get_all('Content-Length',[]))!=1):
        respond({'error':'Message origin could not be verified.'},403); return True
    try:
        if getattr(app,'dispatch_after_position',None) is not None:
            if handler.path!='/api/messages/send':raise Refused('This fixed-seat trial permits only new owner messages; no resend, probe or seat changes.')
            app.maintenance.preflight('dispatch')
        if everyday:app.everyday.preflight('save')
        size=int(handler.headers['Content-Length'])
        limit=extras.MAX_REQUEST if handler.path=='/api/messages/send' and (m2b or not everyday) else MAX_BYTES+4096
        if not 0<size<=limit: raise Refused('Message request too large.')
        handler.connection.settimeout(5)
        raw=handler.rfile.read(size)
        if len(raw)!=size: raise Refused('Incomplete request.')
        def unique(items):
            value={}
            for key,item in items:
                if key in value:raise Refused('Duplicate request field.')
                value[key]=item
            return value
        payload=json.loads(raw,object_pairs_hook=unique)
        if handler.path in transfer_paths:
            policy=transfer_policy(app)
            if policy.get('enabled') is not True or policy.get('module_sha256')!=file_digest(Path(seat_transfer.__file__)):
                raise Refused('Seat transfer is not enabled for this reviewed module.')
            required={'seat_transfer.py','seat_transfer_proof.py','capture_rebind.py','messaging.py','messaging_evidence.py','snapshot_boundary.py', 'maintenance_runtime.py', 'message_window.py', 'maintenance_worker.py', 'export_recovery.py', 'transfer_expiry.py', 'native_parser.py', 'native_reconcile.py', 'native_audit.py', 'ade_capture.py', 'capture_maintenance.py', 'reply_capture.py'}
            pins=policy.get('files',{})
            if set(pins)!=required or any(file_digest(Path(__file__).parent/name)!=pins[name] for name in required):
                raise Refused('The reviewed transfer package changed; review it before switching chats.')
            if handler.path.endswith('/prepare'):respond(app.transfers.prepare(payload));return True
            if not isinstance(payload,dict) or set(payload)!={'id','approval'}:raise Refused('Exact transfer and approval required.')
            if not payload['approval']:raise Refused('Owner approval reference required.')
            if handler.path.endswith('/cancel'):
                app.transfers.cancel(payload['id']);respond({'state':'CANCELLED'});return True
            respond(app.transfers.commit(payload['id'],payload['approval']));return True
        if handler.path=='/api/messages/conversation':
            respond({'id':extras.organize(app,payload,now())});return True
        if handler.path=='/api/messages/resend':
            mid=app.resend(payload)
            # Explicit admitted maintenance owns queue progression.
            respond({'id':mid,'state':'SAVED','resend_of':payload['resend_of']},202);return True
        probe=handler.path=='/api/messages/probe'
        if probe:
            if not isinstance(payload,dict) or set(payload) not in ({'id'},{'id','recipient'}):raise Refused('Diagnostic accepts an ID and one recipient.')
            recipient=payload.get('recipient','codex')
            if recipient not in ('codex','claude'): raise Refused('Unknown diagnostic recipient.')
            text=('Codex-authored ADE delivery check. Please acknowledge that this diagnostic reached the existing Codex 036 chat, without performing any other action. The owner will send their own test message next.' if recipient=='codex' else
                  'Codex-authored ADE delivery check for Claude 9. Reply once in this native chat with: Claude 9 received this ADE diagnostic. No peer note or other task is requested by this probe. The owner will send their own test message next.')
            payload={'id':payload['id'],'recipients':[recipient],'text':text}
        mid=app.submit(payload,probe=probe)
    except LiveSourceDefer:
        # A prior attempt may have saved this ID; preflight cannot resolve it.
        handler.close_connection=True
        respond({'error':'The save result is unconfirmed. Check this same request again.',
                 'save_state':'UNCONFIRMED'},503);return True
    except sqlite3.Error:
        if not everyday:raise
        respond({'error':'Paused: the message store could not be updated. Stop, then Review Start to inspect.',
                 'save_state':'UNCONFIRMED'},503);return True
    except (ValueError,UnicodeError,OSError) as exc:
        if everyday and isinstance(exc,OSError):
            respond({'error':'Paused: the save result could not be verified. Stop, then Review Start to inspect.',
                     'save_state':'UNCONFIRMED'},503);return True
        resolution=exc.receipt if isinstance(exc,NotSaved) else ({'save_state':'UNCONFIRMED'} if everyday else {})
        respond({'error':str(exc),**resolution},400); return True
    # Record is committed before returning and dispatch runs once under the owner lock.
    # Explicit admitted maintenance owns queue progression.
    respond({'id':mid,'state':'SAVED'},202)
    return True
