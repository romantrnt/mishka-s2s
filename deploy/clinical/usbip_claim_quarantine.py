"""Pure durable exact USB/IP persisted-share quarantine transaction.

No subprocess, USB/IP command, firewall, registry, driver, attach, native reset,
WSL or guest admission occurs here. A private action plan is not permission or
an actual command. The only potential future consumer is the existing enrolled
host dispatcher under independently enforced ingress/output/ownership control.
"""
from __future__ import annotations
from dataclasses import dataclass,asdict,field
import copy,hashlib,hmac,json,os,re
from pathlib import Path
from typing import Callable
from . import native_quarantine_contract as q, upstream_pnp_actuator as u, healer_supervisor as store

CHAIN=('hid','lighting','audio')
TTL=5000;HOOK_TTL=2000;SEP=2000;MAX_ROWS=512;MAX_HISTORY=32;MAX_INT=(1<<53)-1
DOMAIN=b'MISHKA-USBIP-CLAIM-FENCE-V1\0'
JOURNAL='usbip-claim-quarantine-journal.json'
COMMISSION_MARKER='usbip-claim-quarantine-enrollment.json'
PHASES=('clearing','quarantined','restore_hid','restore_remaining','shares_restored','reconciliation_required')
OPERATIONS=('clear_absent','restore_hid','restore_remaining','close_handoff')
GUID=re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
BUS=re.compile(r'[1-9][0-9]{0,3}-[0-9]{1,3}(?:\.[0-9]{1,3}){0,6}\Z')

def integer(x,lo=0,hi=MAX_INT):return type(x) is int and lo<=x<=hi
def digest(x):return type(x) is str and re.fullmatch(r'[0-9a-f]{64}',x) is not None
def opaque(x):return type(x) is str and re.fullmatch(r'[0-9a-f]{32}',x) is not None
def guid(x):return type(x) is str and GUID.fullmatch(x) is not None and x!='00000000-0000-0000-0000-000000000000'
def bus(x):return type(x) is str and BUS.fullmatch(x) is not None
def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')
def sha(x):return hashlib.sha256(canonical(x)).hexdigest()

@dataclass(frozen=True)
class Enrollment:
    native:u.Enrollment
    host:str
    guardian_source:str
    transport_fingerprint:str
    commissioning_proof_sha256:str
    enforcement_scope:str
    route_tests:frozenset[str]
    guardian_key_sha256:str|None=None
    # Separate actual qualification, not proof by source code alone.
    ingress_commissioned:bool=False
    def valid(self):
        return (type(self.native) is u.Enrollment and self.native.valid() and all(digest(x) for x in (self.host,self.guardian_source,self.transport_fingerprint,self.commissioning_proof_sha256))
            and self.enforcement_scope in ('exact_role_ingress','dedicated_usbipd_ingress') and type(self.route_tests) is frozenset
            and self.route_tests<=q.MANDATORY_ROUTE_TESTS and type(self.ingress_commissioned) is bool and (self.guardian_key_sha256 is None or digest(self.guardian_key_sha256)))
    def fingerprint(self):
        if not self.valid():raise ValueError('claim_enrollment_invalid')
        return sha(dict(native=self.native.fingerprint(),host=self.host,guardian=self.guardian_source,transport=self.transport_fingerprint,commissioning=self.commissioning_proof_sha256,scope=self.enforcement_scope,route_tests=sorted(self.route_tests),key=self.guardian_key_sha256,ingress=self.ingress_commissioned))
    def role_specs(self):return {x.role:(x.instance_hash,sha(x.location_path)) for x in self.native.roles if x.role in CHAIN}

@dataclass(frozen=True)
class ShareRow:
    # Private actual persisted GUID, not VID/PID or bus selector. Location may
    # be unavailable for an absent historical row; exact instance/GUID prior
    # current mapping must then match, never assume a new location.
    guid:str
    original_instance:str
    location_fingerprint:str|None
    scope:str # enrolled | foreign | unknown
    foreign_attested:bool
    current_bus:str|None
    claims:int
    forced:bool|None

@dataclass(frozen=True)
class CurrentRole:
    role:str
    original_instance:str
    location_fingerprint:str
    state:str # absent | original | stub
    exact:bool
    bus_id:str|None
    persisted_guid:str|None
    claims:int
    forced:bool|None

@dataclass(frozen=True)
class Snapshot:
    host_epoch:str
    seq:int
    mono_ms:int
    wall_ms:int
    executable_sha256:str
    transport_fingerprint:str
    inventory_complete:bool
    policy_complete:bool
    policy_unknown_rows:int|None
    applicable_autobind_allows:int|None
    policy_fingerprint:str
    rfid_absent:bool
    roles:tuple[CurrentRole,...]
    shares:tuple[ShareRow,...]
    current_owner_key:str|None=None
    current_owner_generation:int|None=None
    owner_healthy:bool=False
    native:u.Observation|None=field(default=None,repr=False)

@dataclass(frozen=True)
class FenceProof:
    operation:str
    enrollment_fingerprint:str
    baseline_fingerprint:str
    snapshot_fingerprint:str
    host_epoch:str
    incident:int
    generation:int
    owner_key:str
    old_owner_generation:int
    fence_fingerprint:str
    nonce:str
    observed_seq:int
    issued_mono_ms:int
    expires_mono_ms:int
    barrier_closed_since_ms:int
    durable_ack:bool
    actual_ingress_closed:bool
    attach_dispatch_exclusive:bool
    admission_closed:bool
    old_guest_egress_impossible:bool
    prior_protected_clear:bool
    current_protected:bool|None
    independent_output_inhibition:bool
    output_qualification_verified:bool
    old_guest_cleanup_complete:bool
    new_owner_key:str|None
    new_owner_generation:int|None
    rebind_dark_permit:bool
    staged_hid_only:bool
    staged_hid_onhook:bool
    staged_hid_probe_closed:bool
    staged_hid_mono_ms:int|None
    full_handoff_verified:bool

@dataclass(frozen=True)
class ReadbackVerifiers:
    # Independently enrolled actual adapters, not JSON flags. Native inventory
    # validates complete privileged read-only state, original role identity and
    # executable pin; guardian validates actual independent held barrier.
    native:Callable[[Enrollment,Snapshot],bool]
    guardian:Callable[[Enrollment,FenceProof],bool]
    # Actual native current monotonic + wall clocks from the same enrolled
    # host, never derived from the supplied receipt.
    clock:Callable[[],tuple[int,int]]

@dataclass(frozen=True)
class CommandReceipt:
    # Future exact sole-dispatcher receipt; tests explicitly synthetic. A
    # successful return alone is never clearance or native/guest recovery.
    action_id:str
    attempted:bool|None
    started_mono_ms:int|None
    returned_mono_ms:int|None
    exit_code:int|None


