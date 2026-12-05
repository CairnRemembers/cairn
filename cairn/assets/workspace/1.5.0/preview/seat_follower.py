"""Opt-in roster follower. Uses Transfers; never sends messages or writes the vault.

The owner-approved policy authorizes following this roster for a bounded lease.
Roster records select targets, not authority. Native identity/capture/lineage gates
remain in Transfers. Old deliveries (including UNKNOWN) are never rewritten here.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from datetime import datetime, timezone

SCHEMA = 'ade-seat-follower/1'
PACKAGE = ('seat_follower.py', 'seat_transfer.py', 'seat_transfer_proof.py',
           'capture_rebind.py', 'messaging.py', 'messaging_evidence.py', 'snapshot_boundary.py', 'maintenance_runtime.py', 'message_window.py', 'maintenance_worker.py', 'export_recovery.py', 'transfer_expiry.py', 'native_parser.py', 'native_reconcile.py', 'native_audit.py', 'ade_capture.py', 'capture_maintenance.py', 'reply_capture.py')
ROOT = Path(__file__).resolve().parent


def runtime_package(app):
    """Return hashes of completed frozen-byte loads, never caller/disk guesses."""
    loader=getattr(app,'follower_snapshot_loader',None)
    if (loader is None or loader is not globals().get('__loader__')
            or getattr(loader,'snapshot_schema',None)!='ade-follower-loaded-snapshot/1'):
        raise ValueError('Follower requires the verified server snapshot loader.')
    evidence=loader.package_evidence()
    if evidence.get('schema')!='ade-follower-loaded-snapshot/1' or set(evidence.get('files',{}))!=set(PACKAGE):
        raise ValueError('Follower loaded package evidence is incomplete.')
    return dict(evidence['files'])

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def read(path):
    raw = Path(path).read_bytes()
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError('Follower input exceeds its size limit.')
    return json.loads(raw.decode('utf-8-sig')), digest(raw)

def intent_hash(policy):
    # The answer UUID cannot exist before the question; only evidence fields are
    # excluded. All executable scope (including pins, seats, expiry) is covered.
    intent = {k: v for k, v in policy.items() if k not in ('owner_approval', 'approval')}
    return digest(json.dumps(intent, sort_keys=True, separators=(',', ':')).encode())

def approval_question(policy):
    transitions=policy.get('account_transitions',[])
    allowance=' This permits verified same-account transfers only; uncertain deliveries are never resent.'
    if transitions:
        allowance=' This also permits these exact Claude account moves: '+json.dumps(transitions,sort_keys=True,separators=(',',':'))+'. Account attribution stays unchanged; uncertain deliveries are never resent.'
    if policy.get('preparation',{}).get('enabled') is True:
        allowance+=' This authorizes the pinned post-S1 tools to capture eligible completed native turns, lock already-matching Claude attribution from Desktop proof, and publish readiness; capture holds stay in force.'
    return ('Enable automatic ADE seat following for ' + ', '.join(policy['seats'])
            + ' until ' + datetime.fromtimestamp(policy['expires_unix'], timezone.utc).isoformat()
            + ' using policy ' + intent_hash(policy)
            + '?'+allowance)

def verify_owner_policy(policy, now, granted=False):
    """A real native human answer to the exact policy question, not note text.

    Initial activation requires a fresh latest human yes. Subsequent checks keep
    the bounded grant while checking its original evidence and later revocation.
    A general owner-reference string alone is never an activation credential.
    """
    proof = policy.get('approval')
    fields = {'kind', 'app_session_file', 'session_id', 'transcript', 'question_uuid', 'answer_uuid'}
    if not isinstance(proof, dict) or set(proof) != fields or proof['kind'] != 'claude-human':
        raise ValueError('Follower activation needs native human approval evidence for this exact policy.')
    if policy.get('owner_approval') != 'claude:' + proof['session_id'] + ':' + proof['answer_uuid']:
        raise ValueError('Approval reference does not identify the native owner answer.')
    app_path = Path(proof['app_session_file']).resolve()
    meta, _ = read(app_path)
    from seat_transfer_proof import claude_app_record
    profile = app_path.parent.parent.name + '/' + app_path.parent.name
    if claude_app_record(meta.get('sessionId'), profile).resolve() != app_path or meta.get('cliSessionId') != proof['session_id']:
        raise ValueError('Approval app/transcript identity is mismatched.')
    source = Path(proof['transcript']).resolve()
    if not source.is_relative_to((Path.home()/'.claude/projects').resolve()) or source.name != proof['session_id'] + '.jsonl':
        raise ValueError('Approval must use its exact native Claude transcript.')
    rows = []
    with source.open('rb') as stream:
        for raw in stream:
            if not raw.endswith(b'\n'):
                raise ValueError('Approval source has an incomplete record.')
            row = json.loads(raw)
            if row.get('type') in ('user', 'assistant') and not row.get('isSidechain') and row.get('sessionId') == proof['session_id']:
                rows.append(row)
    answers = [(i, r) for i, r in enumerate(rows) if r.get('uuid') == proof['answer_uuid']]
    questions = [r for r in rows if r.get('uuid') == proof['question_uuid']]
    if len(answers) != 1 or len(questions) != 1:
        raise ValueError('Approval question/answer is missing or ambiguous.')
    index, answer = answers[0]
    def text(row):
        content = row.get('message', {}).get('content', [])
        value = content if isinstance(content, str) else '\n'.join(x.get('text', '') for x in content if isinstance(x, dict) and x.get('type') == 'text')
        return re.sub(r'<system-reminder>.*?</system-reminder>', '', value, flags=re.S).strip()
    def human(row):
        return row.get('type') == 'user' and (row.get('origin') or {}).get('kind') == 'human' and row.get('turnOrigin') == 'human'
    if not human(answer) or re.sub(r'[\s.!]+$', '', text(answer).lower()) not in ('yes', 'i approve', 'approved'):
        raise ValueError('Policy answer is not an unqualified native human approval.')
    stamp = datetime.fromisoformat(answer['timestamp'].replace('Z', '+00:00')).timestamp()
    if stamp > now or abs(stamp - policy['issued_unix']) > 1800 or (not granted and now-stamp > 1800):
        raise ValueError('Owner approval was not fresh for this policy activation.')
    question = None
    for row in reversed(rows[:index]):
        if human(row):
            raise ValueError('Another owner message intervened before approval.')
        if row.get('type') == 'assistant' and text(row):
            question = row
            break
    if not question or question['uuid'] != proof['question_uuid'] or text(question).splitlines().count(approval_question(policy)) != 1:
        raise ValueError('Owner yes did not answer the exact policy question.')
    later = [row for row in rows[index+1:] if human(row)]
    if later and not granted:
        raise ValueError('Initial activation approval is no longer the latest human message.')
    # The owner may speak in the promoted Claude chat after native succession.
    # Resolve that chat from Desktop evidence; a missing/ambiguous source holds.
    roster, _ = read(policy['roster_path'])
    peer = roster['claude']; current_app = Path(peer['native_evidence']['app_session_file']).resolve()
    current, _ = read(current_app)
    profile = current_app.parent.parent.name + '/' + current_app.parent.name
    if (claude_app_record(peer['native_id'], profile).resolve() != current_app
            or current.get('sessionId') != peer['native_id']
            or current.get('cliSessionId') != peer['transcript'] or current.get('isArchived') is not False):
        raise ValueError('Current Claude revocation source identity is unverified.')
    sources = list((Path.home()/'.claude/projects').glob('*/'+peer['transcript']+'.jsonl'))
    if len(sources) != 1:
        raise ValueError('Current Claude revocation source is missing or ambiguous.')
    if sources[0].resolve() != source:
        with sources[0].open('rb') as stream:
            for raw in stream:
                if not raw.endswith(b'\n'):raise ValueError('Current Claude source has an incomplete record.')
                row = json.loads(raw)
                if row.get('sessionId') == peer['transcript'] and not row.get('isSidechain') and human(row):
                    at = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
                    if at >= policy['issued_unix']:later.append(row)
    def revoked(row):
        value = re.sub(r'[\s.!]+$', '', text(row).lower())
        return (value in {'stop', 'cancel', 'revoke '+intent_hash(policy)}
                or bool(re.search(r'\b(stop|cancel|revoke|disable|turn\s+off|pause)\b', value)
                        and re.search(r'\b(follow\w*|seats?|ade)\b', value)))
    if any(revoked(row) for row in later):
        raise ValueError('Owner revoked automatic seat following.')
    return digest(json.dumps(proof, sort_keys=True).encode())

def binding(seat, old, entry):
    """Only a promoted current seat is a target; announcements are ignored."""
    native = entry['native_id']
    pattern = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
    if not re.fullmatch(('local_' if seat == 'claude' else '') + pattern, native):
        raise ValueError('Roster has an invalid native identity.')
    evidence = entry['native_evidence']
    if evidence['native_id'] != native:
        raise ValueError('Roster identity and native evidence disagree.')
    new = copy.deepcopy(old)
    new.update(native_id=native, label=entry['seat'])
    if seat == 'codex':
        new['transcript'] = evidence['session']
    else:
        app_path = Path(evidence['app_session_file'])
        meta, _ = read(app_path)
        if (meta.get('sessionId') != native or meta.get('isArchived') is not False
                or meta.get('cliSessionId') != entry['transcript']):
            raise ValueError('Claude app identity is missing, archived or mismatched.')
        new['transcript_session'] = entry['transcript']
        new['app_profile'] = app_path.parent.parent.name + '/' + app_path.parent.name
        # Resolve in the existing native project root; do not trust arbitrary code.
        project = Path(meta['cwd']).resolve()
        old_project = Path(old['transcript']).parent
        transcript = old_project / (entry['transcript'] + '.jsonl')
        if not transcript.is_file():
            raise ValueError('Claude successor transcript is not in the current project; explicit binding review required.')
        new['transcript'] = str(transcript)
        new['reason'] = 'Messages wait while this Claude chat is busy.'
        if not project.is_absolute():
            raise ValueError('Claude project path must be absolute.')
    if not Path(new['transcript']).is_absolute():
        raise ValueError('Native transcript path must be absolute.')
    return new


class Follower:
    def __init__(self, app, clock=time.time):
        self.app = app
        self.clock = clock
        self.policy_path = app.config_path.parent / 'seat-follower-policy.json'
        self.stop = threading.Event()
        self.thread = None
        self.next_seat = 0
        self.tick_mutex = threading.Lock()
        self._status = {'state': 'DISABLED', 'detail': 'Automatic seat following is not enabled.'}
        try:self.loaded = runtime_package(app)
        except ValueError:self.loaded = {}
        self.initialized = False

    def snapshot(self):
        """Cached observation only: no recovery, DB access, transfer or dispatch."""
        try:
            loaded=runtime_package(self.app)
            verified=bool(self.loaded) and loaded==self.loaded
        except ValueError:
            loaded={};verified=False
        return {**copy.deepcopy(self._status), 'loaded_package': loaded if verified else {},
                'loaded_package_verified':verified,'server_pid':os.getpid()}

    def status(self, state, detail, **extra):
        self._status = {'state': state, 'detail': detail, 'checked_at': self.clock(), **extra}
        return self.snapshot()

    def context(self):
        if not self.loaded or runtime_package(self.app)!=self.loaded:
            raise ValueError('Follower runtime package is unverified; reviewed server restart required.')
        policy, ph = read(self.policy_path)
        if policy.get('schema') != SCHEMA or policy.get('enabled') is not True:
            raise ValueError('Automatic seat following is disabled.')
        if not isinstance(policy.get('owner_approval'), str) or not policy['owner_approval'].strip():
            raise ValueError('The follower needs its recorded owner approval reference.')
        expiry = policy.get('expires_unix')
        issued = policy.get('issued_unix')
        if (type(expiry) is not int or type(issued) is not int
                or not issued <= self.clock() < expiry <= issued + 86400):
            raise ValueError('Automatic seat following lease has expired.')
        seats = policy.get('seats')
        if not isinstance(seats, list) or not seats or len(set(seats)) != len(seats) or not set(seats) <= {'codex', 'claude'}:
            raise ValueError('Follower policy must name exact seats.')
        transitions=policy.get('account_transitions',[])
        fields={'seat','old_native_id','new_native_id','old_account','new_account'}
        if not isinstance(transitions,list) or len(transitions)>1 or any(not isinstance(t,dict) or set(t)!=fields or t['seat']!='claude' or 'claude' not in seats or not all(isinstance(v,str) and v for v in t.values()) or t['old_account']==t['new_account'] for t in transitions):
            raise ValueError('Account policy must name at most one exact Claude transition.')
        files = policy.get('files')
        if files != self.loaded or set(files) != set(PACKAGE):
            raise ValueError('Follower policy does not match the loaded reviewed package; restart/review required.')
        if any(digest((ROOT / n).read_bytes()) != h for n, h in self.loaded.items()):
            raise ValueError('Follower package changed on disk; held until reviewed reload.')
        transfer, _ = read(self.app.config_path.parent / 'seat-transfer-policy.json')
        expected = {n: h for n, h in files.items() if n != 'seat_follower.py'}
        if transfer.get('enabled') is not True or transfer.get('files') != expected or transfer.get('module_sha256') != files['seat_transfer.py']:
            raise ValueError('Transfer policy pins do not match the follower package.')
        roster_path = Path(policy['roster_path'])
        if not roster_path.is_absolute():
            raise ValueError('Roster path must be absolute.')
        roster, rh = read(roster_path)
        if type(roster.get('rev')) is not int or roster['rev'] < 1:
            raise ValueError('Roster revision is invalid.')
        key = 'authority:' + intent_hash(policy)
        with self.app.connection() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='seat_follower_events'").fetchone()
            row = db.execute("SELECT body FROM seat_follower_events WHERE attempt=? AND state='GRANTED' ORDER BY seq DESC LIMIT 1", (key,)).fetchone() if exists else None
        expected = digest(json.dumps(policy.get('approval'), sort_keys=True).encode())
        granted = bool(row and json.loads(row[0]).get('approval_digest') == expected)
        verify_owner_policy(policy, self.clock(), granted)
        config, ch = read(self.app.config_path)
        if config != self.app.config or self.app.transfer_export_pending:
            raise ValueError('Durable transfer export needs recovery before following.')
        return policy, roster, (ph, rh, ch)

    def unchanged(self, token):
        if self.stop.is_set() or self.context()[2] != token:
            raise ValueError('Follower policy, roster or route changed at the transfer boundary.')

    def initialize(self):
        if self.initialized:
            return
        with self.app.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS seat_follower_events(seq INTEGER PRIMARY KEY, attempt TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL)')
            for action in ('UPDATE', 'DELETE'):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS follower_no_{action} BEFORE {action} ON seat_follower_events BEGIN SELECT RAISE(ABORT,'append-only follower evidence'); END")
        self.initialized = True

    def record(self, key, state, **body):
        with self.app.connection() as db:
            db.execute('INSERT INTO seat_follower_events(attempt,state,body) VALUES(?,?,?)',
                       (key, state, json.dumps(dict(at=self.clock(), **body), sort_keys=True)))

    def latest(self, key):
        with self.app.connection() as db:
            row = db.execute('SELECT state,body FROM seat_follower_events WHERE attempt=? ORDER BY seq DESC LIMIT 1', (key,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (None, {})

    # Stage B D5 (HOLD2, after Codex75 review): durable per-seat dispatch gate, read by
    # messaging.follower_gate() in the same write transaction as DISPATCH_INTENT.
    # Engagement comes from the policy file, not from rows: while an enabled policy names
    # a seat, the old chat is sendable only under a FRESH ELIGIBLE row for that exact
    # native id, bound to the current policy and roster bytes. Only an explicit
    # enabled:false (or dropping the seat) disengages; a missing policy holds.
    GATE_STATES = ('ELIGIBLE', 'HOLD', 'DISENGAGED')
    GATE_TTL = 60  # seconds; the follower ticks every 15 s and refreshes at half life

    def gate(self, seat, state, native_id, reason='', **bound):
        if state not in self.GATE_STATES:
            raise ValueError('Unknown dispatch gate state.')
        key = 'dispatch-hold:' + seat
        current, body = self.latest(key)
        same = (current == state and body.get('native_id') == native_id and body.get('reason', '') == reason
                and all(body.get(k) == v for k, v in bound.items() if k != 'expires_unix'))
        if same and (state != 'ELIGIBLE' or body.get('expires_unix', 0) - self.clock() > self.GATE_TTL / 2):
            return
        self.record(key, state, seat=seat, native_id=native_id, reason=reason, **bound)

    def engaged(self):
        """Seats whose latest gate is not DISENGAGED; empty if no journal yet."""
        with self.app.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='seat_follower_events'").fetchone():
                return []
        return [s for s in ('codex', 'claude') if self.latest('dispatch-hold:' + s)[0] not in (None, 'DISENGAGED')]

    def sendable(self, binding):
        """Positive evidence that the CURRENT chat can still be sent to; a reason if not.
        Read-only. Run outside app.mutex (it reads whole native sources)."""
        try:
            from messaging import validate_source
            validate_source(binding)
            if binding.get('kind') == 'codex_queue':
                from codex_frontier import inspect, resolve_source
                source, _ = resolve_source(binding['transcript'], binding['native_id'])
                with Path(source).open('rb') as f:
                    head = json.loads(f.readline(2 * 1024 * 1024)).get('payload', {})
                inspect(Path(source))
                if not head.get('cwd'):
                    return 'native source has no workspace'
                from seat_transfer_proof import stop_marker
                stop = stop_marker(Path(head['cwd']))
                if stop:
                    return stop
            elif binding.get('kind') == 'claude_file_inbox':
                from seat_transfer_proof import claude_app_record, _jsonl
                meta = json.loads(claude_app_record(binding['native_id'], binding.get('app_profile')).read_bytes())
                if meta.get('isArchived') is not False:
                    return 'the chat is archived'
                _jsonl(binding['transcript'])
            else:
                return 'unsupported seat kind'
        except Exception as exc:
            return type(exc).__name__ + ': ' + str(exc)
        return None

    def gates(self, policy, roster, token, checks):
        now = self.clock()
        expires = min(int(policy['expires_unix']), int(now) + self.GATE_TTL)
        for seat in ('codex', 'claude'):
            current = self.app.members.get(seat, {}).get('native_id')
            if seat not in policy['seats']:
                if seat in self.engaged():
                    self.gate(seat, 'DISENGAGED', current, 'Seat removed from the follower policy.')
            elif roster[seat]['native_id'] != current:
                self.gate(seat, 'HOLD', current, 'A successor chat is registered; the old chat is not sent to until the move finishes.')
            else:
                checked, why = checks.get(seat, (None, 'not checked'))
                if checked != current:
                    why = why or 'the route changed during the check'
                if why:
                    self.gate(seat, 'HOLD', current, 'Current chat is not positively sendable: ' + why)
                else:
                    self.gate(seat, 'ELIGIBLE', current, '', expires_unix=expires,
                              policy_sha256=token[0], roster_sha256=token[1], boot=getattr(self.app, 'gate_boot', None))
        self.app.follower_gate_failed = None  # every seat's gate was written successfully

    def hold_engaged(self, reason):
        """Best effort; if this append fails, any ELIGIBLE row still expires in <= GATE_TTL."""
        try:
            with self.app.mutex:
                for seat in self.engaged():
                    state, body = self.latest('dispatch-hold:' + seat)
                    if state == 'ELIGIBLE':
                        self.gate(seat, 'HOLD', body.get('native_id'), 'Follower check failed: ' + reason)
            return None
        except Exception as exc:
            self.app.follower_gate_failed = str(exc) or type(exc).__name__
            return str(exc)

    def plan(self, seat, roster, revision, policy=None):
        old = self.app.members[seat]
        entry = roster[seat]
        successor = binding(seat, old, entry)
        payload = {'seat': seat, 'expected_revision': revision, 'successor': successor}
        # Retired/missed Codex hops use the existing, validated native lineage
        # protocol. A producer may publish only these evidence fields in roster.
        proof = entry.get('ade_transfer')
        if proof is not None:
            if seat not in ('codex', 'claude') or set(proof) != {'mode', 'skipped', 'evidence_files'} or proof['mode'] != 'retired':
                raise ValueError('Unexpected roster transfer evidence.')
            payload.update(copy.deepcopy(proof))
        # Existing identity checks are a read-only readiness check before PREPARING.
        skipped = payload.get('skipped', [])
        transitions=(policy or {}).get('account_transitions',[])
        match=[t for t in transitions if t['seat']==seat and t['old_native_id']==old['native_id'] and t['new_native_id']==successor['native_id']]
        if match:
            payload['account_transition']=copy.deepcopy(match[0])
            self.app.transfers.identity(self.app,seat,old,successor,skipped,account_transition=match[0])
        else:self.app.transfers.identity(self.app, seat, old, successor, skipped)
        if payload.get('mode') == 'retired':
            from seat_transfer_proof import lineage
            lineage(self.app, seat, [old, *skipped, successor], payload['evidence_files'])
        return payload

    def tick(self):
        with self.tick_mutex:
            return self._tick()

    def _tick(self):
        if not self.policy_path.exists():
            failed = self.hold_engaged('the follower policy file is missing without an owner disable record')
            if self.engaged():
                return self.status('HELD', 'Follower policy is missing; followed seats stay held until the owner disables or restores it.' + (' Hold write failed: ' + failed if failed else ''))
            return self.status('DISABLED', 'Automatic seat following is not enabled.')
        try:
            disabled, _ = read(self.policy_path)
        except Exception:
            disabled = None
        if isinstance(disabled, dict) and disabled.get('enabled') is False:
            try:
                with self.app.mutex:
                    self.initialize()
                    for seat in ('codex', 'claude'):  # every seat, rows or not (Codex78 R4 P1)
                        if self.latest('dispatch-hold:' + seat)[0] != 'DISENGAGED':
                            self.gate(seat, 'DISENGAGED', self.app.members.get(seat, {}).get('native_id'), 'Owner disabled automatic following.')
            except Exception as exc:
                return self.status('HELD', 'Follower disable could not be recorded: ' + str(exc))
            return self.status('DISABLED', 'Automatic seat following is disabled by the owner.')
        # Codex76 R2 P1-2: an enabled (or unreadable) policy engages its seats durably
        # before any check can fail, so a later missing policy file still holds.
        try:
            with self.app.mutex:
                self.initialize()
                listed = disabled.get('seats') if isinstance(disabled, dict) else None
                engage = [s for s in ('codex', 'claude') if not isinstance(listed, list) or s in listed]
                for seat in engage:
                    if self.latest('dispatch-hold:' + seat)[0] in (None, 'DISENGAGED'):
                        self.gate(seat, 'HOLD', self.app.members.get(seat, {}).get('native_id'), 'Follower enabled; this chat is not confirmed yet.')
        except Exception as exc:
            self.app.follower_gate_failed = str(exc) or type(exc).__name__
            return self.status('HELD', 'Follower engagement could not be recorded: ' + str(exc))
        try:
            # Read-only identity/lineage planning must not hold the send mutex.
            policy, roster, token = self.context()
            checks = {s: (self.app.members.get(s, {}).get('native_id'), self.sendable(self.app.members.get(s, {})))
                      for s in policy['seats'] if roster[s]['native_id'] == self.app.members.get(s, {}).get('native_id')}
            with self.app.mutex:
                self.unchanged(token)
                self.initialize()
                grant_key = 'authority:' + intent_hash(policy)
                if self.latest(grant_key)[0] != 'GRANTED':
                    self.record(grant_key, 'GRANTED', approval_digest=digest(json.dumps(policy.get('approval'), sort_keys=True).encode()))
                self.gates(policy, roster, token, checks)
                targets =[s for s in policy['seats'] if roster[s]['native_id'] != self.app.members[s]['native_id']]
            if not targets:
                return self.status('CURRENT', 'ADE is on the current registered chats. Delivery and capture are verified separately.')
            seat = targets[self.next_seat % len(targets)]
            self.next_seat += 1
            target = roster[seat]['native_id']
            # Holds belong to the destination, not incidental revisions. Another
            # seat moving must never silently clear an uncertain/cancelled attempt.
            key = digest(json.dumps([seat, target], sort_keys=True).encode())
            state, body = self.latest(key)
            if state in ('PREPARING', 'UNCERTAIN', 'CANCELLED', 'COMMITTED', 'COMMITTED_EXPORT_PENDING'):
                return self.status('HELD', 'A prior transfer needs reconciliation; it will not be prepared or sent again automatically.', seat=seat, target=target)
            tid = body.get('transfer_id') if state == 'PREPARED' else None
            payload = None if tid else self.plan(seat, roster, token[2],policy)
            # Mutations remain serialized with manual transfers/dispatch intents.
            with self.app.mutex:
                self.unchanged(token)
                if not tid:
                    with self.app.connection() as db:
                        if any(self.app.transfers.active(db, s) for s in ('codex', 'claude')):
                            return self.status('HELD', 'Another prepared transfer must finish first.', seat=seat, target=target)
                    self.unchanged(token)
                    self.record(key, 'PREPARING', seat=seat, target=target, revision=token[2])
                    try:
                        transition=payload.pop('account_transition',None)
                        options={'account_transition':transition} if transition is not None else {}
                        prepared = self.app.transfers.prepare(payload, boundary_check=lambda: self.unchanged(token),**options)
                        tid = prepared['id']
                        self.record(key, 'PREPARED', transfer_id=tid)
                    except Exception as exc:
                        # An exception may follow a successful insert. Never guess.
                        self.record(key, 'UNCERTAIN', reason=str(exc))
                        raise ValueError('Prepare outcome needs reconciliation: ' + str(exc)) from exc
                self.unchanged(token)
                with self.app.connection() as db:
                    event = db.execute('SELECT state FROM seat_transfer_events WHERE transfer_id=? ORDER BY seq DESC LIMIT 1', (tid,)).fetchone()
                if event is None or event[0] == 'CANCELLED':
                    self.record(key, 'CANCELLED', transfer_id=tid)
                    return self.status('HELD', 'Prepared transfer expired or was cancelled; review before retrying.', seat=seat)
                try:
                    receipt = self.app.transfers.commit(tid, policy['owner_approval'], boundary_check=lambda: self.unchanged(token))
                except Exception as exc:
                    with self.app.connection() as db:
                        committed = db.execute('SELECT body FROM seat_transfer_receipts WHERE transfer_id=?', (tid,)).fetchone()
                    if committed:
                        self.record(key, 'COMMITTED_EXPORT_PENDING', transfer_id=tid)
                        return self.status('HELD', 'Route committed; export recovery is required. No new transfer or resend.', seat=seat, transfer_id=tid)
                    return self.status('WAITING', str(exc), seat=seat, target=target, transfer_id=tid)
                self.record(key, 'COMMITTED', transfer_id=tid)
                return self.status('ROUTE_READY', 'ADE now follows ' + receipt['new_label'] + '. Native delivery and capture still need verification.', seat=seat, target=target, transfer_id=tid)
        except Exception as exc:
            failed = self.hold_engaged(str(exc))
            return self.status('HELD', str(exc) + (' (hold write failed: ' + failed + '; any ELIGIBLE gate expires within ' + str(self.GATE_TTL) + ' s)' if failed else ''))

    def run(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15)

    def start(self):
        if self.thread is not None:
            raise RuntimeError('Follower already started.')
        self.thread = threading.Thread(target=self.run, name='ade-seat-follower', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=5)
            if self.thread.is_alive():
                raise RuntimeError('Follower has not stopped; retain the outbox owner lock.')
