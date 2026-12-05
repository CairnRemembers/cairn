from pathlib import Path
import hashlib
import json
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from codex_visible import read_codex_visible,START,ENDPOINT
r=read_codex_visible(START,ENDPOINT)
out={k:v for k,v in r.items() if k not in ('messages','relay_writes','relay_reads')}
out['message_proofs']=[dict(id=m['native_id'],at=m['at'],role=m['role'],chars=len(m['text']),sha256=hashlib.sha256(m['text'].encode()).hexdigest()) for m in r['messages']]
out['relay_write_count']=len(r['relay_writes'])
print(json.dumps(out,indent=2))