def _fence_shape(p):
    bools=('durable_ack','actual_ingress_closed','attach_dispatch_exclusive','admission_closed','old_guest_egress_impossible','prior_protected_clear','independent_output_inhibition','output_qualification_verified','old_guest_cleanup_complete','rebind_dark_permit','staged_hid_only','staged_hid_onhook','staged_hid_probe_closed','full_handoff_verified')
    return (type(p) is FenceProof and p.operation in OPERATIONS and all(digest(getattr(p,k)) for k in ('enrollment_fingerprint','baseline_fingerprint','snapshot_fingerprint','owner_key','fence_fingerprint'))
      and opaque(p.host_epoch) and opaque(p.nonce) and all(integer(getattr(p,k),1) for k in ('incident','generation','old_owner_generation','observed_seq','issued_mono_ms','expires_mono_ms','barrier_closed_since_ms'))
      and 0<p.expires_mono_ms-p.issued_mono_ms<=TTL and p.barrier_closed_since_ms<=p.issued_mono_ms
      and all(type(getattr(p,k)) is bool for k in bools) and (p.current_protected is None or type(p.current_protected) is bool)
      and (p.new_owner_key is None and p.new_owner_generation is None or digest(p.new_owner_key) and integer(p.new_owner_generation,1))
      and (p.staged_hid_mono_ms is None or integer(p.staged_hid_mono_ms,1)))


def sign(p,key):
    """Explicit synthetic/test or independently commissioned issuer only."""
    if not _fence_shape(p) or type(key) is not bytes or len(key)!=32:raise ValueError('invalid_claim_fence')
    body=asdict(p);return {'proof':body,'mac':hmac.new(key,DOMAIN+canonical(body),hashlib.sha256).hexdigest()}


def verify(envelope,key):
    if type(envelope) is not dict or set(envelope)!={'proof','mac'} or not digest(envelope['mac']) or type(envelope['proof']) is not dict:return None
    try:
        p=FenceProof(**envelope['proof'])
        return p if _fence_shape(p) and hmac.compare_digest(sign(p,key)['mac'],envelope['mac']) else None
    except (TypeError,ValueError,AttributeError,KeyError,UnicodeError,OverflowError):return None


def _snapshot_shape(en,s):
    if (type(s) is not Snapshot or not opaque(s.host_epoch) or not all(integer(x,1) for x in (s.seq,s.mono_ms,s.wall_ms))
      or not digest(s.executable_sha256) or s.executable_sha256!=en.native.usbipd_executable_sha256 or s.transport_fingerprint!=en.transport_fingerprint
      or s.inventory_complete is not True or s.policy_complete is not True or not integer(s.policy_unknown_rows,0,0) or not integer(s.applicable_autobind_allows,0,0)
      or not digest(s.policy_fingerprint) or s.rfid_absent is not True or type(s.owner_healthy) is not bool or type(s.roles) is not tuple or len(s.roles)!=3
      or type(s.shares) is not tuple or len(s.shares)>MAX_ROWS or (s.current_owner_key is None)!=(s.current_owner_generation is None)
      or s.current_owner_key is not None and (not digest(s.current_owner_key) or not integer(s.current_owner_generation,1))):return False
    specs=en.role_specs();rows={};buses=set();roles={}
    for r in s.roles:
        if (type(r) is not CurrentRole or r.role not in CHAIN or r.role in roles or (r.original_instance,r.location_fingerprint)!=specs[r.role]
          or r.state not in ('absent','original','stub') or r.exact is not True or not integer(r.claims,0,1) or r.forced is not None and type(r.forced) is not bool):return False
        if r.state=='absent':
            if r.bus_id is not None or r.persisted_guid is not None or r.claims or r.forced is True:return False
        elif not bus(r.bus_id) or r.bus_id in buses or r.forced is not False or r.persisted_guid is not None and not guid(r.persisted_guid) or r.claims and r.persisted_guid is None:return False
        else:buses.add(r.bus_id)
        roles[r.role]=r
    all_instances={x[0] for x in specs.values()};all_locs={x[1] for x in specs.values()}
    for row in s.shares:
        if (type(row) is not ShareRow or not guid(row.guid) or row.guid in rows or not digest(row.original_instance) or row.location_fingerprint is not None and not digest(row.location_fingerprint)
          or row.scope not in ('enrolled','foreign') or type(row.foreign_attested) is not bool or row.current_bus is not None and not bus(row.current_bus)
          or not integer(row.claims,0,1) or row.claims and row.current_bus is None or row.forced is not None and type(row.forced) is not bool):return False
        if row.scope=='foreign':
            if row.foreign_attested is not True or row.original_instance in all_instances or row.location_fingerprint in all_locs or row.current_bus in buses:return False
        else:
            if row.foreign_attested is not False or row.original_instance not in all_instances or row.forced is not False:return False
            r=next(z for z in roles.values() if z.original_instance==row.original_instance)
            if row.location_fingerprint not in (None,r.location_fingerprint) or row.current_bus is not None and (row.current_bus!=r.bus_id or row.guid!=r.persisted_guid or row.claims!=r.claims or row.location_fingerprint!=r.location_fingerprint):return False
            if row.current_bus is None and row.claims:return False
        rows[row.guid]=row
    for r in roles.values():
        if r.persisted_guid is not None:
            x=rows.get(r.persisted_guid)
            if x is None or x.scope!='enrolled' or x.current_bus!=r.bus_id or x.claims!=r.claims or x.original_instance!=r.original_instance:return False
    return True


def _clock(v,s):
    if type(v) is not ReadbackVerifiers or not callable(v.clock):return None
    try:
        t=v.clock()
        if type(t) is not tuple or len(t)!=2 or not all(integer(x,1) for x in t):return None
        mono,wall=t;a=mono-s.mono_ms;b=wall-s.wall_ms
        return t if 0<=a<=TTL and 0<=b<=TTL and abs(a-b)<=2000 else None
    except (OSError,ValueError,TypeError,RuntimeError,AttributeError):return None


def _trusted(en,s,v):
    if type(en) is not Enrollment or not en.valid() or type(v) is not ReadbackVerifiers or not callable(v.native) or not _snapshot_shape(en,s) or _clock(v,s) is None:return False
    try:return v.native(en,s) is True and _clock(v,s) is not None
    except (OSError,ValueError,TypeError,RuntimeError,AttributeError):return False


def _topology(s):return {x.role:x for x in s.roles}
def _shares(s):return {x.guid:x for x in s.shares if x.scope=='enrolled'}
def _foreign(s):return sha(sorted((asdict(x) for x in s.shares if x.scope=='foreign'),key=lambda x:x['guid']))
def _foreign_counts(s):
    rows=[x for x in s.shares if x.scope=='foreign'];return len(rows),sum(x.claims for x in rows)
