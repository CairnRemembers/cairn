"""One fixed trial: committed-save clock, terminal readback, one same-ID replay.

No native sends or vault writes. The owning runtime supplies the admitted app.
Metadata receipts contain IDs, clocks and hashes, never real transcript contents.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from owner_admission import require


class TrialControl:
    def __init__(self, app, lease, text, expected, root, *, wall=time.time, monotonic=time.monotonic):
        self.app,self.lease,self.text,self.expected=app,lease,text,expected
        self.root=Path(root);self.wall,self.monotonic=wall,monotonic
        self.lock=threading.RLock();self.mid=None;self.deadline=None
        self.terminal=False;self.replayed=False;self.failure=None;self.preterminal_reposts=0

    def receipt(self, name, value):
        raw=json.dumps(value,sort_keys=True,allow_nan=False).encode()
        with (self.root/name).open('xb') as f:
            f.write(raw);f.flush();os.fsync(f.fileno())

    def fail(self, reason):
        self.failure=reason;self.lease.revoke()
        raise ValueError(reason)

    def admitted(self, effect):
        # Pure in-memory admission used inside write transactions. The watcher
        # shuts the listener; this check refuses effects at the deadline itself.
        if self.deadline is not None and not self.terminal and self.monotonic()>=self.deadline:
            self.failure='120-second reply/capture deadline exceeded';self.lease.revoke()
        return self.lease(effect)

    def validate(self, payload):
        if payload.get('text')!=self.text or payload.get('recipients')!=['codex'] or payload.get('attachments'):
            raise ValueError('Use the exact approved text and single test recipient; nothing was saved. Correct the draft within the existing lease.')
        if self.mid is not None and payload.get('id')!=self.mid:
            raise ValueError('Only the existing trial request ID is permitted; nothing was saved.')

    def saved(self, mid):
        # Called synchronously immediately after SQLite synchronous=FULL commit,
        # before releasing Messaging.mutex; no dispatch can precede this callback.
        with self.lock:
            if self.mid is not None:
                if mid!=self.mid:self.fail('Second trial message.')
                return
            saved_mono,saved_wall=self.monotonic(),self.wall()
            require(math.isfinite(saved_mono) and math.isfinite(saved_wall),'Invalid save clock.')
            self.mid=mid;self.deadline=min(saved_mono+120,self.lease.deadline)
            try:
                self.receipt('saved.json',dict(request_id=mid,saved_wall=saved_wall,saved_monotonic=saved_mono,
                    reply_deadline_monotonic=self.deadline,lease_deadline_monotonic=self.lease.deadline))
            except BaseException:
                self.lease.revoke();raise

    def replay(self, mid, c):
        with self.lock:
            if mid!=self.mid:
                raise ValueError('Request ID differs from the saved trial.')
            if not self.terminal:
                self.preterminal_reposts+=1
                return
            if self.replayed:
                raise ValueError('The one counted post-terminal replay has already been used.')
            if not self.lease('startup'):self.fail('Trial lease ended before replay.')
            self.replayed=True
            self.receipt('replay.json',dict(request_id=mid,wall=self.wall(),counts=self.counts(c)))

    def counts(self,c):
        return {t:c.execute('SELECT count(*) FROM '+t+' WHERE message_id=?',(self.mid,)).fetchone()[0]
                for t in ('deliveries','observations','maintenance_trial_dispatch','maintenance_capture_receipts')}

    def poll(self):
        with self.lock:
            if self.failure or not self.lease('startup'):return False
            if self.mid is None:return True
            if not self.terminal and self.monotonic()>=self.deadline:
                self.failure='120-second reply/capture deadline exceeded';self.lease.revoke();return False
            if self.terminal:return True
            with self.app.connection() as c:
                row=c.execute('SELECT binding,state FROM deliveries WHERE message_id=? AND recipient=?',(self.mid,'codex')).fetchone()
                if not row:return self.fail('Saved trial delivery missing.')
                if row['state'] in ('NOT_SENT','UNAVAILABLE','SOURCE_CONFLICT','INTERRUPTED','DELIVERY_UNKNOWN'):
                    return self.fail('Trial delivery held: '+row['state'])
                if row['state']!='REPLIED':return True
                owner=c.execute('SELECT body FROM maintenance_capture_receipts WHERE message_id=?',(self.mid,)).fetchone()
                if not owner:return True
                owner=json.loads(owner[0])
                if owner.get('state') not in ('CAPTURED','CAPTURED_REDACTED'):return True
                rows=c.execute('SELECT body,source_sha FROM observations WHERE message_id=? AND recipient=? LIMIT 101',(self.mid,'codex')).fetchall()
                if len(rows)>100:return self.fail('Trial observation limit exceeded.')
                finals=[]
                for row in rows:
                    if hashlib.sha256(row['body'].encode()).hexdigest()!=row['source_sha']:return self.fail('Trial observation changed.')
                    value=json.loads(row['body']);p=value.get('payload',{})
                    if value.get('type')=='response_item' and p.get('type')=='message' and p.get('role')=='assistant' and p.get('phase')=='final_answer':
                        finals.append(p)
                if len(finals)!=1:return self.fail('Expected exactly one final_answer native item.')
                p=finals[0];text='\n'.join(v.get('text','') for v in p.get('content',[]) if v.get('type')=='output_text')
                if text!=self.expected or not p.get('id'):return self.fail('Trial final answer differs from approved reply.')
                binding=json.loads(c.execute('SELECT binding FROM deliveries WHERE message_id=? AND recipient=?',(self.mid,'codex')).fetchone()[0])
                proof=self.app.capture.reply_receipt(binding,p['id'],text)
                if proof.get('state') in ('CAPTURE_CONFLICT','NOT_VERIFIED'):return self.fail('Pinned redacted reply readback refused.')
                if proof.get('state')!='CAPTURED':return True
                if self.monotonic()>=self.deadline:return self.fail('Terminal readback missed reply deadline.')
                self.receipt('terminal.json',dict(request_id=self.mid,final_item_id=p['id'],proof=proof,
                    owner_node_id=owner.get('node_id'),wall=self.wall(),monotonic=self.monotonic(),counts=self.counts(c),preterminal_same_id_reposts=self.preterminal_reposts))
                self.terminal=True
            return True
