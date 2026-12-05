"""Closed M2B admission extensions; no grants, discovery-based selection or writes."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import threading

import claude_operator as operator
import claude_target62 as target
import native_snapshot
import live_prefix
from claude_capture_receipt import CONTRACT, PINS, Reader
from everyday_consistency import encoded
from workspace_policy import POLICY as FEATURES

SCHEMA = 'ade-everyday-setup/2'
QUESTION = 'ade-everyday-setup-question/2'
MEMBER = {'kind','label','native_id','transcript_session','transcript',
          'app_profile','cwd','inbox','account','stable_id'}
PROTECTED = {'Codex344','Claude0','Claude900','Claude901','Claude902','Claude903'}
EXTERNAL = {'claude_hook':'turn_hook.py','claude_capture':'capture.py',
            'writer':'vault.py','redactor':'redact.py'}
MODULES = {'preview/'+name+'.py' for name in ('m2b_admission','live_prefix','claude_operator',
    'claude_capture_receipt','claude_watch','claude_watch_windows','claude_watch_io',
    'claude_compaction','workspace_policy','message_request_v2',
    'platform_api','platform_windows','platform_process_windows','platform_posix')}


def need(ok, message):
    if not ok: raise ValueError(message)


def policy(legacy):
    return {**legacy,'text_only':False,'fifo':FEATURES['fifo']}


def absolute(value):
    return isinstance(value,str) and Path(value).is_absolute() and '..' not in Path(value).parts


def source(value):
    need(type(value) is dict and set(value)=={'identity','bytes','sha256'}
         and type(value['identity']) is list and len(value['identity'])==2
         and all(type(n) is int and n>=0 for n in value['identity'])
         and value['identity'][1]>0 and type(value['bytes']) is int
         and 0<value['bytes']<=native_snapshot.MAX_BYTES
         and isinstance(value['sha256'],str) and len(value['sha256'])==64
         and all(c in '0123456789abcdef' for c in value['sha256']),
         'The operator source prefix is incomplete.')


def validate(value):
    """Pure structural validation; exact source identity is checked separately."""
    need(encoded(value['workspace_features'])==encoded(FEATURES),'Unsupported workspace policy.')
    need(MODULES <= value['package'].keys(),'The M2B package inventory is incomplete.')
    d=value['operator']
    need(type(d) is dict and set(d)=={'binding','roots','projects','protected','source'},
         'The operator descriptor is incomplete.')
    b=d['binding']
    need(type(b) is dict and set(b)==MEMBER
         and all(isinstance(v,str) and 0<len(v)<=32768 for v in b.values()),
         'The operator descriptor is incomplete.')
    need(b['kind']==operator.KIND and b['label']==operator.LABEL
         and target.NATIVE.fullmatch(b['native_id'])
         and re.fullmatch(target.UUID,b['transcript_session'])
         and target.PROFILE.fullmatch(b['app_profile'])
         and b['stable_id']==b['app_profile'].split('/')[0], 'The fixed operator identity changed.')
    need(type(d['roots']) is list and 1<=len(d['roots'])<=8
         and all(absolute(p) for p in [*d['roots'],d['projects'],b['transcript'],b['cwd'],b['inbox']])
         and len(set(d['roots']))==len(d['roots']),
         'The operator needs exact source paths.')
    need(Path(b['transcript']).is_relative_to(Path(d['projects']))
         and Path(b['transcript']).name==b['transcript_session']+'.jsonl'
         and Path(b['inbox'])==Path(value['data_root'])/'messaging-state/claude-inbox',
         'The operator source or inbox path changed.')
    protected=d['protected']
    need(type(protected) is dict and set(protected)==PROTECTED,'The protected seat inventory is incomplete.')
    ids=[]
    for label,pair in protected.items():
        fields={'native_id'} if label=='Codex344' else {'native_id','transcript_session'}
        need(type(pair) is dict and set(pair)==fields and all(isinstance(i,str) and
             re.fullmatch(target.UUID,i.removeprefix('local_')) for i in pair.values()),
             'A protected seat identity is invalid.')
        need((not pair['native_id'].startswith('local_')) if label=='Codex344' else
             bool(target.NATIVE.fullmatch(pair['native_id'])), 'A protected seat has the wrong provider.')
        ids.extend(i.removeprefix('local_') for i in pair.values())
    need(len(ids)==len(set(ids)),'Protected seat identities overlap.')
    reviewer=value['reviewer']['binding']; codex=value['recipient']
    ids.extend([codex['native_id'],reviewer['native_id'].removeprefix('local_'),reviewer['transcript_session']])
    need(not {b['native_id'].removeprefix('local_'),b['transcript_session']} & set(ids)
         and native_snapshot.native_local_path(b['transcript']) not in
         (native_snapshot.native_local_path(reviewer['transcript']),native_snapshot.native_local_path(codex['transcript'])),
         'The operator overlaps a protected or approving chat.')
    source(d['source'])
    root=Path(value['external']['writer']['path']).parent.parent
    for name,filename in EXTERNAL.items():
        need(value['external'][name]=={'path':str(root/'cairn'/filename),'sha256':PINS[filename]},
             'The Claude capture source contract changed.')
    Reader(capture_config(value))


def capture_config(value):
    return {'contract':CONTRACT,'source_root':str(Path(value['external']['writer']['path']).parent.parent),
            'pins':dict(PINS),'account':value['operator']['binding']['account']}


def paths(value):
    d=value['operator']; b=d['binding']
    return [*d['roots'],d['projects'],b['transcript'],b['cwd'],b['inbox']]


class OperatorSource:
    """Remember only prefix hashes/identity. No private transcript is retained.

    The approved prefix survives restart; within a process each successful
    check advances the high-water prefix. Concurrent guards serialize reads.
    """
    def __init__(self,value):
        self.value=value; self.seen=dict(value['operator']['source'])
        self.lock=threading.RLock()

    def snapshot(self,path,root):
        snap=live_prefix.read(path,root); before=self.seen
        need(list(snap.stamp[:2])==before['identity'] and len(snap.raw)>=before['bytes']
             and snap.raw[:before['bytes']].endswith(b'\n')
             and hashlib.sha256(snap.raw[:before['bytes']]).hexdigest()==before['sha256'],
             'The operator transcript was replaced, shrank or changed.')
        return snap

    def recheck(self):
        active=live_prefix._current.get()
        with self.lock:
            return live_prefix.run(active.owner if active else self,self._recheck)

    def _recheck(self):
        cycle=live_prefix.current()
        if self in cycle.memo:return cycle.memo[self]
        from everyday_admission import ro
        v=self.value; d=v['operator']; b=d['binding']
        with self.lock:
            records=target.all_records([Path(p) for p in d['roots']])
            protected=[]
            for label,pair in d['protected'].items():
                protected.extend(pair.values())
                if label=='Codex344':
                    with closing(ro(Path(v['recipient']['profile'])/'state_5.sqlite')) as db:
                        row=db.execute('SELECT name FROM threads WHERE id=?',(pair['native_id'],)).fetchone()
                    need(row is not None and row[0]=='II Cairn Bug Repair Codex 344',
                         'The protected Codex inventory changed.')
                else:
                    _,_,meta=target.one_record(pair['native_id'],records)
                    need(meta.get('cliSessionId')==pair['transcript_session']
                         and target.series_number(meta.get('title'),'Claude')==('II Cairn Bug Repair',int(label[6:])),
                         'The protected Claude inventory changed.')
            protected.extend([v['recipient']['native_id'],v['reviewer']['binding']['native_id'],
                              v['reviewer']['binding']['transcript_session']])
            proof=operator.inspect(b,records,vault=Path(v['vault']['path']),registry=Path(v['vault']['registry']),
                projects=d['projects'],data_root=v['data_root'],protected_ids=protected,
                reader=self.snapshot,checker=live_prefix.recheck)
            staged={**self.seen,'bytes':proof['transcript_bytes'],'sha256':proof['transcript_sha256']}
            cycle.commits.append(lambda:setattr(self,'seen',staged))
            cycle.memo[self]=proof
            return proof


def question(plan):
    b=plan['operator']
    need(set(b)=={'native_id','transcript_session','account'}
         and target.NATIVE.fullmatch(b['native_id'])
         and re.fullmatch(target.UUID,b['transcript_session'])
         and isinstance(b['account'],str) and b['account'], 'Invalid operator question binding.')
    return ('Approve this Everyday ADE setup once for these fixed chats?\n'
        'Codex: '+plan['recipient']+'; account: '+plan['account']+'.\n'
        'Claude Operator: '+b['native_id']+'; transcript session: '+b['transcript_session']+'; account: '+b['account']+'.\n'
        'Allow messages to either or both selected recipients in rooms I create here. Rooms organize this workspace; '
        'they share these native chats and do not isolate their context. One unresolved delivery per recipient; unknown delivery is never resent.\n'
        'On my next send to both, include the other assistant\'s eligible completed reply from this room as untrusted quoted context, '
        'up to 8192 UTF-8 bytes per quote, shortened further to fit transport limits. Save the exact selected context and provenance; '
        'retries reuse it. No assistant-triggered sends. Quotes increase storage and provider input usage.\n'
        'Allow up to 4 PNG/JPEG/WebP pictures, 5 MiB each and 10 MiB per message, within a 100 MiB local attachment cap, '
        'shared as verified file references. Pictures you send are opened by the assistant you pick and go to its model provider, '
        'like your text; ADE keeps the image files only on this PC. Cairn stores text, quoted context and image metadata, not image bytes.\n'
        'Unsent picture drafts (up to 20 MiB across 128 room records) are also kept in your browser on this PC, '
        'separate from ADE attachment storage. To clear an editable draft, erase its text and use Remove picture for each picture. '
        'A confirmed save clears that browser draft; an uncertain request stays retained until its result is resolved. '
        'There is no automatic eviction of drafts or saved history.\n'
        'Approve the pinned config adoption: packaged reader relocation, fixed Claude member and capture binding, and rooms/images policy. '
        'Preserve existing records and add the immutable versioned request table.\n'
        'Claude uses the separately armed one-shot helper and must re-arm after replying; readiness does not prove delivery. '
        'Same-session validated compaction is allowed; the retained transcript is bounded at 32 MiB and 100000 rows.\n'
        'Effects begin only after Review Start and explicit Start confirmation. Stop drains local work; stopping the dashboard server ends ADE. '
        'Closing a tab does not. History is retained. No automatic restart. Changed setup requires new approval.\n'
        'Exact setup SHA256 '+plan['setup_sha256']+'.\n'
        'This question expires at Unix time '+str(plan['expires_unix'])+'.\nApprove this setup?')