def _share_digest(r):return sha(dict(guid=r.guid,original_instance=r.original_instance))
def snapshot_fingerprint(s):
    # Bind the complete exact private normalized inventory AND the actual
    # upstream exact native observation (when present) to this signed fence.
    # Only this digest, not raw native/device identifiers, is shared as a pin.
    if type(s) is not Snapshot:raise ValueError('claim_snapshot_shape')
    return sha(asdict(s))
def _later(a,b,minimum=1):return a.host_epoch==b.host_epoch and a.seq>b.seq and minimum<=a.mono_ms-b.mono_ms<=TTL and minimum<=a.wall_ms-b.wall_ms<=TTL and abs((a.mono_ms-b.mono_ms)-(a.wall_ms-b.wall_ms))<=2000


def _healthy(en,s,v):
    if not _trusted(en,s,v) or s.owner_healthy is not True or not digest(s.current_owner_key) or not integer(s.current_owner_generation,1):return None
    roles=_topology(s);rows=_shares(s)
    if len(rows)!=3:return None # historical exact same enrolled instance aliases deny
    mapping={}
    for role in CHAIN:
        r=roles[role];row=rows.get(r.persisted_guid)
        if r.state not in ('original','stub') or r.claims!=1 or r.forced is not False or row is None:return None
        mapping[role]=dict(guid=row.guid,instance=r.original_instance,location=r.location_fingerprint,share_fingerprint=_share_digest(row))
    return mapping if len({x['guid'] for x in mapping.values()})==3 else None


def initial(en):return dict(v=1,enrollment=en.fingerprint(),highwater=0,generation_highwater=0,baseline=None,incident=None,history=[])


def _baseline(first,second,en,v):
    a=_healthy(en,first,v);b=_healthy(en,second,v)
    if a is None or a!=b or not _later(second,first,SEP) or _foreign(first)!=_foreign(second) or first.policy_fingerprint!=second.policy_fingerprint or first.current_owner_key!=second.current_owner_key or first.current_owner_generation!=second.current_owner_generation:return None
    return dict(host_epoch=second.host_epoch,seq=second.seq,mono_ms=second.mono_ms,wall_ms=second.wall_ms,owner=second.current_owner_key,owner_generation=second.current_owner_generation,roles=b,foreign=_foreign(second),policy=second.policy_fingerprint)


def capture_baseline(s,first,second,en,v):
    if not valid_state(s,en) or s['incident'] is not None:raise ValueError('claim_baseline_busy')
    base=_baseline(first,second,en,v)
    if base is None:raise ValueError('healthy_baseline_unproved')
    old=s['baseline']
    if old is not None and (base['host_epoch']!=old['host_epoch'] or base['seq']<=old['seq'] or base['mono_ms']<=old['mono_ms'] or base['wall_ms']<=old['wall_ms']):raise ValueError('baseline_replay_or_boot_reconciliation_required')
    # A new current share GUID must be independently requalified by two fresh
    # current healthy native observations; old incident can never be discarded.
    return {**copy.deepcopy(s),'baseline':base}


def _guardian(en,s,envelope,key,v,operation,baseline):
    if not (_trusted(en,s,v) and en.ingress_commissioned and en.route_tests==q.MANDATORY_ROUTE_TESTS and type(key) is bytes and len(key)==32 and digest(en.guardian_key_sha256) and hmac.compare_digest(hashlib.sha256(key).hexdigest(),en.guardian_key_sha256) and callable(v.guardian)):return None
    now=_clock(v,s);p=verify(envelope,key)
    try:bound=p is not None and type(baseline) is dict and p.baseline_fingerprint==sha(baseline) and p.snapshot_fingerprint==snapshot_fingerprint(s)
    except (ValueError,TypeError,AttributeError,RecursionError,OverflowError,UnicodeError):bound=False
    if (not bound or now is None or p is None or p.operation!=operation or p.enrollment_fingerprint!=en.fingerprint() or p.host_epoch!=s.host_epoch or p.observed_seq!=s.seq
      or not p.issued_mono_ms<=now[0]<p.expires_mono_ms or abs(p.issued_mono_ms-s.mono_ms)>TTL or not p.barrier_closed_since_ms<s.mono_ms
      or not all(getattr(p,k) is True for k in ('durable_ack','attach_dispatch_exclusive','old_guest_egress_impossible','prior_protected_clear'))
      or (p.actual_ingress_closed is not True or p.admission_closed is not True) and operation!='close_handoff'
      or p.current_protected is True):return None
    # Unknown current visit is allowed ONLY during exact all-absent claim
    # quarantine, with separately qualified actual hardware output inhibition.
    if p.current_protected is None and (operation!='clear_absent' or not (p.independent_output_inhibition and p.output_qualification_verified)):return None
    if operation!='clear_absent' and (not p.old_guest_cleanup_complete or not digest(p.new_owner_key) or p.new_owner_key==p.owner_key or not integer(p.new_owner_generation,1)):return None
    if operation in ('restore_hid','restore_remaining') and (not p.independent_output_inhibition or not p.output_qualification_verified or not p.rebind_dark_permit):return None
    if operation=='restore_remaining' and (not p.staged_hid_only or not p.staged_hid_onhook or not p.staged_hid_probe_closed or not integer(p.staged_hid_mono_ms,1) or not 0<=now[0]-p.staged_hid_mono_ms<=HOOK_TTL):return None
    if operation=='close_handoff' and (not p.full_handoff_verified or p.actual_ingress_closed is not False or p.admission_closed is not False):return None
    try:trusted=v.guardian(en,p) is True
    except (OSError,ValueError,AttributeError,RuntimeError,TypeError):trusted=False
    current=_clock(v,s)
    return p if trusted and current is not None and current[0]<p.expires_mono_ms and (operation!='restore_remaining' or 0<=current[0]-p.staged_hid_mono_ms<=HOOK_TTL) else None


def _absent(en,s,now):return type(s.native) is u.Observation and integer(now,1) and u.eligible(en.native,s.native,now) and all(r.state=='absent' and r.claims==0 and r.persisted_guid is None for r in s.roles)
def _scope(s,base,en):
    fc,claims=_foreign_counts(s)
    return _foreign(s)==base['foreign'] and s.policy_fingerprint==base['policy'] and (en.enforcement_scope!='dedicated_usbipd_ingress' or fc==claims==0)

def _old_matches(s,base,remain):
    rows=_shares(s);expected={base['roles'][r]['guid']:base['roles'][r] for r in remain}
    if set(rows)!=set(expected):return False
    return all(x.original_instance==expected[k]['instance'] and x.location_fingerprint in (None,expected[k]['location']) and x.current_bus is None and x.claims==0 and x.forced is False and _share_digest(x)==expected[k]['share_fingerprint'] for k,x in rows.items())

