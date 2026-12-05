"""Bounded, read-only continuity notes with an explicit parsed-header scope.

No schema migration, inference call, visit, delivery write or send operation.
The caller supplies a dedicated SQLite connection (never the shared writer).
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import base64
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from .daily_reader import session_labels
from . import owner_actions

MARKER = 'CAIRN-SPECREF-20261001-6744'
CONTINUITY = 'Cairn · Continuity'
SEAT = re.compile(r'^(Codex|Claude) ([0-9]{1,4}) \(([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:, [^\r\n()]{1,120})?\)$')
TARGET = '00000000-0000-4000-9000-000000000003'
SESSIONS = ('codex-'+TARGET, '00000000-0000-4000-9000-000000000005',
            '00000000-0000-4000-9000-000000000007')
KINDS = ('decision', 'open_item', 'idea', 'warning', 'insight', 'resolved', 'question', 'procedure')
MAX_ROWS = 4000
MAX_TEXT = 16 * 1024 * 1024
PAGE_SIZE = 100
MAX_VM_STEPS = 8_000_000
# Allow scheduler/GIL contention from other Garden handlers; VM work stays capped.
READ_WALL_SECONDS = 3.0
NODE = re.compile(r'(?:cloud-)?[0-9a-f]{12,64}\Z')
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')
WAKE = re.compile(r'^Owner-requested Cairn peer notification for this exact chat\. Node: ((?:cloud-)?[0-9a-f]{12,64})\.')


def channel_family(row):
    """Recorded connection family, not a verified person/chat or permission.

    Ignore FROM, model names, account names and tags. Shared MCP connections
    still require an exact reported participant claim in the display layer.
    """
    session = row.get('session') or ''
    bridge = session.startswith('mcp-cairn-cloud-bridge-')
    if row.get('agent_id') == 'cairn-cloud-bridge':
        return 'specs_bridge' if bridge else 'other'
    if bridge:
        return 'other'  # bridge origin requires both recorded signals
    for prefix, family in (('mcp-codex-mcp-client-', 'codex'),
                           ('mcp-local-agent-mode-cairn-', 'claude')):
        suffix = session.removeprefix(prefix)
        if suffix != session:
            try:
                if date.fromisoformat(suffix).isoformat() == suffix:
                    return family
            except ValueError:
                pass
    return 'other'


class BudgetExceeded(ValueError):
    pass


@contextmanager
def read_connection(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=.15)
    started = time.monotonic()
    steps = 0
    def bounded():
        nonlocal steps
        steps += 1000
        return steps > MAX_VM_STEPS or time.monotonic()-started > READ_WALL_SECONDS
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.set_progress_handler(bounded, 1000)
        conn.execute('BEGIN')
        yield conn
    finally:
        conn.close()


def envelope(text):
    # Cloud banner is stored provenance, never an authenticated role.
    text=text.replace('\r\n','\n').replace('\r','\n')
    if text.startswith('[Cloud contribution via Cairn connection;'):
        text = text.partition('\n')[2]
    if not text.startswith('PROTOCOL: CAIRN_RELAY_V0_6\n'):
        return {}
    head, sep, _ = text.partition('---END_CONTROL---')
    if not sep or len(head) > 4000:
        return {}
    fields = {}
    for line in head.splitlines():
        key, colon, value = line.partition(':')
        if colon:
            if key in fields:
                return {}
            fields[key] = value.strip()
    return fields if fields.get('MARKER') == MARKER else {}


def continuity_envelope(text):
    """Parse only an exact leading short header, never a quote in the body."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if not text.startswith('WORK: '+CONTINUITY+'\n'):
        return {}
    head, sep, _ = text.partition('\n---\n')
    if not sep or len(head) > 4000:
        return {}
    fields = {}
    for line in head.splitlines():
        name, colon, value = line.partition(':')
        if not colon or not name or name in fields:
            return {}
        fields[name] = value.strip()
    return fields if fields.get('WORK') == CONTINUITY else {}


def coordination_row(row):
    tags = owner_actions._tags(row)
    fields = continuity_envelope(row['text'])
    return (tags is not None and not owner_actions.derived(row, tags)
            and row.get('agent_id') != 'cairn-cloud-bridge'
            and not (row.get('session') or '').startswith('mcp-cairn-cloud-bridge-')
            and bool(fields) and not fields.get('FROM', '').startswith('Specs'))


