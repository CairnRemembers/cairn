"""ade_feed.py: forward-only, read-only ADE conversation feed (schema cairn-ade-feed/0). Claude lane.

Owner scope (Specs 15:03Z; Codex verified it natively in 7b37c3605bcd): show every visible message in the existing
Claude and Codex sessions from 2026-10-04T15:02:47Z on, plus scoped Specs coordination notes, as a readable chat.

The sources, all read-only:
- the Cairn vault (sqlite mode=ro);
- this Claude session's native transcript;
- Codex peer-watch state.json and consumed/;
- the Codex adapter result, which the caller passes in (this module never imports Codex code).

There are no writes, no model or provider calls, and no third-party modules.
Contract: FEED-SCHEMA.md (Cairn ecd31405e18c, amended by 07dc12f24d80).

Every poll recomputes the full forward scope, so affected receipts are re-derived and earlier evidence can be
downgraded. Transcript offsets are only an in-memory read optimisation. A new FeedReader rescans from scratch, and
when a source's generation changes the epoch changes and the client must fully resync.
"""
from datetime import datetime, timezone
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

SCHEMA = 'cairn-ade-feed/0'
MARKER = 'CAIRN-SPECREF-20261001-6744'
START = '2026-10-04T15:02:47Z'
START_FLOOR = '2026-10-04T15:02'          # coarse SQL floor; the exact boundary is checked on the parsed timestamp
ENDPOINTS = {'claude': '00000000-0000-4000-9000-000000000010', 'codex': '00000000-0000-4000-9000-000000000002',
             'specs': '00000000-0000-4000-9000-000000000001'}
