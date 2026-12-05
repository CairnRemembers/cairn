"""ade_readiness.py R2: per-member readiness for the forward ADE view (schema cairn-ade-readiness/0). Claude lane.

R1 (Claude session 32e16876, 2026-10-04) finishes the untested draft (sha256 43dea4c0...), which stays unchanged in
claude-ade-readiness-20261004. Changes are listed in README.md. R2 fixes the unhashable-state crash found in Codex review d75e3b61bb1e.

The owner asked for this at 16:49Z (Specs, Codex-verified): truthful per-member readiness and guided reconnect steps,
built only from evidence that already exists. The contract is in Cairn notes c490c114cc2b, 34d23f2ce4cf and
bccf04ab4e83, and in READINESS-SCHEMA.md.

Everything here is read-only, uses only the standard library, and makes no model calls:
- Claude: its own native transcript, read incrementally. That supplies the relay-watcher Monitor lease, working/idle,
  and the chat title.
- Codex: the dict passed in from Codex's codex_readiness.py, which is validated strictly.
- Specs: no local evidence. Its availability is always unknown.
- The optional `feed` (cairn-ade-feed/0) supplies last-message times.

What this view does not claim:
- A listener lease is only the last recorded lease. It cannot prove the app is still open.
- Sign-in state is never inferred.
- A recent capture is never treated as presence.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re

SCHEMA = 'cairn-ade-readiness/0'
# Default binding is the OLD pair, matching the frozen feed loader (ade_feed.py). Retargeting the view to the new pair is
# an explicit choice: pass endpoints=NEW_PAIR. It is never inferred.
ENDPOINTS = {'claude': '00000000-0000-4000-9000-000000000010', 'codex': '00000000-0000-4000-9000-000000000002',
             'specs': '00000000-0000-4000-9000-000000000001'}
NEW_PAIR = {'claude': '00000000-0000-4000-9000-000000000007', 'codex': '00000000-0000-4000-9000-000000000003',
            'specs': '00000000-0000-4000-9000-000000000001'}
DEFAULT_PATHS = dict(transcript=None, projects=Path(os.path.expanduser('~/.claude/projects')))
WATCH_SCRIPT = 'relay_watch.py'
STARTED = re.compile(r'Monitor started \(task (\w+), expires in (\d+)m')
ENDED = re.compile(r'<event>\s*\[Monitor (expired|exited|ended|stopped|killed|failed)\b')
STATUS_END = re.compile(r'<status>\s*(completed|killed|stopped|failed)\s*</status>')
TASK_ID = re.compile(r'<task-id>\s*(\w+)\s*</task-id>')
IDENT_BYTES = 65536
WORKING_WINDOW = timedelta(minutes=5)
REPORT_MAX_AGE = timedelta(seconds=60)
ACTIVE_CONTEXT = timedelta(minutes=30)
LABELS = {'ready': 'Listening (reported)', 'working': 'Working — messages may wait',
          'needs_reconnect': 'Needs reconnect', 'unknown': 'Availability unknown'}
LIMITATIONS = [
    'Sign-in state is never inferred.',
    'A listener shown as active is the last recorded lease; it cannot prove the app is still open.',
    "The Claude app's own busy/idle/offline status is not readable by this view.",
    'Specs is a cloud chat; its availability is not observable here.',
]
CODEX_KEYS = {'session', 'state', 'label', 'listener', 'activity', 'reconnect', 'evidence', 'checked_at'}
EV_KEYS = {'type', 'ref', 'at', 'label'}


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def parse_ts(v):
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def iso(t):
    return None if t is None else t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def clock(t):
    """Owner-facing local clock time, e.g. '12:58 PM'."""
    return t.astimezone().strftime('%I:%M %p').lstrip('0')


def ev(type_, ref, at, label):
    return dict(type=type_, ref=ref, at=iso(at) if isinstance(at, datetime) else at, label=label)


def _text_of(content):
    if isinstance(content, str):
        return content
    return ''.join(b.get('text', '') for b in content or [] if isinstance(b, dict) and isinstance(b.get('text'), str))


class _ClaudeTail:
    """Incremental, read-only scan of the Claude transcript. Complete lines only; the partial tail is held back, and
    a generation (prefix) check triggers a reset."""

    def __init__(self, path, session):
        self.path, self.session = Path(path), session
        self.reset()

    def reset(self):
        self.end, self.ident, self.prefix_len, self.malformed = 0, None, 0, 0
        self.pending, self.leases, self.title = {}, {}, None
        self.last_stop = self.last_record = None

    def poll(self):
        size = self.path.stat().st_size
        with open(self.path, 'rb') as f:
            if self.ident is not None:
                head = f.read(self.prefix_len)
                if size < self.end or sha(head) != self.ident:
                    self.reset()
            if self.ident is None:
                f.seek(0)
                head = f.read(IDENT_BYTES)
                self.prefix_len, self.ident = len(head), sha(head)
            f.seek(self.end)
            chunk = f.read()
        complete, sep, _tail = chunk.rpartition(b'\n')
        if not sep:
            return
        self.end += len(complete) + 1
        for line in complete.split(b'\n'):
            if not line.strip():
                continue
            try:
                d = json.loads(line.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                d = None
            if not isinstance(d, dict):
                self.malformed += 1
                continue
            self._record(d)

    def _record(self, d):
        if d.get('sessionId') != self.session:
            return
        if d.get('type') == 'custom-title' and isinstance(d.get('customTitle'), str):
            self.title = d['customTitle']
        at = parse_ts(d.get('timestamp'))
        if at is None or d.get('isSidechain'):
            return
        self.last_record = max(self.last_record, at) if self.last_record else at
        t = d.get('type')
        if t == 'system' and d.get('subtype') == 'stop_hook_summary':
            self.last_stop = at
        msg = d.get('message') if isinstance(d.get('message'), dict) else {}
        content = msg.get('content')
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if t == 'assistant' and b.get('type') == 'tool_use' and isinstance(b.get('input'), dict):
                if b.get('name') == 'Monitor' and WATCH_SCRIPT in str(b['input'].get('command', '')):
                    timeout = b['input'].get('timeout_ms')
                    ok = isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0
                    self.pending[b.get('id')] = (timeout if ok else None, at)
                elif b.get('name') == 'TaskStop':
                    tid = b['input'].get('task_id') or b['input'].get('shell_id')
                    if tid in self.leases and not self.leases[tid]['ended']:
                        self.leases[tid]['ended'] = ('stopped', at)
            if t == 'user' and b.get('type') == 'tool_result' and b.get('tool_use_id') in self.pending:
                m = STARTED.search(_text_of(b.get('content')))
                timeout, used_at = self.pending.pop(b['tool_use_id'])
                if m and m.group(1) not in self.leases:
                    span = timedelta(milliseconds=timeout) if timeout else timedelta(minutes=int(m.group(2)))
                    span = min(span, timedelta(minutes=int(m.group(2))))
                    self.leases[m.group(1)] = dict(start=used_at, expires=used_at + span, use=b['tool_use_id'], ended=None)
        notice = content if t == 'user' and isinstance(content, str) else None
        a = d.get('attachment') if isinstance(d.get('attachment'), dict) else {}
        if t == 'attachment' and a.get('type') == 'queued_command' and isinstance(a.get('prompt'), str):
            notice = a['prompt']
        if notice and notice.lstrip().startswith('<task-notification>'):
            tid, end = TASK_ID.search(notice), ENDED.search(notice) or STATUS_END.search(notice)
            if tid and end and tid.group(1) in self.leases and not self.leases[tid.group(1)]['ended']:
                self.leases[tid.group(1)]['ended'] = (end.group(1), at)


def validate_codex(c, now, endpoints=None):
    """Return None when the Codex readiness dict matches the contract and is fresh, else the reason."""
    endpoints = endpoints or ENDPOINTS
    if c is None:
        return 'no Codex readiness report supplied'
    if not isinstance(c, dict) or set(c) != CODEX_KEYS:
        return 'report shape does not match the contract'
    if not isinstance(c['session'], str) or c['session'] != endpoints['codex']:
        return 'report is for a different session'
    if not isinstance(c['state'], str) or c['state'] not in LABELS or not isinstance(c['label'], str) or not 1 <= len(c['label']) <= 120:
        return 'report state or label invalid'
    checked = parse_ts(c['checked_at'])
    if checked is None:
        return 'report time invalid'
    if now - checked > REPORT_MAX_AGE or checked - now > REPORT_MAX_AGE:
        return 'readiness report is stale'
    li, ac = c['listener'], c['activity']
    if (not isinstance(li, dict) or set(li) != {'state', 'until', 'evidence'}
            or not isinstance(li['state'], str) or li['state'] not in ('active', 'expired', 'stopped', 'none', 'unknown')
            or (li['until'] is not None and parse_ts(li['until']) is None)):
        return 'listener block invalid'
    if (not isinstance(ac, dict) or set(ac) != {'state', 'last_at', 'evidence'} or not isinstance(ac['state'], str) or ac['state'] not in ('working', 'idle', 'unknown')
            or (ac['last_at'] is not None and parse_ts(ac['last_at']) is None)):
        return 'activity block invalid'
    rc = c['reconnect']
    if rc is not None and (not isinstance(rc, dict) or set(rc) != {'steps'} or not isinstance(rc['steps'], list)
                           or not 1 <= len(rc['steps']) <= 5 or not all(isinstance(s, str) and s for s in rc['steps'])):
        return 'reconnect block invalid'
    lists = (c['evidence'], li['evidence'], ac['evidence'])
    if not all(isinstance(x, list) for x in lists):
        return 'evidence invalid'
    for e in (e for x in lists for e in x):
        if (not isinstance(e, dict) or set(e) != EV_KEYS or not all(isinstance(e[k], str) for k in ('type', 'label'))
                or (e['at'] is not None and parse_ts(e['at']) is None)):
            return 'evidence invalid'
    return None


def _context(feed, speaker, now):
    msgs = feed.get('messages') if isinstance(feed, dict) else None
    if not isinstance(msgs, list):
        return dict(state='unknown', detail='Conversation feed not supplied.', last_message_at=None)
    times = [parse_ts(m.get('at')) for m in msgs if isinstance(m, dict) and m.get('speaker') == speaker
             and m.get('kind') in ('chat', 'relay_note')]
    times = [t for t in times if t]
    if not times:
        return dict(state='unknown', detail='No message from this member in the view yet.', last_message_at=None)
    last = max(times)
    return dict(state='active' if now - last <= ACTIVE_CONTEXT else 'quiet', detail=f'Last message {clock(last)}.',
                last_message_at=iso(last))


def _member(endpoints, mid, display, provider, status, context, presence, listener, action, evidence, extra=None):
    return dict(id=mid, session_id=endpoints[mid], display_name=display, provider=provider, status=status,
                label=LABELS[status], context=context, presence=presence, listener=listener,
                action=dict(action, available=False), details=dict(evidence=evidence, **(extra or {})))


class ReadinessReader:
    def __init__(self, paths=None, now=None, endpoints=None):
        endpoints = dict(ENDPOINTS if endpoints is None else endpoints)
        if set(endpoints) != set(ENDPOINTS) or not all(isinstance(v, str) and v for v in endpoints.values()):
            raise ValueError('endpoints must name exactly claude, codex and specs')
        self.endpoints = endpoints
        self.p = dict(DEFAULT_PATHS, **(paths or {}))
        self.now = now
        self._tail = None

    def _now(self):
        return self.now() if callable(self.now) else datetime.now(timezone.utc)

    def _transcript_path(self):
        if self.p['transcript'] is not None:
            return Path(self.p['transcript'])
        hits = sorted(Path(self.p['projects']).glob(f'*/{self.endpoints["claude"]}.jsonl'))
        if len(hits) != 1:
            raise OSError(f'transcript_not_found_or_ambiguous:{len(hits)}')
        return hits[0]

    def _claude(self, now, feed):
        checked = iso(now)
        context = _context(feed, 'Claude', now)
        try:
            path = self._transcript_path()
            if self._tail is None or self._tail.path != path:
                self._tail = _ClaudeTail(path, self.endpoints['claude'])
            self._tail.poll()
        except (OSError, UnicodeDecodeError) as exc:
            self._tail = None
            return _member(self.endpoints, 'claude', 'Claude', 'Claude (Claude desktop app)', 'unknown', context,
                           dict(state='unknown', detail='Claude transcript unreadable.', checked_at=checked),
                           dict(state='unknown', detail='Claude transcript unreadable.', checked_at=checked, expires_at=None),
                           dict(label='Check the Claude chat', description=f'This view could not read the Claude chat record ({exc.__class__.__name__}).'),
                           [ev('transcript_unreadable', None, now, str(exc))])
        tr = self._tail
        title = tr.title or 'the Claude chat'
        evidence = []
        if tr.malformed:
            evidence.append(ev('transcript_malformed_lines', None, now, f'{tr.malformed} malformed line(s) skipped'))
        live = [(tid, l) for tid, l in tr.leases.items() if not l['ended'] and now < l['expires']]
        latest = max(tr.leases.items(), key=lambda kv: kv[1]['start'], default=None)
        if live:
            tid, l = max(live, key=lambda kv: kv[1]['start'])
            listener = dict(state='active', checked_at=checked, expires_at=iso(l['expires']),
                            detail=f'Listener lease recorded until {clock(l["expires"])}; app availability not verified.')
            evidence.append(ev('claude_monitor_lease', tid, l['start'], f'relay watcher started; lease to {iso(l["expires"])}'))
        elif latest:
            tid, l = latest
            kind = l['ended'][0] if l['ended'] else 'expired'
            state = 'stopped' if kind in ('stopped', 'exited', 'ended', 'killed', 'failed') else 'expired'
            when = l['ended'][1] if l['ended'] else l['expires']
            listener = dict(state=state, checked_at=checked, expires_at=iso(l['expires']),
                            detail=f'Last listener {"stopped" if state == "stopped" else "expired"} at {clock(when)}.')
            evidence.append(ev('claude_monitor_lease_end', tid, when, f'relay watcher {kind}'))
        else:
            listener = dict(state='none', checked_at=checked, expires_at=None, detail='No relay listener recorded in this chat.')
        if tr.last_record and (tr.last_stop is None or tr.last_record > tr.last_stop) and now - tr.last_record < WORKING_WINDOW:
            presence = dict(state='working', checked_at=checked, detail=f'Working now (last activity {clock(tr.last_record)}).')
        elif tr.last_stop:
            presence = dict(state='idle', checked_at=checked, detail=f'Idle since {clock(tr.last_stop)}.')
        else:
            presence = dict(state='unknown', checked_at=checked, detail='No finished reply recorded yet.')
        if listener['state'] == 'active':
            note = ' Claude also picks up new notes between steps while working.' if presence['state'] == 'working' else ''
            action = dict(label='No action needed', description='Claude has a listener running for new Cairn notes.' + note)
            status = 'ready'
        else:
            action = dict(label='Reconnect Claude',
                          description=f'Open the Claude chat "{title}" and type: arm yourself',
                          steps=[f'Open the Claude chat "{title}".', 'Type: arm yourself',
                                 'Wait for "Listening (reported)" to appear here.'])
            status = 'needs_reconnect'
        return _member(self.endpoints, 'claude', 'Claude', 'Claude (Claude desktop app)', status, context, presence, listener, action, evidence,
                       dict(chat_title=tr.title))

    def _codex(self, now, codex, feed):
        checked = iso(now)
        context = _context(feed, 'Codex', now)
        problem = validate_codex(codex, now, self.endpoints)
        if problem is None:
            li, ac = codex['listener'], codex['activity']
            until = parse_ts(li['until'])
            status = codex['state']
            if status == 'ready' and not (li['state'] == 'active' and until and until > now):
                status, problem = 'unknown', 'reported ready without an unexpired listener'
            elif status == 'working' and ac['state'] != 'working':
                status, problem = 'unknown', 'reported working without working activity'
        if problem is not None:
            return _member(self.endpoints, 'codex', 'Codex', 'Codex (Codex app)', 'unknown', context,
                           dict(state='unknown', detail='Codex readiness not available.', checked_at=checked),
                           dict(state='unknown', detail='Codex readiness not available.', checked_at=checked, expires_at=None),
                           dict(label='Check the Codex chat', description=f'This view has no current Codex readiness ({problem}).'),
                           [ev('codex_readiness_rejected', None, now, problem)])
        if li['state'] == 'active' and until and until > now:
            listener = dict(state='active', checked_at=checked, expires_at=iso(until),
                            detail=f'Listener lease reported until {clock(until)}; app availability not verified.')
        else:
            listener = dict(state=li['state'] if li['state'] != 'active' else 'expired', checked_at=checked,
                            expires_at=li['until'], detail='No current Codex listener lease.')
            if status == 'ready':
                status = 'unknown'
        last = parse_ts(ac['last_at'])
        presence = dict(state=ac['state'], checked_at=checked,
                        detail={'working': 'Working on a task now.', 'idle': 'Idle.', 'unknown': 'Activity unknown.'}[ac['state']]
                        + (f' Last activity {clock(last)}.' if last else ''))
        if status == 'ready':
            action = dict(label='No action needed', description='Codex has a listener running for new Cairn notes.')
        elif status == 'working':
            action = dict(label='Messages may wait',
                          description='Codex is mid-task. New notes wait in its queue until its next check or until the task '
                                      'ends. If one seems stuck, press Steer in the Codex chat.')
        elif status == 'needs_reconnect':
            steps = codex['reconnect']['steps'] if codex['reconnect'] else ['Open the Codex chat.', 'Type: arm yourself']
            action = dict(label='Reconnect Codex', description=' '.join(steps), steps=steps)
        else:
            action = dict(label='Check the Codex chat', description='Codex readiness is unknown right now.')
        evidence = codex['evidence'] + li['evidence'] + ac['evidence']
        return _member(self.endpoints, 'codex', 'Codex', 'Codex (Codex app)', status, context, presence, listener, action, evidence,
                       dict(codex_label=codex['label'], reported_at=codex['checked_at']))

    def _specs(self, now, feed):
        checked = iso(now)
        return _member(self.endpoints, 'specs', 'Specs', 'Specs (cloud chat)', 'unknown', _context(feed, 'Specs', now),
                       dict(state='unknown', detail='Specs is a cloud chat; its activity is not visible here.', checked_at=checked),
                       dict(state='unknown', detail='Specs reads notes through the cloud bridge; no local listener evidence.',
                            checked_at=checked, expires_at=None),
                       dict(label='Open Specs in its cloud chat', description='This view only sees the notes Specs sends.'), [])

    def poll(self, codex_readiness=None, feed=None):
        now = self._now()
        members = [self._claude(now, feed), self._codex(now, codex_readiness, feed), self._specs(now, feed)]
        return dict(schema=SCHEMA, checked_at=iso(now), read_only=True, endpoints=dict(self.endpoints), members=members,
                    limitations=list(LIMITATIONS))