def _marks():return {r:'waiting' for r in CHAIN}

def begin(s,en,obs,witness,key,v):
    if not valid_state(s,en) or s['incident'] is not None or s['baseline'] is None:raise ValueError('claim_incident_busy')
    b=s['baseline'];p=_guardian(en,obs,witness,key,v,'clear_absent',b)
    if (p is None or p.incident<=s['highwater'] or p.generation<=s['generation_highwater'] or p.owner_key!=b['owner'] or p.old_owner_generation!=b['owner_generation'] or obs.host_epoch!=b['host_epoch'] or obs.seq<=b['seq'] or obs.mono_ms<=b['mono_ms'] or obs.wall_ms<=b['wall_ms']
      or not _scope(obs,b,en) or not _absent(en,obs,_now(v,obs)) or not _old_matches(obs,b,CHAIN)):raise ValueError('exact_absent_claim_quarantine_unproved')
    n=copy.deepcopy(s);n['highwater']=p.incident;n['generation_highwater']=p.generation;n['incident']=dict(ordinal=p.incident,epoch=p.host_epoch,generation=p.generation,owner=p.owner_key,fence=p.fence_fingerprint,barrier_since=p.barrier_closed_since_ms,
        phase='clearing',clear=_marks(),restore=_marks(),removed={},restored={},pending=None,old_owner_generation=p.old_owner_generation,used_nonces=[],last_seq=obs.seq,last_mono=obs.mono_ms,last_wall=obs.wall_ms,
        first_unshare=None,last_unshare_confirmed=None,empty_count=0,empty_last=0,new_owner=None,new_owner_generation=None)
    return n


def _current(n,p,obs):
    return (p is not None and (p.host_epoch,p.incident,p.generation,p.owner_key,p.old_owner_generation,p.fence_fingerprint,p.barrier_closed_since_ms)==(n['epoch'],n['ordinal'],n['generation'],n['owner'],n['old_owner_generation'],n['fence'],n['barrier_since'])
      and obs.seq>n['last_seq'] and obs.mono_ms>n['last_mono'] and obs.wall_ms>n['last_wall'] and abs((obs.mono_ms-n['last_mono'])-(obs.wall_ms-n['last_wall']))<=2000)

def _now(v,obs):
    t=_clock(v,obs)
    return t[0] if t is not None else None

def _record(n,obs):n.update(last_seq=obs.seq,last_mono=obs.mono_ms,last_wall=obs.wall_ms)
def _remain(n):return [r for r in CHAIN if n['clear'][r]!='verified']
def _restore_scope(n,s,base,en,*,adding=None):
    if not _scope(s,base,en):return False
    roles=_topology(s);rows=_shares(s);expected={x['guid']:k for k,x in n['restored'].items()}
    # Only HID may have a staged independently owned read before remaining
    # shares are restored. Lighting/audio claims stay absent throughout.
    if any(r.state=='absent' or r.state=='stub' and k!='hid' or k!='hid' and r.claims for k,r in roles.items()):return False
    if s.current_owner_key is not None and (s.current_owner_key,s.current_owner_generation)!=(n['new_owner'],n['new_owner_generation']):return False
    if any(r.claims for r in roles.values()) and (s.current_owner_key,s.current_owner_generation)!=(n['new_owner'],n['new_owner_generation']):return False
    for k,r in roles.items():
        if k not in n['restored'] and k!=adding and (r.state!='original' or r.persisted_guid is not None or r.claims):return False
        if k in n['restored'] and (r.persisted_guid!=n['restored'][k]['guid'] or r.forced is not False):return False
    if adding is not None:
        x=roles[adding];z=rows.get(x.persisted_guid)
        if x.state!='original' or x.claims or x.forced is not False or z is None or z.guid in expected:return False
        expected[z.guid]=adding
    return set(rows)==set(expected) and all(rows[g].original_instance==roles[r].original_instance and rows[g].location_fingerprint==roles[r].location_fingerprint and rows[g].current_bus==roles[r].bus_id and rows[g].forced is False for g,r in expected.items())


def start_restore(state,en,obs,witness,key,v):
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];b=s['baseline'];p=_guardian(en,obs,witness,key,v,'restore_hid',b)
    if n is None or n['phase']!='quarantined' or n['pending'] is not None or not _current(n,p,obs) or p.new_owner_generation<=b['owner_generation']:raise ValueError('returned_exact_detached_branch_unproved')
    trial=copy.deepcopy(n);trial.update(new_owner=p.new_owner_key,new_owner_generation=p.new_owner_generation)
    if type(obs.native) is not u.Observation or not u.enumerated(en.native,obs.native,_now(v,obs) or MAX_INT) or not _restore_scope(trial,obs,b,en):raise ValueError('returned_exact_detached_branch_unproved')
    n.update(phase='restore_hid',new_owner=p.new_owner_key,new_owner_generation=p.new_owner_generation);_record(n,obs);return s


def _op(n):return {'clearing':'clear_absent','restore_hid':'restore_hid','restore_remaining':'restore_remaining'}.get(n['phase'])
def _same_new(n,p):return (n['new_owner'],n['new_owner_generation'])==(p.new_owner_key,p.new_owner_generation)

def _target(n,b,en,obs,p,now):
    op=_op(n)
    if op=='clear_absent':
        if not _scope(obs,b,en) or not _absent(en,obs,now) or not _old_matches(obs,b,_remain(n)):return None
        role=next((r for r in CHAIN if n['clear'][r]=='waiting'),None)
        return ('unbind_absent_guid',role,b['roles'][role]['guid'],None) if role else None
    if op in ('restore_hid','restore_remaining'):
        if not _same_new(n,p) or not _restore_scope(n,obs,b,en):return None
        allowed=('hid',) if op=='restore_hid' else ('lighting','audio')
        role=next((r for r in allowed if n['restore'][r]=='waiting'),None)
        if role:
            r=_topology(obs)[role]
            if r.state=='original' and r.claims==0 and r.persisted_guid is None and r.forced is False:return ('bind_original_nonforce',role,None,r.bus_id)
    return None