SPEAKER = {'claude': 'Claude', 'codex': 'Codex', 'specs': 'Specs'}
OUT = Path(__file__).resolve().parent / 'unconfigured'
DEFAULT_PATHS = dict(
    vault=Path(os.path.expanduser('~/.cairn/cairn.db')),
    transcript=None,                      # found under ~/.claude/projects/*/<claude endpoint>.jsonl
    projects=Path(os.path.expanduser('~/.claude/projects')),
    peer_watch=OUT / 'peer-watch',
    redactor=None,
    redactor_pin='9dde117e7bea1a6ccc7c6a48c74d26215ac73394af34b2af51c1edba15dcbe3b',
)
READ_TOOL, NOTE_TOOL = 'mcp__cairn__cairn_read', 'mcp__cairn__cairn_note'
IDENT_BYTES = 65536
WRITTEN = re.compile(r'\Awritten: \[([0-9a-z][0-9a-z\-]*)\] [a-z_]+\Z')
UUID = re.compile(r'\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
EVENT_ID = re.compile(r'\bid=((?:cloud-)?[0-9a-z]{12,64})\b')
NODE_TOKEN = re.compile(r'(?:cloud-)?[0-9a-f]{12,64}')
# Positively verified 2026-10-04 (Claude 15:10Z check): four interim status lines shown to the owner mid-turn were
# absent from the native transcript, while final replies were present. The feed shows only persisted text.
CLAUDE_COVERAGE = 'partial:persisted_text_only; interim status lines shown mid-turn may be absent from the transcript'
CLAUDE_GAP_NOTE = ('Claude side shows the text its harness persists. Some interim status lines shown mid-turn were verified '
                   'absent from the native transcript on 2026-10-04; final replies are shown in full.')
SPECS_COVERAGE = 'relay_only:scoped coordination notes; Specs chat itself not locally readable'
RANK = {'claude_native': 0, 'codex_native': 1, 'cairn_relay': 2}
CODEX_KEYS = {'source', 'state', 'detail', 'identity', 'checked_at', 'newest_at', 'coverage', 'messages',
              'relay_writes', 'relay_reads'}
MSG_KEYS = {'native_id', 'seq', 'at', 'role', 'text'}
LINK_KEYS = {'node_id', 'native_ref', 'at'}
ROLE_MAP = {'owner': ('owner', 'You', 'chat'), 'agent': ('agent', 'Codex', 'chat'),
            'delivery': ('delivery', 'Delivery', 'delivery')}


class Hold(Exception):
    """Fail closed: the feed cannot be produced honestly (e.g. a changed redactor pin)."""


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def canonical(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def parse_ts(v):
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def iso(t):
    return t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


START_DT = parse_ts(START)


def ev(type_, ref, at, label):
    return dict(type=type_, ref=ref, at=at, label=label)


def stage(state, *evidence):
    return dict(state=state, evidence=list(evidence))


def norm(s):
    return s.replace('\r\n', '\n').strip()


def load_redactor(path, pin):
    raw = Path(path).read_bytes()
    if sha(raw) != pin:
        raise Hold('redactor_pin_changed')
    ns = {'__name__': 'ade_feed_redactor', '__file__': str(path)}
    exec(compile(raw, str(path), 'exec'), ns)
    return ns['scrub']


def parse_control(text):
    """Return (header dict, body) for a relay note, or (None, text) when there is no well-formed control block."""
    if '---END_CONTROL---' not in text:
        return None, text
    head, body = text.split('---END_CONTROL---', 1)
    hdr = {}
    for line in head.splitlines():
        line = line.strip()
        if not line or (line.startswith('[') and line.endswith(']')):   # cloud-bridge provenance banner
            continue
        key, sep, value = line.partition(':')
        key = key.strip()
        if not sep or not re.fullmatch(r'[A-Z_]+', key) or key in hdr:
            return None, text
        hdr[key] = value.strip()
    return hdr, body.strip()


def endpoints_in(value):
    return [k for k, sid in ENDPOINTS.items() if sid in (value or '')]


class _Transcript:
    """Incremental reader of the append-only Claude transcript: complete lines only, held partial tail, generation check."""

    def __init__(self, path):
        self.path = Path(path)
        self.reset()

    def reset(self):
        self.end, self.line_no, self.records, self.started, self.malformed = 0, 0, [], False, 0
        self.ident, self.prefix_len = None, 0

    def poll(self):
        size = self.path.stat().st_size
        with open(self.path, 'rb') as f:
            if self.ident is not None:
                head = f.read(self.prefix_len)
                if size < self.end or sha(str(self.path).encode('utf-8') + head) != self.ident:
                    self.reset()                                    # truncated or rotated: new generation
            if self.ident is None:
                f.seek(0)
                head = f.read(IDENT_BYTES)
                self.prefix_len, self.ident = len(head), sha(str(self.path).encode('utf-8') + head)
            f.seek(self.end)
            chunk = f.read()
        complete, sep, _tail = chunk.rpartition(b'\n')
        if not sep:
            return
        self.end += len(complete) + 1
        for line in complete.split(b'\n'):
            idx = self.line_no
            self.line_no += 1
            if not line.strip():
                continue
            try:
                d = json.loads(line.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                d = None
            if not isinstance(d, dict):
                if self.started:
                    self.malformed += 1
                continue
            if not self.started:
                t = parse_ts(d.get('timestamp'))
                if t is None or t < START_DT:
                    continue
                self.started = True
            self.records.append((idx, d))


def _origin(d):
    o = d.get('origin')
    return o.get('kind') if isinstance(o, dict) else o


def _user_text(content):
    if isinstance(content, str):
        return content
    parts = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get('type') == 'text' and isinstance(b.get('text'), str):
            if not b['text'].lstrip().startswith('<system-reminder>'):
                parts.append(b['text'])
        elif b.get('type') == 'image':
            parts.append('[image attachment not shown]')
    return '\n'.join(parts)


def classify_claude(records, session):
    """Visible Claude-session items plus strict native tool pairs (the R2 rules) and delivery-event node ids."""
    records = [(idx, d) for idx, d in records if d.get('sessionId') == session]
    # Bind each mid-turn "remove" (absorbed) to the nearest earlier unbound queued_command with the same prompt. The
    # attachment is shown only if no human user record with that exact text lies between the two (no double display).
    absorbed, pending = set(), {}
    for idx, d in records:
        a = d.get('attachment') if isinstance(d.get('attachment'), dict) else {}
        if d.get('type') == 'attachment' and a.get('type') == 'queued_command' and isinstance(a.get('prompt'), str):
            pending.setdefault(a['prompt'], []).append(idx)
        elif d.get('type') == 'queue-operation' and d.get('operation') == 'remove' and pending.get(d.get('content')):
            first = pending[d['content']].pop()
            became_record = any(first < i < idx and e.get('type') == 'user' and _origin(e) == 'human'
                                and isinstance(e.get('message'), dict) and _user_text(e['message'].get('content')) == d['content']
                                for i, e in records)
            if not became_record:
                absorbed.add(first)
    items = []
    uses, results, use_count, result_count = {}, {}, {}, {}
    for idx, d in records:
        t, at, uid = d.get('type'), d.get('timestamp'), d.get('uuid') or f'L{idx}'
        side = bool(d.get('isSidechain'))
        msg = d.get('message') if isinstance(d.get('message'), dict) else {}
        content = msg.get('content')
        if side:
            pass                                                    # sidechain: only counted for id collisions below
        elif t == 'user' and not d.get('isMeta') and not d.get('isCompactSummary'):
            kind = _origin(d)
            if kind == 'human':
                text = _user_text(content)
                if text.strip():
                    items.append(dict(id=f'claude:{uid}', seq=idx, at=at, role='owner', text=text))
            elif kind == 'task-notification' and isinstance(content, str):
                items.append(dict(id=f'claude:{uid}', seq=idx, at=at, role='delivery', text=content))
        elif t == 'attachment':
            a = d.get('attachment') if isinstance(d.get('attachment'), dict) else {}
            p = a.get('prompt')
            if a.get('type') == 'queued_command' and isinstance(p, str) and idx in absorbed:   # absorbed mid-turn
                role = 'delivery' if p.lstrip().startswith('<task-notification>') else 'owner'
                items.append(dict(id=f'claude:{uid}', seq=idx, at=at, role=role, text=p))
        elif t == 'assistant' and isinstance(content, list):
            # Only text blocks are visible replies. Thinking blocks are never shipped or inspected.
            texts = [b['text'] for b in content if isinstance(b, dict) and b.get('type') == 'text'
                     and isinstance(b.get('text'), str) and b['text'].strip()]
            for n, text in enumerate(texts):
                items.append(dict(id=f'claude:{uid}' + (f':b{n}' if len(texts) > 1 else ''), seq=idx, at=at,
                                  role='agent', text=text))
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'tool_use' and isinstance(b.get('id'), str):
                use_count[b['id']] = use_count.get(b['id'], 0) + 1
                if t == 'assistant' and not side and b.get('name') in (READ_TOOL, NOTE_TOOL):
                    uses[b['id']] = dict(name=b['name'], input=b.get('input'), at=at, idx=idx)
            if b.get('type') == 'tool_result' and isinstance(b.get('tool_use_id'), str):
                result_count[b['tool_use_id']] = result_count.get(b['tool_use_id'], 0) + 1
                if t == 'user' and not side:
                    c = b.get('content')
                    rt = c if isinstance(c, str) else ''.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
                    results[b['tool_use_id']] = dict(text=rt, at=at, idx=idx, is_error=bool(b.get('is_error')))
    paired = {}
    for uid, u in uses.items():
        r = results.get(uid)
        tu, tr = parse_ts(u['at']), parse_ts(r['at']) if r else None
        if (use_count.get(uid) == 1 and result_count.get(uid) == 1 and r and r['idx'] > u['idx']
                and tu is not None and tr is not None and tr >= tu and not r['is_error']):
            paired[uid] = dict(u, result=r)
    delivered = {}
    for it in items:
        if it['role'] == 'delivery':
            for nid in EVENT_ID.findall(it['text']):
                delivered.setdefault(nid, []).append(it)
    return items, paired, delivered


def claude_read(note, paired):
    body = norm(note['text'])
    for uid, p in sorted(paired.items(), key=lambda kv: kv[1]['idx']):
        ids = p['input'].get('ids') if isinstance(p['input'], dict) else None
        if p['name'] != READ_TOOL or not isinstance(ids, list) or note['id'] not in ids:
            continue
        rt = norm(p['result']['text'])
        if f'── [{note["id"]}]' in rt and body in rt:
            return ev('claude_native_read', uid, p['at'], 'Claude read the full stored note (native transcript, main chain)')
    return None


def claude_written(note, paired):
    for uid, p in paired.items():
        if p['name'] != NOTE_TOOL or not isinstance(p['input'], dict) or not isinstance(p['input'].get('text'), str):
            continue
        m = WRITTEN.match(p['result']['text'].strip())
        if m and m.group(1) == note['id'] and norm(p['input']['text']) == norm(note['text']):
            return uid
    return None


def validate_codex(c):
    """Return None when the adapter result matches the contract, else the first problem found."""
    if not isinstance(c, dict) or set(c) != CODEX_KEYS:
        return 'adapter_keys'
    if c['source'] != 'codex_native' or c['state'] not in ('OK', 'STALE', 'ERROR', 'UNAVAILABLE'):
        return 'adapter_source_or_state'
    if not all(isinstance(c[k], str) for k in ('detail', 'identity', 'coverage')) or parse_ts(c['checked_at']) is None:
        return 'adapter_fields'
    if c['newest_at'] is not None and parse_ts(c['newest_at']) is None:
        return 'adapter_newest_at'
    if not isinstance(c['messages'], list) or not isinstance(c['relay_writes'], list) or not isinstance(c['relay_reads'], list):
        return 'adapter_lists'
    seen, last = set(), None
    for m in c['messages']:
        if not isinstance(m, dict) or not MSG_KEYS <= set(m) <= MSG_KEYS | {'phase'}:
            return 'message_keys'
        if not isinstance(m['native_id'], str) or not m['native_id'] or m['native_id'] in seen:
            return 'message_native_id'
        seen.add(m['native_id'])
        if not isinstance(m['seq'], int) or isinstance(m['seq'], bool) or (last is not None and m['seq'] <= last):
            return 'message_seq_order'
        last = m['seq']
        t = parse_ts(m['at'])
        if t is None or t < START_DT:
            return 'message_before_start_or_bad_time'
        if m['role'] not in ROLE_MAP or not isinstance(m['text'], str) or m.get('phase') not in (None, 'commentary', 'final_answer'):
            return 'message_role_text_phase'
    for link in c['relay_writes'] + c['relay_reads']:
        if (not isinstance(link, dict) or set(link) != LINK_KEYS or not all(isinstance(link[k], str) for k in LINK_KEYS)
                or parse_ts(link['at']) is None):
            return 'relay_link_shape'
    return None


class FeedReader:
    def __init__(self, paths=None, now=None):
        self.p = dict(DEFAULT_PATHS, **(paths or {}))
        self.now = now
        self.scrub = load_redactor(self.p['redactor'], self.p['redactor_pin'])
        self._transcript = None
        self._last_good = {}                  # source -> (messages, checked_at) kept across failed polls

    def _now(self):
        return self.now() if callable(self.now) else datetime.now(timezone.utc)

    def _transcript_path(self):
        if self.p['transcript'] is not None:
            return Path(self.p['transcript'])
        hits = sorted(Path(self.p['projects']).glob(f'*/{ENDPOINTS["claude"]}.jsonl'))
        if len(hits) != 1:
            raise OSError(f'transcript_not_found_or_ambiguous:{len(hits)}')
        return hits[0]

    def _read_vault(self):
        vault = Path(self.p['vault'])
        if not vault.is_file():
            raise OSError('vault_missing')
        con = sqlite3.connect(f'file:{vault.as_posix()}?mode=ro', uri=True)
        try:
            con.execute('BEGIN')
            # min(rowid) of rows at/after the floor bounds the scan by primary key; with "timestamp >= floor" kept below,
            # the result is exactly the unbounded query's result (a full-table LIKE scan took ~3s per poll on the real vault).
            low = con.execute('SELECT min(rowid) FROM nodes WHERE timestamp >= ?', (START_FLOOR,)).fetchone()[0]
            rows = [] if low is None else con.execute(
                "SELECT rowid, id, session, kind, timestamp, status, query FROM nodes "
                "WHERE rowid >= ? AND timestamp >= ? AND ((kind = 'conversation_turn' AND (session = ? OR session LIKE ?)) "
                "OR (kind != 'conversation_turn' AND query LIKE ?)) ORDER BY rowid",
                (low, START_FLOOR, ENDPOINTS['claude'], 'codex-' + ENDPOINTS['codex'][:8] + '%', f'%{MARKER}%')).fetchall()
            con.rollback()
        finally:
            con.close()
        return rows

    def _shipped(self, text):
        s = self.scrub(text)
        return s, s != text

    def poll(self, codex):
        now = self._now()
        checked = iso(now)
        warnings, sources = [], []

        # --- Claude native transcript
        claude_ident, claude_items, paired, delivered, transcript_ok = 'none', [], {}, {}, False
        try:
            tpath = self._transcript_path()
            if self._transcript is None or self._transcript.path != tpath:
                self._transcript = _Transcript(tpath)
            self._transcript.poll()
            tr = self._transcript
            claude_ident = tr.ident
            claude_items, paired, delivered = classify_claude(tr.records, ENDPOINTS['claude'])
            transcript_ok = tr.malformed == 0
            c_state = 'OK' if transcript_ok else 'DEGRADED'
            c_cov = CLAUDE_COVERAGE + ('' if transcript_ok else f';malformed_lines={tr.malformed}')
            c_detail = f'{len(claude_items)} visible items since {START}'
            if not transcript_ok:
                warnings.append(f'Claude transcript has {tr.malformed} malformed line(s) in scope; transcript-derived evidence is UNKNOWN.')
            self._last_good['claude_native'] = (claude_items, checked)
        except (OSError, UnicodeDecodeError) as exc:
            self._transcript = None
            claude_items, last_at = self._last_good.get('claude_native', ([], None))
            c_state, c_cov = 'ERROR', 'unknown'
            c_detail = f'transcript unreadable ({exc.__class__.__name__}: {exc})' + (f'; showing last good from {last_at}' if last_at else '')

        # --- Codex adapter result (passed in)
        problem = validate_codex(codex)
        if problem is None and codex['state'] in ('OK', 'STALE'):
            codex_items = [dict(id=f'codex:{m["native_id"]}', seq=m['seq'], at=m['at'], role=m['role'], text=m['text'],
                                phase=m.get('phase')) for m in codex['messages']]
            self._last_good['codex_native'] = (codex_items, checked)
            x_state, x_cov, x_detail = codex['state'], codex['coverage'], codex['detail']
            codex_ident, x_newest = codex['identity'], codex['newest_at']
            writes = {w['node_id']: w for w in codex['relay_writes']}
            reads = {r['node_id']: r for r in codex['relay_reads']}
        else:
            codex_items, last_at = self._last_good.get('codex_native', ([], None))
            if problem:
                x_state, x_cov, x_detail, codex_ident, x_newest = 'ERROR', 'unknown', f'adapter output rejected: {problem}', 'rejected', None
                warnings.append(f'Codex adapter output rejected ({problem}); Codex messages are not updated.')
            else:
                x_state, x_cov, x_detail = codex['state'], codex['coverage'], codex['detail']
                codex_ident, x_newest = codex['identity'], codex['newest_at']
            if last_at:
                x_detail += f'; showing last good from {last_at}'
            writes, reads = {}, {}

        # --- Vault: scoped relay notes and conversation captures
        relay, headerless, out_of_scope = [], 0, 0
        caps = {'claude': {}, 'codex': {}}
        try:
            rows = self._read_vault()
            for rowid, nid, session, kind, ts, status, query in rows:
                t = parse_ts(ts)
                if status != 'active' or not isinstance(query, str) or t is None or t < START_DT:
                    continue
                if kind == 'conversation_turn':
                    who = 'claude' if session == ENDPOINTS['claude'] else (
                        'codex' if isinstance(session, str) and session.startswith('codex-' + ENDPOINTS['codex'][:8]) else None)
                    if who:
                        caps[who].setdefault(norm(query), []).append(nid)
                    continue
                hdr, body = parse_control(query)
                if hdr is None or hdr.get('MARKER') != MARKER:
                    if MARKER in query:
                        headerless += 1
                    continue
                frm, to = endpoints_in(hdr.get('FROM')), endpoints_in(hdr.get('TO'))
                if len(frm) != 1 or not to or frm[0] in to:
                    if 'FROM' in hdr or 'TO' in hdr:
                        out_of_scope += 1
                    else:
                        headerless += 1
                    continue
                relay.append(dict(id=nid, rowid=rowid, at=iso(t), text=query, hdr=hdr, body=body, author=frm[0], dests=to,
                                  reply_to=NODE_TOKEN.findall(hdr.get('REPLY_TO', ''))))
            v_state, v_detail, vault_ok = 'OK', f'{len(relay)} scoped notes', True
            self._last_good['cairn_relay'] = ((relay, caps), checked)
        except (OSError, sqlite3.Error) as exc:
            (relay, caps), last_at = self._last_good.get('cairn_relay', (([], {'claude': {}, 'codex': {}}), None))
            v_state, vault_ok = 'ERROR', False                  # last-good text only; vault-derived evidence -> UNKNOWN
            v_detail = f'vault unreadable ({exc.__class__.__name__}: {exc})' + (f'; showing last good from {last_at}' if last_at else '')
        if headerless or out_of_scope:
            warnings.append(f'{headerless} note(s) mentioning the marker without a matching control header and '
                            f'{out_of_scope} note(s) with out-of-scope FROM/TO are not shown.')

        # --- Codex delivery receipts (peer-watch), read-only
        try:
            pw = json.loads((Path(self.p['peer_watch']) / 'state.json').read_bytes())
        except (OSError, ValueError):
            pw = {}
        pw_ok = isinstance(pw, dict) and pw.get('target') == ENDPOINTS['codex']

        def attestation(nid):
            try:
                a = json.loads((Path(self.p['peer_watch']) / 'consumed' / f'{nid}.json').read_bytes())
            except (OSError, ValueError):
                return None
            ok = (isinstance(a, dict) and a.get('target') == ENDPOINTS['codex'] and a.get('node') == nid
                  and a.get('basis') == 'local_read_thread_attestation' and UUID.match(str(a.get('turn_id', ''))))
            return a if ok else None

        # --- Build messages
        msgs = {'claude_native': [], 'codex_native': [], 'cairn_relay': []}
        for src, items, who in (('claude_native', claude_items, 'claude'), ('codex_native', codex_items, 'codex')):
            for it in items:
                role, speaker, kind = ROLE_MAP[it['role']]
                if it['role'] == 'agent':
                    speaker = SPEAKER[who]
                text, red = self._shipped(it['text'])
                hits = sorted(caps[who].get(norm(it['text']), [])) if kind == 'chat' and vault_ok else []
                evidence = {}
                if kind == 'chat' and not vault_ok:
                    evidence['captured'] = stage('UNKNOWN', ev('vault_unreadable', it['id'], None, 'Cairn vault unreadable on this poll'))
                elif kind == 'chat':
                    evidence['captured'] = (stage('CAPTURED', *[ev('cairn_conversation_turn', h, None, 'exact text captured in Cairn') for h in hits])
                                            if hits else stage('NOT_FOUND'))
                msgs[src].append(dict(
                    id=it['id'], source=src, kind=kind, session=ENDPOINTS[who], role=role, speaker=speaker,
                    authenticated=False, at=iso(parse_ts(it['at'])), order=dict(source=src, seq=it['seq']),
                    phase=it.get('phase'), text=text, text_sha256=sha(text), redacted=red, relay=None,
                    links=dict(cairn_capture=hits, native_write=None, reply_to_messages=[]),
                    evidence=evidence))
        scoped = {n['id'] for n in relay}
        for n in relay:
            nid = n['id']
            text, red = self._shipped(n['text'])
            body, _ = self._shipped(n['body'])
            st = dict(stored=stage('VERIFIED', ev('vault_node', nid, n['at'], f'stored in the Cairn vault (rowid {n["rowid"]})'))
                      if vault_ok else stage('UNKNOWN', ev('vault_unreadable', nid, None, 'Cairn vault unreadable on this poll; last good text shown')))
            q, c = [], []
            for dest in n['dests']:
                if dest == 'claude':
                    if not transcript_ok:
                        q.append(stage('UNKNOWN', ev('transcript_unavailable_or_malformed', nid, None, c_cov)))
                        c.append(stage('UNKNOWN', ev('transcript_unavailable_or_malformed', nid, None, c_cov)))
                        continue
                    hits = delivered.get(nid, [])
                    q.append(stage('UNVERIFIED_TRANSPORT', *[ev('claude_watcher_event', h['id'], h['at'],
                                                                'watcher v1 event entered the Claude session; transport unverified') for h in hits])
                             if hits else stage('UNKNOWN'))
                    r = claude_read(n, paired)
                    c.append(stage('READ_NATIVE', r) if r else stage('UNKNOWN'))
                elif dest == 'codex':
                    m = (pw.get('messages') or {}).get(nid) if pw_ok else None
                    if isinstance(m, dict) and m.get('state') == 'QUEUED' and isinstance(m.get('queue_id'), str) and UUID.match(m['queue_id']):
                        q.append(stage('REPORTED_BY_CODEX_QUEUE', ev('codex_queue_receipt', m['queue_id'], m.get('at'),
                                                                     'Codex queue accepted it (peer-watch receipt, target verified)')))
                    else:
                        q.append(stage('UNKNOWN'))
                    evid, state = [], 'UNKNOWN'
                    if nid in reads:
                        evid.append(ev('codex_native_read', reads[nid]['native_ref'], reads[nid]['at'], 'Codex native rollout shows a read (Codex adapter)'))
                        state = 'READ_NATIVE'
                    a = attestation(nid)
                    if a:
                        evid.append(ev('codex_read_thread_attestation', a['turn_id'], None, 'Codex read it in a native turn (read_thread attestation)'))
                        state = state if state != 'UNKNOWN' else 'CONSUMED_ATTESTED'
                    c.append(stage(state, *evid))
                else:
                    q.append(stage('UNKNOWN', ev('no_local_receipt', nid, None, 'Specs reads through the cloud bridge; no local receipt')))
                    c.append(stage('UNKNOWN', ev('no_local_receipt', nid, None, 'Specs reads through the cloud bridge; no local receipt')))
            for name, parts in (('queued', q), ('consumed', c)):
                states = {p['state'] for p in parts}
                st[name] = stage(states.pop() if len(states) == 1 else 'UNKNOWN', *[e for p in parts for e in p['evidence']])
            replies = [o for o in relay if nid in o['reply_to'] and o['author'] in n['dests'] and o['id'] != nid]
            if not vault_ok:
                st['replied'] = stage('UNKNOWN', ev('vault_unreadable', nid, None, 'replies cannot be checked while the vault is unreadable'))
            elif replies:
                st['replied'] = stage('LINKED', *[ev('reply_to_link', o['id'], o['at'], f'reply {o["id"]} names this note in REPLY_TO (attribution only)') for o in replies])
            elif n['hdr'].get('RETURN_REQUIRED', '').upper().startswith('NO'):
                st['replied'] = stage('NONE_EXPECTED', ev('return_required', nid, None, 'RETURN_REQUIRED: NO'))
            else:
                st['replied'] = stage('NONE')
            st['verified'] = stage('NOT_EVALUATED')
            native_write = None
            if n['author'] == 'claude' and transcript_ok:
                native_write = claude_written(n, paired)
            elif n['author'] == 'codex' and nid in writes:
                native_write = writes[nid]['native_ref']
            hdr = n['hdr']
            msgs['cairn_relay'].append(dict(
                id=f'cairn:{nid}', source='cairn_relay', kind='relay_note', session=ENDPOINTS[n['author']],
                role='coordinator' if n['author'] == 'specs' else 'agent', speaker=SPEAKER[n['author']],
                authenticated=False, at=n['at'], order=dict(source='cairn_relay', seq=n['rowid']), phase=None,
                text=text, text_sha256=sha(text), redacted=red,
                relay=dict(node_id=nid, rowid=n['rowid'], from_label=hdr.get('FROM', ''), to_label=hdr.get('TO', ''),
                           reply_to=n['reply_to'], status=hdr.get('STATUS', ''), notify=hdr.get('NOTIFY', ''),
                           return_required=hdr.get('RETURN_REQUIRED', ''), body=body),
                links=dict(cairn_capture=[], native_write=native_write,
                           reply_to_messages=[f'cairn:{r}' for r in n['reply_to'] if r in scoped]),
                evidence=st))

        for lst in msgs.values():
            lst.sort(key=lambda m: m['order']['seq'])
        merged = list(heapq.merge(*msgs.values(), key=lambda m: (parse_ts(m['at']), RANK[m['source']], m['order']['seq'])))
        for m in merged:
            m['digest'] = sha(canonical(m))

        newest = lambda src: max((m['at'] for m in msgs[src]), default=None)   # noqa: E731
        sources = [
            dict(source='claude_native', state=c_state, detail=c_detail, coverage=c_cov, checked_at=checked, newest_at=newest('claude_native')),
            dict(source='codex_native', state=x_state, detail=x_detail, coverage=x_cov, checked_at=checked, newest_at=x_newest),
            dict(source='cairn_relay', state=v_state, detail=v_detail, coverage='scoped_relay', checked_at=checked, newest_at=newest('cairn_relay')),
            dict(source='specs_relay', state=v_state, detail=f'{sum(1 for n in relay if n["author"] == "specs")} Specs notes',
                 coverage=SPECS_COVERAGE, checked_at=checked,
                 newest_at=max((n['at'] for n in relay if n['author'] == 'specs'), default=None)),
        ]
        warnings += [CLAUDE_GAP_NOTE, 'Claude watcher is v1: Claude-side queued shows UNVERIFIED_TRANSPORT until the owner approves v2.',
                     'captured NOT_FOUND means no exact-text Cairn capture was found; it does not mean the message is missing.']
        scope = dict(marker=MARKER, start=START, endpoints=dict(ENDPOINTS))
        epoch = sha(canonical([SCHEMA, scope, claude_ident, str(Path(self.p['vault'])), codex_ident]))
        revision = sha(canonical([epoch, [[m['id'], m['digest']] for m in merged],
                                  [[s['source'], s['state'], s['coverage'], s['detail']] for s in sources], warnings]))
        return dict(schema=SCHEMA, read_only=True, scope=scope, epoch=epoch, revision=revision, generated_at=checked,
                    sources=sources, messages=merged, warnings=warnings)


def unavailable_codex(reason='Codex adapter not supplied to this run'):
    now = iso(datetime.now(timezone.utc))
    return dict(source='codex_native', state='UNAVAILABLE', detail=reason, identity='none', checked_at=now,
                newest_at=None, coverage='unknown', messages=[], relay_writes=[], relay_reads=[])


def main(argv):
    """Usage: ade_feed.py <out.json> [codex_adapter_result.json]  (one read-only poll)."""
    if len(argv) not in (2, 3):
        print(main.__doc__)
        return 2
    codex = json.loads(Path(argv[2]).read_text(encoding='utf-8')) if len(argv) == 3 else unavailable_codex()
    feed = FeedReader().poll(codex)
    out = Path(argv[1])
    out.write_text(json.dumps(feed, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(dict(out=str(out), sha256=sha(out.read_bytes()), messages=len(feed['messages']),
                          sources={s['source']: s['state'] for s in feed['sources']}, revision=feed['revision'][:12])))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
