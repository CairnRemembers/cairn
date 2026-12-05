"""Read-only equivalence to one reviewed Claude hook/writer representation.

No writer import, migration, capture, native send or provenance authentication.
Setup must supply this Reader explicitly; a config flag cannot enable it.
"""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from platform_api import pinned_file

CONTRACT = 'claude-turn-hook-representation/1'
# An arbitrary new hash is not evidence that this decoder remains compatible.
PINS = {
    'turn_hook.py': 'a642917e20651b226ab9362d37d9885988b008169fae0ebe05de6670350f616c',
    'capture.py': '4623d2233b3104811d6b5f366a0435b8c518082561e5874390a9af663998b9d1',
    'vault.py': 'a79dd8a4473fcc1afd1a7a15b8213f487c8e26bb4b7f3f6c69fb59ab52affb01',
    'redact.py': 'd414153d969a4b9863dd4d231537d13d52bc3566c7b4664c5643ce928ee737b8',
}
UUID = re.compile('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
LIMITS = dict(meaning='pinned_redacted_representation_equivalence',
              raw_source_equality=False, provenance_authenticated=False,
              completeness=None, write_authority=False)


class Held(ValueError):
    pass


def need(ok, reason):
    if not ok:raise Held(reason)


def result(state, reason, **kw):
    return dict(LIMITS, state=state, reason=reason, **kw)


def iso(value):
    need(isinstance(value,str) and 0<len(value)<=64,'SOURCE_TIME_UNSUPPORTED')
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _joined(content, *, hook):
    need(isinstance(content,list),'SOURCE_CONTENT_UNSUPPORTED')
    blocks=[b.get('text','') for b in content if isinstance(b,dict) and b.get('type')=='text']
    need(all(isinstance(t,str) for t in blocks),'SOURCE_CONTENT_UNSUPPORTED')
    # The display parser includes empty blocks; the hook omits them. Neither
    # join is interchangeable with the other, nor with trimmed source text.
    return '\n'.join(t for t in blocks if t or not hook)


@contextmanager
def native_source(binding, value, key, reader):
    """Bind a final observation to its exact current native row, then recheck.

    The reconciler owns invocation/reply association. This reader does not turn
    a text match or lease into delivery evidence.
    """
    need(value.get('type')=='reply' and value.get('end_turn') is True,'FINAL_REPLY_REQUIRED')
    need(isinstance(key,str) and re.fullmatch('0|[1-9][0-9]{0,9}',key),'SOURCE_OFFSET_INVALID')
    need(isinstance(reader,str) and len(reader.encode())<=65536,'SOURCE_READER_REQUIRED')
    state=json.loads(reader);offset=int(key)
    expected=state.get('identity');end=state.get('offset')
    need(isinstance(expected,list) and len(expected)==2 and all(type(n) is int for n in expected)
         and type(end) is int and 0<=offset<end<=32<<20
         and state.get('validated') is True,'SOURCE_READER_INVALID')
    observed=state.get('source_size_observed')
    need(type(observed) is int and end<=observed<=32<<20,'SOURCE_READER_INVALID')
    digest=value.get('native_row_sha256')
    need(isinstance(digest,str) and re.fullmatch('[0-9a-f]{64}',digest),'SOURCE_ROW_DIGEST_REQUIRED')
    with pinned_file(binding['transcript'],shared_write=True) as stream:
        info=os.fstat(stream.fileno())
        need([info.st_dev,info.st_ino]==expected and observed<=info.st_size<=32<<20,'SOURCE_CHANGED')
        if offset:
            stream.seek(offset-1);need(stream.read(1)==b'\n','SOURCE_OFFSET_INVALID')
        stream.seek(offset);raw=stream.readline(32769)
        need(len(raw)<=32768 and raw.endswith(b'\n') and offset+len(raw)<=end,'SOURCE_ROW_INVALID')
        need(hashlib.sha256(raw).hexdigest()==digest,'SOURCE_ROW_CHANGED')
        obj=json.loads(raw);msg=obj.get('message') or {}
        need(obj.get('sessionId')==binding['transcript_session'] and obj.get('type')=='assistant'
             and not obj.get('isSidechain') and msg.get('role')=='assistant'
             and msg.get('stop_reason')=='end_turn','SOURCE_IDENTITY_CHANGED')
        uid=obj.get('uuid');model=msg.get('model')
        need(isinstance(uid,str) and UUID.fullmatch(uid),'SOURCE_UUID_INVALID')
        # Unknown native models may be replaced by capture.write_turn's process
        # environment. Never infer that historical environment from this process.
        need(isinstance(model,str) and model not in ('','unknown') and len(model)<=160,
             'SOURCE_MODEL_UNPROVED')
        text=_joined(msg.get('content'),hook=True)
        need(text.strip() and _joined(msg.get('content'),hook=False).strip()==value.get('text')
             and obj.get('timestamp')==value.get('timestamp'),'SOURCE_OBSERVATION_CHANGED')
        source={'uuid':uid,'session':binding['transcript_session'],'model':model,
                'timestamp':iso(obj.get('timestamp')),'text':text}
        yield source
        stream.seek(offset)
        need(stream.read(len(raw))==raw and os.fstat(stream.fileno()).st_size>=observed,'SOURCE_CHANGED')


def representation(text, model, scrub):
    """Capture slices BEFORE scrubbing; the writer scrubs each independently."""
    query=scrub(text[:2000]);preview=scrub(text[:8000])
    full=scrub(text) if len(text)>8000 else None
    actor=model if model not in ('unknown',None,'') else 'agent'
    return query,preview,actor+' said: '+(full if full else (preview or query or '')[:500])


def authorizer(action, arg1, arg2, database, source):
    allowed=(sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,sqlite3.SQLITE_TRANSACTION)
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


class Reader:
    """Construct only from the trusted Setup/Bindings capture contract.

    Construction writes nothing. All four external pins are checked on every
    audit and held against replacement until it finishes. Only redact.py runs.
    """
    def __init__(self, config):
        need(isinstance(config,dict) and set(config)=={'contract','source_root','pins','account'},
             'CAPTURE_CONTRACT_INVALID')
        need(config['contract']==CONTRACT and config['pins']==PINS,'CAPTURE_CONTRACT_UNSUPPORTED')
        need(isinstance(config['account'],str) and 0<len(config['account'])<=160,'CAPTURE_ACCOUNT_INVALID')
        root=Path(config['source_root'])
        need(root.is_absolute(),'CAPTURE_ROOT_INVALID')
        self.root,self.account=root,config['account']
        self._scrub=None

    @contextmanager
    def pinned(self):
        need(os.environ.get('CAIRN_NO_REDACT')!='1','CAPTURE_REDACTION_DISABLED')
        with ExitStack() as stack:
            redactor=None
            for name,pin in PINS.items():
                stream=stack.enter_context(pinned_file(self.root/'cairn'/name))
                raw=stream.read((1<<20)+1)
                need(len(raw)<=1<<20 and hashlib.sha256(raw).hexdigest()==pin,'CAPTURE_SOURCE_PIN_CHANGED')
                if name=='redact.py':redactor=raw
            if self._scrub is None:
                namespace={'__name__':'ade_claude_redactor_pinned'}
                exec(compile(redactor,str(self.root/'cairn/redact.py'),'exec'),namespace)
                self._scrub=namespace['scrub']
            yield self._scrub

    def verify(self, vault, binding, source, maintenance):
        try:
            need(binding.get('account')==self.account and source['session']==binding['transcript_session'],
                 'CAPTURE_ACCOUNT_OR_SESSION_CHANGED')
            maintenance.require('native_capture_audit')
            with self.pinned() as scrub:
                expected=representation(source['text'],source['model'],scrub)
                tag='src:'+source['uuid']
                need(scrub(tag)==tag,'CAPTURE_SOURCE_TAG_UNSUPPORTED')
                # Deny replacement, permit the existing capture writer's writes.
                with pinned_file(vault,shared_write=True):
                    c=sqlite3.connect(Path(vault).as_uri()+'?mode=ro',uri=True,timeout=.05)
                    try:
                        c.row_factory=sqlite3.Row
                        with maintenance.bounded(c):
                            c.execute('PRAGMA query_only=ON')
                            need(c.execute('PRAGMA query_only').fetchone()[0]==1,'CAPTURE_READ_ONLY_REQUIRED')
                            need(all(r[1] in ('main','temp') for r in c.execute('PRAGMA database_list')),
                                 'CAPTURE_ATTACHED_DATABASE')
                            c.set_authorizer(authorizer);c.execute('BEGIN')
                            receipt=self._read(c,source,tag,expected)
                            maintenance.require('native_capture_audit')
                            return receipt
                    finally:c.close()
        except Held as exc:return result('NOT_VERIFIED',str(exc))
        except Exception:return result('NOT_VERIFIED','CAPTURE_SOURCE_UNAVAILABLE')

    def _read(self,c,source,tag,expected):
        need(c.execute('SELECT count(*) FROM temp.sqlite_master').fetchone()[0]==0,'CAPTURE_TEMP_SCHEMA')
        for name in ('nodes','sessions','archived'):
            rows=c.execute('SELECT type,name FROM main.sqlite_master WHERE lower(name)=?',(name,)).fetchall()
            need([tuple(r) for r in rows]==[('table',name)],'CAPTURE_SCHEMA_UNSUPPORTED')
        sessions=c.execute('SELECT account,account_locked FROM main.sessions WHERE id=? LIMIT 2',
                           (source['session'],)).fetchall()
        need(len(sessions)==1 and tuple(sessions[0])==(self.account,1),'CAPTURE_ACCOUNT_UNPROVED')
        # Match the hook's exact source lookup before filtering status/speaker.
        # A void/wrong-speaker duplicate is a conflict, never an invisible row.
        rows=c.execute("SELECT id,kind,speaker,status,model,timestamp,tags,query,output_preview,episodic_text "
                       "FROM main.nodes WHERE session=? AND kind='conversation_turn' AND EXISTS "
                       "(SELECT 1 FROM json_each(tags) WHERE value=?) LIMIT 2",(source['session'],tag)).fetchall()
        if not rows:return result('NOT_VERIFIED','CAPTURE_RECEIPT_MISSING')
        need(len(rows)==1,'CAPTURE_DUPLICATE_SOURCE')
        n=rows[0];tags=json.loads(n['tags'])
        need(isinstance(tags,list) and all(isinstance(t,str) for t in tags)
             and {'conversation','agent',tag}<=set(tags) and tags.count(tag)==1,'CAPTURE_TAGS_CHANGED')
        need(n['speaker']=='agent' and n['status']=='active' and n['model']==source['model']
             and n['timestamp']==source['timestamp'],'CAPTURE_IDENTITY_CHANGED')
        need(not c.execute('SELECT 1 FROM main.archived WHERE node_id=? LIMIT 1',(n['id'],)).fetchone(),
             'CAPTURE_NODE_ARCHIVED')
        need((n['query'],n['output_preview'],n['episodic_text'])==expected,'CAPTURE_REPRESENTATION_CHANGED')
        need(isinstance(n['id'],str) and re.fullmatch('[0-9a-f]{12,64}',n['id']),'CAPTURE_NODE_ID_INVALID')
        return result('VERIFIED','CAPTURE_REPRESENTATION_MATCH',node_id=n['id'],contract=CONTRACT,
                      redactor_sha256=PINS['redact.py'])
