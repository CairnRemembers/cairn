"""Accept only the exact contiguous committed ADE transfer revisions."""
import hashlib,json,sqlite3
from pathlib import Path
from contextlib import closing

def sha(raw):return hashlib.sha256(raw).hexdigest()

def committed_config(config_path,old_revision):
    path=Path(config_path);raw=path.read_bytes();new_revision=sha(raw)
    if new_revision==old_revision:return json.loads(raw),new_revision
    db=path.parent/'messaging-state/messages.sqlite3'
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)) as c:
        rows=c.execute("SELECT t.old_sha,t.new_sha,t.new_config,r.body FROM seat_transfers t JOIN seat_transfer_receipts r ON r.transfer_id=t.id JOIN seat_transfer_events e ON e.transfer_id=t.id WHERE e.state='COMMITTED' ORDER BY e.seq").fetchall()
    revision=old_revision
    for old,new,config,receipt in rows:
        if old!=revision:continue
        proof=json.loads(receipt)
        if sha(config.encode())!=new or proof['revision']!=new or proof['old_revision']!=old:raise ValueError('Transfer revision evidence mismatch.')
        # A retired-mode receipt has no drained predecessor source; its lineage
        # (native creation record hashes + pinned evidence) is checked at commit.
        if proof['seat']=='codex' and proof.get('mode','live')=='live' and sha(Path(proof['predecessor_source']).read_bytes())!=proof['predecessor_source_sha256']:raise ValueError('Predecessor changed after transfer; capture needs reconciliation.')
        if proof.get('mode','live') not in ('live','retired') or (proof.get('mode')=='retired' and not proof.get('lineage',{}).get('hops')):raise ValueError('Transfer lineage evidence missing.')
        revision=new
        if revision==new_revision:
            if json.loads(config)!=json.loads(raw):raise ValueError('Transfer body mismatch.')
            return json.loads(raw),revision
    raise ValueError('Configuration change has no contiguous committed transfer.')