def reported_seat(fields, family):
    claim = fields.get('FROM', '')
    if claim.endswith(', Claude seat') and claim.startswith('Claude '):
        claim = claim.removesuffix(', Claude seat')
    match = SEAT.fullmatch(claim)
    if not match:
        match = re.fullmatch(r'(Codex|Claude) ?([0-9]{1,4}) ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})', claim)
    if not match:
        return None
    role, part, native_id = match.groups()
    return {'role': role.lower(), 'part': part, 'native_id': native_id,
            'label': role+' '+part, 'channel_family': family,
            'status': 'compatible' if family == role.lower() else
                      'mismatch' if family in ('codex', 'claude') else 'unverified'}


def canonical(text):
    return ' '.join(text.split())


def turn_body(row):
    """Undo only MicroNode's recorded episodic prefix, then keep the longest field.

    Short-turn episodic text can be capped at 500 while output_preview is longer.
    Long turns instead live in episodic_text. Never use a capped query as an echo.
    """
    episodic=row['episodic_text'] or ''
    actor='user' if row['speaker']=='user' else row['model'] or 'agent'
    if actor=='unknown':actor='agent'
    prefix=actor+' said: '
    if episodic.startswith(prefix):episodic=episodic[len(prefix):]
    return max((episodic,row['output_preview'] or '',row['query'] or ''),key=len)


def cursor_decode(token, day, scope=MARKER):
    try:
        if not isinstance(token, str) or len(token) > 512:
            raise ValueError()
        c = json.loads(base64.urlsafe_b64decode(token.encode()+b'='*(-len(token)%4)))
        if not isinstance(c,dict) or set(c) not in ({'v','s','day','key'}, {'v','s','day','key','scope'}) or type(c['v']) is not int or c['v'] != 1 or c['day'] != day or c.get('scope', MARKER) != scope:
            raise ValueError()
        k = c['key']
        if type(c['s']) is not int or not 0 <= c['s'] <= 2**63-1 or not isinstance(k,list) or len(k)!=3:
            raise ValueError()
        if type(k[0]) is not int or k[0] not in (0,1) or type(k[2]) is not int or not 0<k[2]<=c['s']:
            raise ValueError()
        if type(k[1]) not in (int,float) or not 0<=k[1]<=5373484.5 or not math.isfinite(k[1]):
            raise ValueError()
        return c
    except (ValueError,TypeError,KeyError,UnicodeError):
        raise ValueError('Invalid transcript cursor') from None


