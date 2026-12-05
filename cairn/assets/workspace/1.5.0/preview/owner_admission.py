"""One-use runtime admission; only a trusted native boundary may mint a lease.

This is not a JSON-token or CLI approval mechanism. The boundary must prove the
exact native question/Yes, latest-human tail, and independent owning-source,
app/profile/account identity from the same complete snapshot. MATCHED alone is
never sufficient. No existing rebaseline grant is accepted here.
"""
from dataclasses import dataclass
from datetime import datetime,timedelta,timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time
import uuid
from maintenance_runtime import Held

GROUPS={
 'publication':frozenset(('startup','maintenance_schema','schedule','recover_intents','config_export_audit','config_export_intent','config_export','config_export_receipt','expire_transfers','publication')),
 'native_reconcile':frozenset(('native_reconcile','native_receipt_audit')),
 'capture':frozenset(('enable_capture','capture','capture_intent','capture_write','capture_receipt','capture_open','capture_audit','native_capture_audit')),
 'dispatch':frozenset(('enable_dispatch','dispatch','dispatch_intent','native_dispatch')),
}
def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def digest(value):return hashlib.sha256(encoded(value)).hexdigest()
def require(value,message):
    if not value:raise Held(message)

@dataclass(frozen=True)
class Scope:
    proposal_id:str
    config_sha256:str
    package:tuple
    seats:tuple
    effects:tuple
    issued:float
    expires:float
    launch:tuple=()
    dispatch_seconds:int=600
    observe_seconds:int=2700

    def __post_init__(self):
        require(str(uuid.UUID(self.proposal_id))==self.proposal_id,'Invalid proposal identity.')
        require(all(type(x) in (float,int) and math.isfinite(x) for x in (self.issued,self.expires)) and 0<self.expires-self.issued<=1800,'Approval must expire within thirty minutes.')
        require(type(self.effects) is tuple and len(set(self.effects))==len(self.effects) and set(self.effects)<=GROUPS.keys() and 'publication' in self.effects,'Invalid runtime effects.')
        require(type(self.package) is tuple and 0<len(self.package)<=256 and all(type(p) is tuple and len(p)==2 for p in self.package),'Invalid package binding.')
        require(len(dict(self.package))==len(self.package),'Duplicate package path.')
        require(type(self.seats) is tuple and len(self.seats)==2 and {p[0] for p in self.seats}=={'claude','codex'} and all(type(p) is tuple and len(p)==2 and isinstance(p[1],str) and p[1] for p in self.seats),'Fixed native seats required.')
        require(type(self.dispatch_seconds) is int and type(self.observe_seconds) is int and 0<self.dispatch_seconds<=600 and self.dispatch_seconds<=self.observe_seconds<=2700,'Invalid bounded runtime windows.')
        require(type(self.launch) is tuple and all(type(p) is tuple and len(p)==2 for p in self.launch) and len(dict(self.launch))==len(self.launch) and all(isinstance(k,str) and type(v) in (str,int) for k,v in self.launch),'Invalid launch binding.')
        for sha in (self.config_sha256,*(p[1] for p in self.package)):
            require(isinstance(sha,str) and len(sha)==64 and set(sha)<=set('0123456789abcdef'),'Invalid scope hash.')
        require(all(isinstance(p,str) and Path(p).is_absolute() for p,_ in self.package),'Absolute package paths required.')

    def body(self):return dict(proposal_id=self.proposal_id,config_sha256=self.config_sha256,package=self.package,seats=self.seats,effects=self.effects,issued=self.issued,expires=self.expires,launch=self.launch,dispatch_seconds=self.dispatch_seconds,observe_seconds=self.observe_seconds)
    @property
    def sha256(self):return digest(self.body())
    def question(self):
        return ('Approve one ADE runtime boot for these fixed seats: '+', '.join(k+'='+v for k,v in self.seats)+'.\n'
                +'Allow publication'+(', native reconciliation' if 'native_reconcile' in self.effects else '')+(', capture' if 'capture' in self.effects else '')+(', dispatch' if 'dispatch' in self.effects else '')+'.\n'
                +'Dispatch is limited to ONE newly saved owner message to the dedicated Codex TEST seat only. Claude is a reviewer, not a payload recipient. Follower and context monitoring remain off. Any seat change voids this grant; no retry or resend is authorized.\n'
                +'The executor observes; the distinct owner-approved TEST recipient replies once.\n'
                +'Launch binding: '+encoded(dict(self.launch)).decode()+'.\n'
                +'Approval deadline: '+human_time(self.expires)+'. Sending ends '+str(self.dispatch_seconds//60)+' minutes after reservation; observation and capture end '+str(self.observe_seconds//60)+' minutes after reservation.\nExact scope SHA256 '+self.sha256+'.\nApprove this one boot?')

def human_time(stamp):
    utc=datetime.fromtimestamp(stamp,timezone.utc)
    # Current US Eastern rules (since 2007); proposal clocks are independently
    # checked against now. UTC is always printed alongside the owner time.
    march=datetime(utc.year,3,8,7,tzinfo=timezone.utc)
    start=march+timedelta(days=(6-march.weekday())%7)
    november=datetime(utc.year,11,1,6,tzinfo=timezone.utc)
    end=november+timedelta(days=(6-november.weekday())%7)
    dst=start<=utc<end
    eastern=utc.astimezone(timezone(timedelta(hours=-4 if dst else -5)))
    return eastern.strftime('%b %d, %Y %I:%M:%S %p ')+('EDT' if dst else 'EST')+' / '+utc.strftime('%Y-%m-%d %H:%M:%S UTC')

class Lease:
    def __init__(self,scope,boot_id,deadline,clock,dispatch_deadline=None):
        self.scope=scope;self.boot_id=boot_id;self.deadline=deadline;self.clock=clock
        self.dispatch_deadline=deadline if dispatch_deadline is None else dispatch_deadline
        self.effects=frozenset().union(*(GROUPS[g] for g in scope.effects));self.revoked=False;self.last=clock()
    def __call__(self,effect):
        now=self.clock()
        if not math.isfinite(now) or now<self.last:self.revoked=True
        self.last=now
        return not self.revoked and now<self.deadline and effect in self.effects and (effect not in GROUPS['dispatch'] or now<self.dispatch_deadline)
    def revoke(self):self.revoked=True
    def recheck(self,boundary):
        try:
            require(self('startup'),'Runtime lease expired or revoked.')
            # Outside write transactions: the adapter rechecks package/config and
            # current fixed-seat identity, never extends or remints the lease.
            require(boundary.current_scope()==self.scope.sha256,'Runtime scope or seat changed.')
        except BaseException:
            self.revoke();raise

def reserve(scope,boundary,reservation,*,wall=time.time,monotonic=time.monotonic):
    """Called by trusted launcher before constructor/owner lock/schema effects.

    boundary.verify_native_approval must be a trusted in-process adapter, not
    request data. It returns independently authenticated exact-source proof.
    Its same-snapshot proof and current_scope checks are repeated across reserve.
    A failed post-reserve check permanently spends the reservation.
    """
    require(scope.issued<=wall()<scope.expires,'Runtime proposal is outside its window.')
    proof=boundary.verify_native_approval(scope,scope.question())
    required={'scope_sha256','snapshot_sha256','identity_snapshot_sha256','asking_provider','state'}
    require(isinstance(proof,dict) and required<=proof.keys(),'Native boundary proof missing.')
    require(proof['state']=='SOURCE_AND_NATIVE_APPROVAL_VERIFIED' and proof['asking_provider']=='claude','Native Claude approval and separate source identity required.')
    require(proof['scope_sha256']==scope.sha256 and proof['snapshot_sha256']==proof['identity_snapshot_sha256'],'Approval and identity must use the same scope/snapshot.')
    require(isinstance(proof['snapshot_sha256'],str) and len(proof['snapshot_sha256'])==64 and set(proof['snapshot_sha256'])<=set('0123456789abcdef'),'Invalid native snapshot hash.')
    require(boundary.current_scope()==scope.sha256,'Runtime scope changed.')
    boot=uuid.uuid4().hex;reserved_wall=wall();reserved_mono=monotonic()
    with Path(reservation).open('xb') as f:
        f.write(encoded(dict(scope=scope.sha256,boot=boot,approval=proof,reserved_wall=reserved_wall,dispatch_until=reserved_wall+scope.dispatch_seconds,observe_until=reserved_wall+scope.observe_seconds)));f.flush();os.fsync(f.fileno())
    require(boundary.verify_native_approval(scope,scope.question())==proof,'Native approval changed after reservation.')
    require(boundary.current_scope()==scope.sha256,'Runtime scope changed after reservation.')
    require(wall()<scope.expires,'Approval expired during reservation.')
    lease=Lease(scope,boot,reserved_mono+scope.observe_seconds,monotonic,reserved_mono+scope.dispatch_seconds)
    lease.reserved_wall=reserved_wall
    return lease