def reserve_next(state,en,obs,witness,key,v):
    """Write-ahead private plan. Caller must durably persist before final check."""
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];b=s['baseline'];op=_op(n) if n else None
    p=_guardian(en,obs,witness,key,v,op,b) if op else None
    if n is None or n['pending'] is not None or not _current(n,p,obs) or p.nonce in n['used_nonces'] or any(sha(p.nonce) in h0['nonce_hashes'] for h0 in s['history']):raise ValueError('claim_reservation_unproved')
    target=_target(n,b,en,obs,p,_now(v,obs))
    if target is None:raise ValueError('no_exact_claim_action')
    action,role,g,busid=target;lane='clear' if action=='unbind_absent_guid' else 'restore'
    rec=dict(action=action,role=role,guid=g,bus_id=busid,ordinal=n['ordinal'],nonce=p.nonce,observed_seq=obs.seq,authorized_mono=None,authorized_until=None,command=None)
    rec['id']=sha({k:z for k,z in rec.items() if k!='command'});n[lane][role]='reserved';n['used_nonces'].append(p.nonce);n['pending']=rec;_record(n,obs)
    return s,copy.deepcopy(rec)


def final_preflight(state,reservation,en,obs,witness,key,v):
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];b=s['baseline'];op=_op(n) if n else None
    if n is None or n['pending']!=reservation or reservation['authorized_mono'] is not None or not op:raise ValueError('claim_final_reservation_not_current')
    lane='clear' if reservation['action']=='unbind_absent_guid' else 'restore';role=reservation['role']
    def deny():
        # A failed final recheck consumes this one reservation. Do not retry
        # the same action if the hardware, epoch or guard later looks better.
        n[lane][role]='uncertain';n['phase']='reconciliation_required';return s,None
    p=_guardian(en,obs,witness,key,v,op,b)
    if not _current(n,p,obs) or p.nonce!=reservation['nonce']:return deny()
    trial=copy.deepcopy(n);trial[lane][role]='waiting'
    if _target(trial,b,en,obs,p,_now(v,obs))!=(reservation['action'],role,reservation['guid'],reservation['bus_id']):return deny()
    now=_now(v,obs)
    if now is None or now>=p.expires_mono_ms:return deny()
    n['pending']['authorized_mono']=now;n['pending']['authorized_until']=p.expires_mono_ms;n[lane][role]='authorized';_record(n,obs)
    return s,copy.deepcopy(n['pending'])


def finish(state,authorized,receipt,en,verify_command):
    """Only exact current returned command is recorded. No retry on uncertainty."""
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident']
    if n is None or n['pending']!=authorized or not integer(authorized['authorized_mono'],1) or authorized['command'] is not None:raise ValueError('claim_dispatch_not_current')
    lane='clear' if authorized['action']=='unbind_absent_guid' else 'restore';role=authorized['role']
    ok=(type(receipt) is CommandReceipt and receipt.action_id==authorized['id'] and receipt.attempted is True and integer(receipt.started_mono_ms,authorized['authorized_mono']) and receipt.started_mono_ms<authorized['authorized_until']
        and integer(receipt.returned_mono_ms,receipt.started_mono_ms,receipt.started_mono_ms+20_000) and type(receipt.exit_code) is int and receipt.exit_code==0 and callable(verify_command))
    if ok:
        try:ok=verify_command(authorized,receipt) is True
        except (OSError,ValueError,TypeError,RuntimeError,AttributeError):ok=False
    if not ok:n[lane][role]='uncertain';n['phase']='reconciliation_required';return s
    n['pending']['command']=dict(start=receipt.started_mono_ms,returned=receipt.returned_mono_ms);n[lane][role]='returned'
    if lane=='clear' and n['first_unshare'] is None:n['first_unshare']=receipt.started_mono_ms
    return s


def verify_action(state,en,obs,witness,key,v):
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];b=s['baseline'];op=_op(n) if n else None;p=_guardian(en,obs,witness,key,v,op,b) if op else None
    r=n['pending'] if n else None
    if r is None or r['command'] is None or not _current(n,p,obs) or p.nonce!=r['nonce'] or obs.mono_ms<r['command']['returned']:raise ValueError('command_readback_unproved')
    role=r['role'];lane='clear' if r['action']=='unbind_absent_guid' else 'restore';ok=False
    if lane=='clear':
        ok=_scope(obs,b,en) and _absent(en,obs,_now(v,obs)) and _old_matches(obs,b,[x for x in _remain(n) if x!=role])
    else:
        ok=_same_new(n,p) and _restore_scope(n,obs,b,en,adding=role)
        rr=_topology(obs)[role]
        if ok:ok=rr.bus_id==r['bus_id'] and guid(rr.persisted_guid)
    if not ok:n['phase']='reconciliation_required';n[lane][role]='uncertain';return s
    n[lane][role]='verified';n['pending']=None;_record(n,obs)
    proof=dict(action_id=r['id'],nonce=r['nonce'],started=r['command']['start'],returned=r['command']['returned'],confirmed_seq=obs.seq,confirmed_mono=obs.mono_ms)
    if lane=='clear':
        n['last_unshare_confirmed']=obs.mono_ms;n['removed'][role]=dict(**proof,guid=r['guid'],share_fingerprint=b['roles'][role]['share_fingerprint'])
    else:
        n['restored'][role]=dict(**proof,guid=rr.persisted_guid,share_fingerprint=_share_digest(_shares(obs)[rr.persisted_guid]),bus_id=rr.bus_id)
        if role=='hid':n['phase']='restore_remaining'
        if all(x=='verified' for x in n['restore'].values()):n['phase']='shares_restored'
    return s


def verify_empty(state,en,obs,witness,key,v):
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];b=s['baseline'];p=_guardian(en,obs,witness,key,v,'clear_absent',b)
    if n is None or n['phase']!='clearing' or n['pending'] is not None or any(x!='verified' for x in n['clear'].values()) or not _current(n,p,obs):raise ValueError('empty_quarantine_unproved')
    if not (_scope(obs,b,en) and _absent(en,obs,_now(v,obs)) and _old_matches(obs,b,())):n['phase']='reconciliation_required';return s
    if n['empty_count']==0 or obs.mono_ms-n['empty_last']>=SEP:n['empty_count']+=1;n['empty_last']=obs.mono_ms
    _record(n,obs)
    if n['empty_count']>=2:n['phase']='quarantined'
    return s


def guardian_review(state,en,obs,witness,key,v):
    """Actual separate quarantine contract assessment, NEVER native reset authority."""
    if not valid_state(state,en):return state,q.Assessment(False,'claim_state_invalid')
    n=state['incident'];b=state['baseline'];p=_guardian(en,obs,witness,key,v,'clear_absent',b)
    if (n is None or n['phase']!='quarantined' or not _current(n,p,obs) or not _scope(obs,b,en) or not _absent(en,obs,_now(v,obs)) or not _old_matches(obs,b,())):return state,q.Assessment(False,'current_empty_claim_quarantine_unproved')
    # Physical output qualification is independently supplied and signed, not
    # inferred from exact GUID removal, empty USB/IP or closed ingress.
    roles=tuple(q.EnrolledRole(r,b['roles'][r]['instance'],(b['roles'][r]['share_fingerprint'],)) for r in CHAIN)
    # q.Commissioning exact constructor fields are used below via keywords to
    # avoid any positional ambiguity when the existing contract evolves.
    now=_clock(v,obs)
    if now is None:return state,q.Assessment(False,'stale_native_readback')
    s=copy.deepcopy(state);_record(s['incident'],obs)
    return s,_review_exact(n,b,en,obs,p,roles,now[0])


