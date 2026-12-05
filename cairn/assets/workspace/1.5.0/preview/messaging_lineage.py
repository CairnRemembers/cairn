"""Append-only seat history and an allowlisted, read-only saved-chat reader."""
import json
import sqlite3
from pathlib import Path
from native_titles import title_for

def register(app):
    with app.connection() as db:
        db.execute('CREATE TABLE IF NOT EXISTS seat_history(seq INTEGER PRIMARY KEY,seat TEXT NOT NULL,native_id TEXT NOT NULL,binding TEXT NOT NULL,first_seen TEXT NOT NULL,source TEXT NOT NULL,UNIQUE(seat,native_id))')
        for action in ('UPDATE','DELETE'):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_seat_history_{action} BEFORE {action} ON seat_history BEGIN SELECT RAISE(ABORT,'append-only record'); END")
        rows=db.execute('SELECT d.recipient,d.binding,m.created FROM deliveries d JOIN messages m ON m.id=d.message_id ORDER BY m.rowid').fetchall()
        for row in rows:
            binding=json.loads(row['binding'])
            if not binding.get('native_id'):continue
            db.execute('INSERT OR IGNORE INTO seat_history(seat,native_id,binding,first_seen,source) VALUES(?,?,?,?,?)',(row['recipient'],binding['native_id'],row['binding'],row['created'],'first ADE message'))
        from datetime import datetime,timezone
        for seat,binding in app.members.items():
            if binding['kind']=='unavailable' or not binding.get('native_id'):continue
            db.execute('INSERT OR IGNORE INTO seat_history(seat,native_id,binding,first_seen,source) VALUES(?,?,?,?,?)',(seat,binding['native_id'],json.dumps(binding),datetime.now(timezone.utc).isoformat(),'binding observed'))

def snapshot_with_evidence(app):
    with app.connection() as db:
        rows=db.execute('SELECT * FROM seat_history ORDER BY seq').fetchall()
    import messaging_evidence
    handoffs,readiness=messaging_evidence.snapshot(app,rows)
    result=[]
    for row in rows:
        b=json.loads(row['binding']);current=app.members.get(row['seat'],{}).get('native_id')==row['native_id']
        result.append({'seat':row['seat'],'native_id':row['native_id'],'label':b['label'],'native_title':title_for(b),'current':current,'first_seen':row['first_seen'],'date_label':row['source'],'saved_session':'codex-'+b['native_id'] if b['kind']=='codex_queue' else b.get('transcript_session'),'archive_state':'not checked','archive_readiness':readiness.get((row['seat'],row['native_id']))})
    return result,handoffs

def snapshot(app):
    return snapshot_with_evidence(app)[0]

def snapshot_without_evidence(app):
    """Retain ordinary saved-chat access when optional readiness cannot be read."""
    with app.connection() as db:
        rows=db.execute('SELECT * FROM seat_history ORDER BY seq').fetchall()
    result=[]
    for row in rows:
        b=json.loads(row['binding'])
        result.append({'seat':row['seat'],'native_id':row['native_id'],'label':b['label'],'native_title':title_for(b),'current':app.members.get(row['seat'],{}).get('native_id')==row['native_id'],'first_seen':row['first_seen'],'date_label':row['source'],'saved_session':'codex-'+b['native_id'] if b['kind']=='codex_queue' else b.get('transcript_session'),'archive_state':'not checked','archive_readiness':None})
    return result

def read_saved(app,seat,native_id,after=0):
    if seat not in ('codex','claude') or not isinstance(after,int) or not 0<=after<2**63:
        raise ValueError('Invalid saved-chat selection.')
    with app.connection() as db:
        row=db.execute('SELECT binding FROM seat_history WHERE seat=? AND native_id=?',(seat,native_id)).fetchone()
    if not row:raise ValueError('This chat does not belong to this collaboration.')
    b=json.loads(row['binding'])
    session='codex-'+b['native_id'] if b['kind']=='codex_queue' else b.get('transcript_session')
    vault=app.config.get('cairn_capture',{}).get('vault_path')
    if not vault or not session:raise ValueError('Saved turns are not connected for this chat.')
    db=sqlite3.connect(Path(vault).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    db.row_factory=sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        hidden=' AND NOT EXISTS(SELECT 1 FROM archived a WHERE a.node_id=n.id)' if 'archived' in tables else ''
        from canonical_text import body_sql
        body_expr=body_sql(db)
        rows=db.execute(f"SELECT rowid AS cursor,id,speaker,model,timestamp,length(CAST({body_expr} AS BLOB)) AS bytes FROM nodes n WHERE session=? AND kind='conversation_turn' AND status='active' AND rowid>?"+hidden+' ORDER BY rowid LIMIT 21',(session,after)).fetchall()
        turns=[];size=0
        for r in rows[:20]:
            # A large record is explicit, never silently truncated or skipped.
            if r['bytes']>2*1024*1024:
                turns.append({**dict(r),'text':'This saved turn exceeds the inline reader limit. Its complete record remains in Cairn.','oversize':True});continue
            if turns and size+r['bytes']>2*1024*1024:break
            body=db.execute(f'SELECT {body_expr} FROM nodes WHERE id=?',(r['id'],)).fetchone()[0]
            turns.append({**dict(r),'text':body});size+=r['bytes']
        cursor=turns[-1]['cursor'] if turns and len(rows)>len(turns) else None
        return {'native_id':native_id,'seat':seat,'label':b['label'],'session':session,'turns':turns,'next_cursor':cursor,'detail':'Saved turns in capture order. Native archiving does not remove these records.'}
    finally:db.close()