class ReadView:
    def __init__(self, conn): self.conn=conn
    def hidden_ids(self):
        tables={r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        hidden=set()
        if 'archived' in tables:
            hidden.update(r[0] for r in self.conn.execute('SELECT node_id FROM archived'))
        if 'snoozed' in tables:
            now=datetime.now(timezone.utc).isoformat()
            hidden.update(r[0] for r in self.conn.execute('SELECT node_id FROM snoozed WHERE until>?',(now,)))
        return hidden


def transcript(conn, day, cursor=None, evidence=None, scope=CONTINUITY):
    """Latest page, ordered chronologically; next_cursor walks toward earlier rows.

    Invalid times form a separate final group. Snapshot max-rowid persists across
    pages. Queries have a hard result/byte cap; read_connection adds VM/time caps.
    An exceeded budget fails visibly, never masquerading as a complete page.
    """
    if scope not in (MARKER, CONTINUITY):
        raise ValueError('Unknown transcript scope')
    continuity = scope == CONTINUITY
    parse = continuity_envelope if continuity else envelope
    if not isinstance(day,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',day):
        raise ValueError('Invalid UTC day')
    selected_day=date.fromisoformat(day)
    if selected_day==date.max:raise ValueError('UTC day has no next boundary')
    start=selected_day.isoformat()
    end=(selected_day+timedelta(days=1)).isoformat()
    cur=cursor_decode(cursor,day,scope) if cursor is not None else None
    snapshot=cur['s'] if cur else conn.execute('SELECT COALESCE(MAX(rowid),0) FROM nodes').fetchone()[0]
    view=ReadView(conn);hidden=view.hidden_ids()
    # The maximum output length is examined before any full bodies are returned.
    body="COALESCE(query,'')||COALESCE(episodic_text,'')||COALESCE(output_preview,'')"
    where=("rowid<=? AND status='active' AND (julianday(timestamp) IS NULL OR "
           "(julianday(timestamp)>=julianday(?) AND julianday(timestamp)<julianday(?))) AND "
           "((kind='conversation_turn' AND (session IN ("+','.join('?'*len(SESSIONS))+
           ") OR instr("+body+",?)>0)) OR (kind IN ("+','.join('?'*len(KINDS))+
           ") AND instr("+body+",?)>0))")
    args=[snapshot,start,end,*SESSIONS,MARKER,*KINDS,MARKER]
    if continuity:
        # SQL bounds the day's candidate note bodies. Only the parsed leading
        # header below admits records; substring matches never define scope.
        where=("rowid<=? AND status='active' AND (julianday(timestamp) IS NULL OR "
               "(julianday(timestamp)>=julianday(?) AND julianday(timestamp)<julianday(?))) "
               "AND kind IN ("+','.join('?'*len(KINDS))+")")
        args=[snapshot,start,end,*KINDS]
    columns='rowid AS storage_row,id,kind,session,model,speaker,timestamp,tags,agent_id,agent_role'
    sql='SELECT '+columns+',julianday(timestamp) AS jd,length(CAST('+body+' AS BLOB)) AS body_bytes FROM nodes WHERE '+where+' LIMIT ?'
    rows=[dict(r) for r in conn.execute(sql,(*args,MAX_ROWS+1))]
    if len(rows)>MAX_ROWS or sum(r['body_bytes'] or 0 for r in rows)>MAX_TEXT:
        raise BudgetExceeded('Transcript scope exceeds the bounded reader budget')
    for r in rows:
        for field in ('id','kind','session','model','speaker','timestamp','tags','agent_id','agent_role'):
            if r[field] is not None and not isinstance(r[field],str):
                raise ValueError('Non-text source metadata')
    rows=[r for r in rows if r['id'] not in hidden]
    by_id={r['id']:r for r in rows}
    for off in range(0,len(rows),300):
        chunk=rows[off:off+300]
        for r in conn.execute('SELECT id,kind,speaker,model,query,episodic_text,output_preview FROM nodes WHERE id IN ('+','.join('?'*len(chunk))+')',[r['id'] for r in chunk]):
            if any(r[field] is not None and not isinstance(r[field],str) for field in ('query','episodic_text','output_preview')):
                raise ValueError('Non-text source body')
            by_id[r['id']]['text']=turn_body(r) if r['kind']=='conversation_turn' else r['query'] or r['episodic_text'] or ''
    if continuity:
        rows=[r for r in rows if coordination_row(r)]
    labels=session_labels(view,rows)
    originals={r['id']:r for r in rows}
    relays={r['id']:r for r in rows if r['kind']!='conversation_turn' and parse(r['text'])}
    hashes={}
    for r in relays.values():
        hashes.setdefault(hashlib.sha256(canonical(r['text']).encode()).hexdigest(),[]).append(r)
    collapsed=set()
    for r in rows:
        if r['kind']!='conversation_turn':continue
        match=WAKE.match(r['text'])
        target=relays.get(match[1]) if match else None
        reason='wake instruction captured'
        if target is None:
            choices=hashes.get(hashlib.sha256(canonical(r['text']).encode()).hexdigest(),[])
            if len(choices)==1 and canonical(choices[0]['text'])==canonical(r['text']):
                target=choices[0];reason='complete-content echo'
        if target is not None:
            target.setdefault('linked_originals',[]).append({'id':r['id'],'timestamp':r['timestamp'],'text':r['text'],'reason':reason})
            collapsed.add(r['id'])
    replies={}
    for r in rows:
        fields=parse(r['text']);r['fields']=fields
        if fields.get('REPLY_TO') in originals:replies.setdefault(fields['REPLY_TO'],[]).append(r['id'])
        meta=labels.get(r['session'],{})
        role=fields.get('FROM') or r['speaker'] or r['model'] or 'Unspecified'
        if r['kind']=='conversation_turn':
            role=('Owner (recorded speaker)' if r['speaker']=='user' else
                  meta.get('origin','Source unknown')+' · '+(r['model'] or 'unspecified model')+' (recorded label)')
        r['identity']={'channel_family':channel_family(r),
            'reported_role':fields.get('FROM') or r['speaker'] or r['model'] or 'Unspecified',
            'display_role':role,
            'recorded_account':meta.get('account') if meta.get('account_locked')==1 else 'shared tool session',
            'verification':('cloud bridge: caller unverified' if r.get('agent_id')=='cairn-cloud-bridge' or (r['session'] or '').startswith('mcp-cairn-cloud-bridge-') else
                            'captured turn; recorded provenance' if r['kind']=='conversation_turn' else 'local MCP note; reported role' if (r['session'] or '').startswith('mcp-') else 'unverified source'),
            'raw_metadata':meta}
        if continuity:
            r['identity']['reported_seat']=reported_seat(fields, channel_family(r))
    def key(r):return (0 if r['jd'] is None else 1,r['jd'] or 0,r['storage_row'])
    selected=sorted((r for r in rows if r['id'] not in collapsed and (not cur or key(r)<tuple(cur['key']))),key=key,reverse=True)
    more=len(selected)>PAGE_SIZE; page=selected[:PAGE_SIZE]
    next_cursor=None
    if more:
        raw={'v':1,'s':snapshot,'day':day,'key':key(page[-1]),'scope':scope}
        next_cursor=base64.urlsafe_b64encode(json.dumps(raw,separators=(',',':')).encode()).decode().rstrip('=')
    for r in page:
        later=next((q for q in page if q['storage_row']<r['storage_row'] and r['jd'] is not None and q['jd'] is not None and (q['jd']-r['jd'])*86400>600),None)
        r['arrived_later']=({'stored_row':r['storage_row'],'earlier_stored_row':later['storage_row'],'timestamp':r['timestamp'],'later_timestamp':later['timestamp']} if later else None)
        r['work']={'reply_ids':replies.get(r['id'],[]),'reported_status':r['fields'].get('STATUS'),'reported_work':r['fields'].get('WORK')}
        r['delivery']=evidence.delivery(r['id']) if evidence else []
        for original in r.get('linked_originals',[]):
            if original['reason']=='wake instruction captured':r['delivery'].append({'label':'wake instruction captured','at':original['timestamp'],'source':original['id']})
    # Canonical owner-action lifecycle, independent of transcript message kinds.
    cards=owner_actions.load(view)
    pins=[c for c in cards if c['marker']==scope and c['state']=='open' and any(r['node'] not in hidden and not r['acknowledged'] for r in c['current'])]
    pins=[{**c,'current':[r for r in c['current'] if r['node'] not in hidden and not r['acknowledged']]} for c in pins]
    now=datetime.now(timezone.utc).isoformat()
    roster = []
    if continuity:
        for r in rows:
            seat=r['identity'].get('reported_seat')
            if seat and seat not in roster:
                roster.append(seat)
    return {'schema':'cairn-project-transcript/1','marker':scope,'day':day,'snapshot':snapshot,
            'messages':sorted(page,key=lambda r:(r['jd'] is None,r['jd'] or 0,r['storage_row'])),'next_cursor':next_cursor,'pins':pins[:3],
            'pin_count':len(pins),'updated_at':now,'poll_seconds':30,
            'watchers':({'codex':{'state':'unknown'},'claude':{'state':'unknown'}} if continuity else
                        evidence.health() if evidence else {'codex':{'state':'unknown'},'claude':{'state':'unknown'},'specs':{'state':'unknown'}}),
            'roster':roster,
            'coverage':('Coordination notes with a leading Cairn · Continuity header, not full native chats. '
                        'Captured turns are excluded; Codex capture coverage is incomplete while its fix is held. '
                        'Seats are reported by the notes and compared with recorded connection families, not authenticated. '
                        'Roster covers the selected UTC day; connection health is unknown.' if continuity else
                        'Vault records for explicit participant sessions plus marker-bearing records; not a complete native Specs chat.'),
            'query_plan':[list(r) for r in conn.execute('EXPLAIN QUERY PLAN '+sql,(*args,MAX_ROWS+1))]}