def _review_exact(n,b,en,obs,p,roles,now):
    commissioning=q.Commissioning(enabled=True,host=en.host,branch=en.native.fingerprint(),guardian_source=en.guardian_source,transport_fingerprint=en.transport_fingerprint,enforcement_scope=en.enforcement_scope,role_inventory=roles,proof_sha256=en.commissioning_proof_sha256,route_tests=en.route_tests,actual_independent_output_inhibition_qualified=p.output_qualification_verified)
    rows=tuple(q.RoleReadback(role=r.role,native_instance=r.native_instance,native_absent=True,usbip_claim_count=0,current_persisted_share_fingerprints=(),prior_persisted_share_fingerprints=r.known_share_fingerprints,removed_share_fingerprints=r.known_share_fingerprints,relevant_auto_bind_allow_count=0) for r in roles)
    fc,claims=_foreign_counts(obs)
    current=q.QuarantineReadback(host=en.host,branch=en.native.fingerprint(),guardian_source=en.guardian_source,transport_fingerprint=en.transport_fingerprint,commissioned_proof_sha256=en.commissioning_proof_sha256,host_epoch=obs.host_epoch,sequence=obs.seq,monotonic_ms=obs.mono_ms,
        barrier_closed_ms=n['barrier_since'],first_unshare_ms=n['first_unshare'],last_unshare_confirmed_ms=n['last_unshare_confirmed'],enforcement_scope=en.enforcement_scope,inventory_complete=True,relevant_policy_inventory_complete=True,actual_native_barrier_closed=p.actual_ingress_closed,actual_output_inhibited=p.independent_output_inhibition,durable_attach_admission_fence=p.durable_ack,old_guest_egress_impossible=p.old_guest_egress_impossible,current_branch_exact=True,roles=rows,foreign_share_count=fc,foreign_current_claim_count=claims,foreign_inventory_unchanged=True,unresolved_prior_protected=not p.prior_protected_clear,current_protected=p.current_protected)
    return q.assess(commissioning,current,independent_signature_verified=True,actual_commissioning_verified=True,host_epoch=obs.host_epoch,now_monotonic_ms=now,previous_verified_sequence=n['last_seq'])


def status(s,en):
    if not valid_state(s,en):return dict(phase='reconciliation_required',reason='invalid_ledger',actuator_authorized=False,guest_admission_authorized=False)
    n=s['incident']
    return dict(v=1,phase=n['phase'] if n else 'observe',incident=n['ordinal'] if n else None,baseline_observed=s['baseline'] is not None,
        removals_verified=sum(v=='verified' for v in n['clear'].values()) if n else 0,shares_restored=sum(v=='verified' for v in n['restore'].values()) if n else 0,
        actuator_authorized=False,guest_admission_authorized=False,automatic_attach=False,hardware_dark_attested=False,executor_available=False)


def close_after_handoff(state,en,first,second,witness,key,v):
    """Ledger-only completion after actual external admission/handoff proof.

    This cannot open ingress, attach a device or admit a visit. Both actual
    healthy samples must be the same new authorized owner and exact newly
    confirmed shares. No automatic closure after mere share restoration.
    """
    if not valid_state(state,en):raise ValueError('claim_state')
    s=copy.deepcopy(state);n=s['incident'];old=s['baseline'];p=_guardian(en,second,witness,key,v,'close_handoff',old)
    new=_baseline(first,second,en,v)
    if (n is None or n['phase']!='shares_restored' or n['pending'] is not None or not _current(n,p,second) or not _same_new(n,p) or new is None
      or (new['owner'],new['owner_generation'])!=(n['new_owner'],n['new_owner_generation']) or new['foreign']!=old['foreign'] or new['policy']!=old['policy']
      or any(new['roles'][r]['guid']!=n['restored'][r]['guid'] or new['roles'][r]['share_fingerprint']!=n['restored'][r]['share_fingerprint'] for r in CHAIN)):raise ValueError('verified_external_handoff_unproved')
    s['history']=(s['history']+[dict(ordinal=n['ordinal'],generation=n['generation'],epoch=n['epoch'],wall_ms=second.wall_ms,removed=len(n['removed']),restored=len(n['restored']),nonce_hashes=[sha(x) for x in n['used_nonces']])])[-MAX_HISTORY:]
    s['baseline']=new;s['incident']=None;return s


