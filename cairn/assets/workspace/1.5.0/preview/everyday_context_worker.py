"""Isolated stdlib-only Everyday scoped keyword preview; no vault construction."""
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time


def preview(path, binding):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts: raise ValueError('Invalid path')
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    deadline = time.monotonic() + 2
    db = sqlite3.connect(uri,uri=True,timeout=.25,isolation_level=None)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        # Fail closed even if later retrieval code accidentally attempts a write.
        allowed = {sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,
                   sqlite3.SQLITE_TRANSACTION,sqlite3.SQLITE_RECURSIVE}
        db.set_authorizer(lambda action,*args: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline),1000)
        db.execute('BEGIN')
        scope = """nodes.status != 'void' AND EXISTS
          (SELECT 1 FROM sessions s WHERE s.id=nodes.session AND lower(trim(s.account))=lower(trim(?)))
          AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(nodes.tags) THEN nodes.tags ELSE '[]' END)
                      t WHERE t.value=?)"""
        args = (binding['account'],binding['project'])
        words=sorted(set(re.findall(r'[^\W_]+',binding['query'].lower())))[:32]
        rows=db.execute("SELECT nodes.id,nodes.timestamp,substr(coalesce(nodes.query,''),1,4000),"
            "substr(coalesce(nodes.episodic_text,nodes.output_preview,''),1,16000) "
            "FROM nodes WHERE "+scope+" ORDER BY nodes.timestamp DESC,nodes.id LIMIT 256",args).fetchall()
        newest=rows[0][1] if rows else None
        ranked=[]
        for node_id,stamp,query,body in rows:
            score=(1 if binding['query'] == binding['project'] else
                   sum(w in (query+' '+body).lower() for w in words))
            if score: ranked.append((score,node_id,stamp,query,body))
        ranked.sort(key=lambda row:-row[0])  # Stable ties retain the scoped newest-first order.
        selected=[]; rendered=''
        cap=min(binding['tokens']*4,binding['max_bytes'])
        for _,node_id,stamp,query,body in ranked[:12]:
            piece='['+node_id+'] '+query+'\n'+body+'\n'
            available=cap-len(rendered.encode())
            if available<=len(('['+node_id+'] ').encode())+16: break
            piece=piece.encode()[:available].decode('utf-8','ignore')
            rendered+=piece
            selected.append({'id':node_id,'account':binding['account'],'project':binding['project']})
        empty = not bool(rendered)
        if empty: rendered = 'No matching Cairn memory in the selected scope.'[:cap]
        db.execute('COMMIT')
        return {'binding':binding,'result':{'rendered':rendered,'retrieval_mode':'keyword_fallback',
            'freshness':{'newest_node_utc':newest,'consistent_snapshot':True},
            'pack':{'query':binding['query'],'results':selected,'corrections':[],'linked':[],
                    'context_source_ids':[],'evidence_rows':len(selected),'rendered_bytes':len(rendered.encode()),
                    'empty_render':empty}}}
    finally: db.close()


def main():
    if not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode:
        raise ValueError('Isolated worker required')
    raw=sys.stdin.buffer.read(8193)
    if len(raw)>8192:raise ValueError('Request too large')
    value=json.loads(raw)
    if set(value)!={'db_path','binding'}:raise ValueError('Invalid request')
    # No Python writes, network, process launches, extensions or ambient imports.
    def audit(event,args):
        if (event.startswith('socket.') or event in {'subprocess.Popen','os.system','os.posix_spawn',
                'sqlite3.load_extension','sqlite3.enable_load_extension','ctypes.dlopen','ctypes.dlsym'}
                or event in {'os.remove','os.rename','os.mkdir','os.rmdir','os.link','os.symlink','os.chmod','os.truncate'}):
            raise PermissionError('Read-only worker')
        if event=='open' and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
            raise PermissionError('Read-only worker')
    sys.addaudithook(audit)
    result=preview(value['db_path'],value['binding'])
    raw=json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
    if len(raw)>256<<10:raise ValueError('Output too large')
    sys.stdout.buffer.write(raw)


if __name__=='__main__':
    try: main()
    except BaseException: sys.exit(2)