def valid_state(s,en):
    """Closed private durable ledger. Missing/malformed cannot rearm a budget."""
    try:
        if type(s) is not dict or set(s)!={'v','enrollment','highwater','generation_highwater','baseline','incident','history'} or type(s['v']) is not int or s['v']!=1 or s['enrollment']!=en.fingerprint() or not integer(s['highwater']) or not integer(s['generation_highwater']):return False
        base=s['baseline'];hist=s['history'];n=s['incident']
        if type(hist) is not list or len(hist)>MAX_HISTORY:return False
        prev=prev_generation=0;recent_nonces=set()
        for x in hist:
            if type(x) is not dict or set(x)!={'ordinal','generation','epoch','wall_ms','removed','restored','nonce_hashes'} or not integer(x['ordinal'],prev+1,s['highwater']) or not integer(x['generation'],prev_generation+1,s['generation_highwater']) or not opaque(x['epoch']) or not integer(x['wall_ms'],1) or type(x['removed']) is not int or x['removed']!=3 or type(x['restored']) is not int or x['restored']!=3:return False
            if type(x['nonce_hashes']) is not list or len(x['nonce_hashes'])!=6 or any(not digest(z) or z in recent_nonces for z in x['nonce_hashes']) or len(set(x['nonce_hashes']))!=6:return False
            recent_nonces.update(x['nonce_hashes']);prev=x['ordinal'];prev_generation=x['generation']
        if base is None:return s['highwater']==s['generation_highwater']==0 and n is None and not hist
        if (type(base) is not dict or set(base)!={'host_epoch','seq','mono_ms','wall_ms','owner','owner_generation','roles','foreign','policy'} or not opaque(base['host_epoch']) or not all(integer(base[k],1) for k in ('seq','mono_ms','wall_ms','owner_generation')) or not all(digest(base[k]) for k in ('owner','foreign','policy')) or type(base['roles']) is not dict or set(base['roles'])!=set(CHAIN)):return False
        specs=en.role_specs();seen=set()
        for role,r in base['roles'].items():
            if type(r) is not dict or set(r)!={'guid','instance','location','share_fingerprint'} or not guid(r['guid']) or r['guid'] in seen or (r['instance'],r['location'])!=specs[role] or r['share_fingerprint']!=sha(dict(guid=r['guid'],original_instance=r['instance'])):return False
            seen.add(r['guid'])
        if n is None:return (s['highwater']==s['generation_highwater']==0 and not hist or prev==s['highwater'] and prev_generation==s['generation_highwater'] and bool(hist))
        keys={'ordinal','epoch','generation','owner','old_owner_generation','fence','barrier_since','phase','clear','restore','removed','restored','pending','used_nonces','last_seq','last_mono','last_wall','first_unshare','last_unshare_confirmed','empty_count','empty_last','new_owner','new_owner_generation'}
        if (type(n) is not dict or set(n)!=keys or n['ordinal']!=s['highwater'] or n['generation']!=s['generation_highwater'] or not integer(n['generation'],prev_generation+1) or not integer(n['ordinal'],prev+1) or n['epoch']!=base['host_epoch'] or n['owner']!=base['owner'] or n['old_owner_generation']!=base['owner_generation']
          or not digest(n['fence']) or n['phase'] not in PHASES or not all(integer(n[k],1) for k in ('generation','old_owner_generation','barrier_since','last_seq','last_mono','last_wall')) or n['last_seq']<=base['seq'] or n['last_mono']<=base['mono_ms'] or n['last_wall']<=base['wall_ms'] or n['barrier_since']>=n['last_mono']
          or not integer(n['empty_count'],0,2) or not integer(n['empty_last'],0,n['last_mono']) or (n['empty_count']==0)!=(n['empty_last']==0)
          or (n['new_owner'] is None)!=(n['new_owner_generation'] is None) or n['new_owner'] is not None and (not digest(n['new_owner']) or n['new_owner']==n['owner'] or not integer(n['new_owner_generation'],n['old_owner_generation']+1))):return False
        marks=('waiting','reserved','authorized','returned','verified','uncertain')
        nonces=n['used_nonces']
        if type(nonces) is not list or len(nonces)>6 or any(not opaque(x) or sha(x) in recent_nonces for x in nonces) or len(set(nonces))!=len(nonces):return False
        reserved=[];proof_nonces=[]
        for lane,proof_name in (('clear','removed'),('restore','restored')):
            m=n[lane];proofs=n[proof_name]
            if type(m) is not dict or set(m)!=set(CHAIN) or any(v not in marks for v in m.values()) or type(proofs) is not dict or set(proofs)!={k for k,v in m.items() if v=='verified'}:return False
            for role,r in proofs.items():
                kset={'action_id','nonce','started','returned','confirmed_seq','confirmed_mono','guid','share_fingerprint'}|({'bus_id'} if lane=='restore' else set())
                if (type(r) is not dict or set(r)!=kset or not digest(r['action_id']) or not guid(r['guid']) or not digest(r['share_fingerprint']) or r['nonce'] not in nonces
                  or not integer(r['started'],n['barrier_since']+1,n['last_mono']) or not integer(r['returned'],r['started'],n['last_mono'])
                  or not integer(r['confirmed_mono'],r['returned'],n['last_mono']) or not integer(r['confirmed_seq'],base['seq']+1,n['last_seq'])):return False
                if lane=='clear' and (r['guid']!=base['roles'][role]['guid'] or r['share_fingerprint']!=base['roles'][role]['share_fingerprint']):return False
                if lane=='restore' and (not bus(r['bus_id']) or r['share_fingerprint']!=sha(dict(guid=r['guid'],original_instance=base['roles'][role]['instance']))):return False
                proof_nonces.append(r['nonce'])
            reserved.extend((lane,k,v) for k,v in m.items() if v in ('reserved','authorized','returned','uncertain'))
        if n['removed']:
            a=min(x['started'] for x in n['removed'].values());z=max(x['confirmed_mono'] for x in n['removed'].values())
            if n['first_unshare']!=a or n['last_unshare_confirmed']!=z:return False
        elif n['last_unshare_confirmed'] is not None:return False
        if n['first_unshare'] is not None and not integer(n['first_unshare'],n['barrier_since']+1):return False
        if any(n['restore'][r]!='waiting' for r in CHAIN) and (len(n['removed'])!=3 or n['empty_count']!=2 or n['new_owner'] is None):return False
        if n['phase'] in ('quarantined','restore_hid','restore_remaining','shares_restored') and (len(n['removed'])!=3 or n['empty_count']!=2):return False
        if n['phase'] in ('restore_remaining','shares_restored') and n['restore']['hid']!='verified':return False
        if n['phase']=='shares_restored' and len(n['restored'])!=3:return False
        if n['phase']=='restore_hid' and n['new_owner'] is None:return False
        z=n['pending']
        if z is None:
            if reserved:return False
        else:
            if type(z) is not dict or set(z)!={'action','role','guid','bus_id','ordinal','nonce','observed_seq','authorized_mono','authorized_until','command','id'} or z['role'] not in CHAIN or z['ordinal']!=n['ordinal'] or z['nonce'] not in nonces or not integer(z['observed_seq'],base['seq']+1,n['last_seq']) or not digest(z['id']):return False
            lane='clear' if z['action']=='unbind_absent_guid' else 'restore' if z['action']=='bind_original_nonforce' else None
            if lane is None or len(reserved)!=1 or reserved[0][:2]!=(lane,z['role']):return False
            if lane=='clear' and (z['guid']!=base['roles'][z['role']]['guid'] or z['bus_id'] is not None) or lane=='restore' and (z['guid'] is not None or not bus(z['bus_id'])):return False
            unsigned={k:v for k,v in z.items() if k not in ('id','command')};unsigned['authorized_mono']=None;unsigned['authorized_until']=None
            if z['id']!=sha(unsigned):return False
            mark=reserved[0][2];auth=z['authorized_mono'];until=z['authorized_until'];cmd=z['command']
            if mark=='reserved' and (auth is not None or until is not None or cmd is not None) or mark in ('authorized','returned') and not (integer(auth,1,n['last_mono']+TTL) and integer(until,auth+1,auth+TTL)):return False
            if cmd is not None and (type(cmd) is not dict or set(cmd)!={'start','returned'} or not integer(auth,1) or not integer(cmd['start'],auth,until-1) or not integer(cmd['returned'],cmd['start'],cmd['start']+20000)):return False
            if mark=='authorized' and cmd is not None or mark=='returned' and cmd is None:return False
            proof_nonces.append(z['nonce'])
        if len(set(proof_nonces))!=len(proof_nonces) or set(proof_nonces)!=set(nonces):return False
        return True
    except (TypeError,KeyError,AttributeError,ValueError,RecursionError):return False


class Journal:
    """Single private writer. Explicit provisioning only, no runtime reset.

    Existing dispatcher supplies actual native protected ACL reader on Windows.
    Portable tests use only temporary private directories. No action runner.
    """
    def __init__(self,path,en,guard=None):
        self.path=store.private_dir(path);self.en=en;self.guard=guard;self.lock=None
        if os.name=='nt' and not callable(guard):raise ValueError('native_private_guard_required')
    def _checked(self,path,directory=False):
        if directory:store.private_dir(path)
        else:store.file_info(path)
        if self.guard is not None and self.guard(path,directory) is not True:raise ValueError('private_claim_ledger_denied')
    def __enter__(self):
        self._checked(self.path,True);self.lock=store.Ledger(self.path);self.lock.__enter__()
        try:self._checked(self.path/self.lock.lock_name)
        except BaseException:self.lock.__exit__();self.lock=None;raise
        return self
    def __exit__(self,*args):
        if self.lock:self.lock.__exit__(*args);self.lock=None
    def _create(self,p,data):
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_BINARY',0),0o600)
        with os.fdopen(fd,'wb') as f:f.write(canonical(data));f.flush();os.fsync(f.fileno())
        self._checked(p)
        if os.name!='nt':
            d=os.open(self.path,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
            try:os.fsync(d)
            finally:os.close(d)
    def _marker(self):return dict(v=1,enrollment=self.en.fingerprint(),create_once=True)
    def provision_new(self):
        if not self.lock:raise ValueError('private_claim_writer_required')
        # Reserve commissioning before ledger creation. Crash/missing ledger
        # with marker left behind is an explicit reconciliation, never reset.
        if (self.path/JOURNAL).exists():raise FileExistsError('claim_ledger_exists')
        self._create(self.path/COMMISSION_MARKER,self._marker())
        self._create(self.path/JOURNAL,initial(self.en))
    def load(self):
        if not self.lock:raise ValueError('private_claim_writer_required')
        self._checked(self.path/COMMISSION_MARKER)
        if store.read_json(self.path/COMMISSION_MARKER)!=self._marker():raise ValueError('claim_commissioning_marker_invalid')
        self._checked(self.path/JOURNAL);s=store.read_json(self.path/JOURNAL)
        if not valid_state(s,self.en):raise ValueError('claim_ledger_invalid')
        return s
    def persist(self,before,after):
        if self.load()!=before or not valid_state(after,self.en):raise ValueError('claim_ledger_changed')
        # Never roll back durable highwater, incident sequence or a spent nonce.
        if after['highwater']<before['highwater'] or after['generation_highwater']<before['generation_highwater']:raise ValueError('claim_ledger_replay')
        x=before['incident'];y=after['incident']
        if x and y:
            if (before['baseline']!=after['baseline'] or after['history']!=before['history'] or after['highwater']!=before['highwater'] or after['generation_highwater']!=before['generation_highwater'] or any(x[k]!=y[k] for k in ('ordinal','epoch','generation','owner','old_owner_generation','fence','barrier_since'))
                or y['last_seq']<x['last_seq'] or y['last_mono']<x['last_mono'] or y['last_wall']<x['last_wall'] or y['used_nonces'][:len(x['used_nonces'])]!=x['used_nonces']):raise ValueError('claim_reservation_replay')
            phases={'clearing':('clearing','quarantined','reconciliation_required'),'quarantined':('quarantined','restore_hid'),'restore_hid':('restore_hid','restore_remaining','reconciliation_required'),'restore_remaining':('restore_remaining','shares_restored','reconciliation_required'),'shares_restored':('shares_restored',),'reconciliation_required':('reconciliation_required',)}
            allowed={'waiting':('waiting','reserved'),'reserved':('reserved','authorized','uncertain'),'authorized':('authorized','returned','uncertain'),'returned':('returned','verified','uncertain'),'verified':('verified',),'uncertain':('uncertain',)}
            if y['phase'] not in phases[x['phase']] or y['empty_count']<x['empty_count']:raise ValueError('claim_phase_replay')
            for lane,proof_name in (('clear','removed'),('restore','restored')):
                if any(y[lane][role] not in allowed[x[lane][role]] for role in CHAIN) or any(y[proof_name].get(k)!=z for k,z in x[proof_name].items()):raise ValueError('claim_action_replay')
            if x['pending'] is not None and y['pending'] is not None and any(x['pending'][k]!=y['pending'][k] for k in ('id','action','role','guid','bus_id','ordinal','nonce','observed_seq')):raise ValueError('claim_reservation_replaced')
            if x['pending'] is not None and y['pending'] is None:
                r=x['pending'];lane='clear' if r['action']=='unbind_absent_guid' else 'restore'
                if x[lane][r['role']]!='returned' or y[lane][r['role']]!='verified':raise ValueError('claim_reservation_released_without_readback')
        elif x and not y:
            if x['phase']!='shares_restored' or x['pending'] is not None or after['highwater']!=before['highwater'] or after['generation_highwater']!=before['generation_highwater'] or not after['history'] or after['history'][-1]['ordinal']!=x['ordinal'] or any(after['baseline']['roles'][r]['guid']!=x['restored'][r]['guid'] for r in CHAIN):raise ValueError('claim_incident_released_without_handoff')
        elif y and (after['baseline']!=before['baseline'] or after['highwater']<=before['highwater'] or after['generation_highwater']<=before['generation_highwater'] or y['phase']!='clearing' or any(z!='waiting' for z in y['clear'].values()) or y['pending'] is not None):raise ValueError('claim_incident_not_initial')
        store.write_json(self.path,JOURNAL,after);self._checked(self.path/JOURNAL)

    # Future exact sole-dispatcher consumers use these write-ahead wrappers;
    # the module itself never invokes native commands. Return only after the
    # exact changed private state has been durably persisted and rechecked.
    def reserve_next(self,obs,witness,key,v):
        old=self.load();new,plan=reserve_next(old,self.en,obs,witness,key,v);self.persist(old,new);return plan
    def final_preflight(self,reservation,obs,witness,key,v):
        old=self.load();new,plan=final_preflight(old,reservation,self.en,obs,witness,key,v);self.persist(old,new);return plan
    def finish(self,authorized,receipt,verify_command):
        old=self.load();new=finish(old,authorized,receipt,self.en,verify_command);self.persist(old,new);return status(new,self.en)
    def verify_action(self,obs,witness,key,v):
        old=self.load();new=verify_action(old,self.en,obs,witness,key,v);self.persist(old,new);return status(new,self.en)
    def review(self,obs,witness,key,v):
        old=self.load();new,assessment=guardian_review(old,self.en,obs,witness,key,v)
        if new!=old:self.persist(old,new)
        return assessment
