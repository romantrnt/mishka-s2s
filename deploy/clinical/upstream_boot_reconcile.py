"""Independent cross-boot native actuator ledger reconciliation, no executor.

The native observer loop nonce is NOT a host boot epoch. A reboot alone does
not resolve a previously reserved or uncertain action or replenish its budget.
No signing CLI or real guardian issuer exists here.
"""
from __future__ import annotations
from dataclasses import dataclass,asdict
import hashlib,hmac,json
from . import host_orchestration as h

DOMAIN=b'MISHKA-UPSTREAM-BOOT-RECONCILE-V1\0'
TTL=5000

@dataclass(frozen=True)
class BootProof:
    enrollment_fingerprint:str
    old_epoch:str
    new_epoch:str
    incident_highwater:int
    generation_highwater:int
    pending_incident:int|None
    latest_nonce_hash:str|None
    first_evidence_sha:str
    second_evidence_sha:str
    policy_state_sha:str
    issued_mono_ms:int
    expires_mono_ms:int
    actual_distinct_os_boot:bool
    independently_attested_new_owner:bool
    old_owners_retired:bool
    output_safety_verified:bool
    prior_protected_clear:bool
    prior_incident_reconciled:bool
    pending_reconciled:bool


def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')
def sha(x):return hashlib.sha256(canonical(x)).hexdigest()

def valid(p):
    return (type(p) is BootProof and all(h.digest(getattr(p,k)) for k in ('enrollment_fingerprint','first_evidence_sha','second_evidence_sha','policy_state_sha'))
        and h.opaque(p.old_epoch) and h.opaque(p.new_epoch) and p.old_epoch!=p.new_epoch
        and h.integer(p.incident_highwater) and h.integer(p.generation_highwater)
        and ((p.incident_highwater==0 and p.generation_highwater==0 and p.latest_nonce_hash is None and p.pending_incident is None)
            or (p.incident_highwater>0 and p.generation_highwater>0 and h.digest(p.latest_nonce_hash) and (p.pending_incident is None or h.integer(p.pending_incident,1,p.incident_highwater))))
        and h.integer(p.issued_mono_ms,1) and h.integer(p.expires_mono_ms,1) and 0<p.expires_mono_ms-p.issued_mono_ms<=TTL
        and all(type(getattr(p,k)) is bool for k in ('actual_distinct_os_boot','independently_attested_new_owner','old_owners_retired','output_safety_verified','prior_protected_clear','prior_incident_reconciled','pending_reconciled')))


def sign(p,key):
    """Explicit synthetic/test or separately commissioned guardian only."""
    if not valid(p) or type(key) is not bytes or len(key)!=32:raise ValueError('invalid_boot_proof')
    data=asdict(p);return {'proof':data,'mac':hmac.new(key,DOMAIN+canonical(data),hashlib.sha256).hexdigest()}


def verify(envelope,key):
    if type(envelope) is not dict or set(envelope)!={'proof','mac'} or not h.digest(envelope['mac']) or type(envelope['proof']) is not dict:return None
    try:
        p=BootProof(**envelope['proof'])
        return p if valid(p) and hmac.compare_digest(sign(p,key)['mac'],envelope['mac']) else None
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,UnicodeError):return None


def healthy_current(e,en,now,wall):
    # Two positive actual source observations. Physical role identity and
    # current guest USB/IP binding are separately measured, not inferred from
    # native enumeration or mere SCM Running. No unproved clear visit.
    if (not h.evidence_valid(e) or not h.integer(now,1) or not h.integer(wall,1) or not 0<=now-e.monotonic_ms<=TTL
        or not 0<=wall-e.wall_ms<=TTL or abs((now-e.monotonic_ms)-(wall-e.wall_ms))>5000 or e.remote_maintenance or h.classify(e)!='healthy'):return False
    needed=(('windows','alive'),('usbipd','reachable'),('wsl_listed','running'),('wsl_shell','responsive'),('guest','fresh'),('core','owned'),('api','ready'),('observer','fresh'),('power','verified'),('visit','clear'),('boot_task','running'))
    if any(h.current(e,getattr(e,k),k,TTL)!=v or now-getattr(e,k).observed_mono_ms>TTL for k,v in needed):return False
    specs={x.role:x.instance_hash for x in en.roles if x.role in h.CHAIN};rows={r.role:r for r in e.roles}
    for role in h.CHAIN:
        r=rows.get(role)
        if (r is None or r.exact_enrolled is not True or r.fingerprint!=specs.get(role) or (r.bus_count,r.attached_count,r.shared_count)!=(1,1,1)
            or h.current(e,r.native,'native_role',TTL)!='present' or h.current(e,r.guest,'guest_role',TTL)!='bound'
            or now-r.native.observed_mono_ms>TTL or now-r.guest.observed_mono_ms>TTL):return False
    return True


def check(en,reset,first,second,policy,envelope,key,verify_policy,now,wall):
    """No inference from health alone. Signed old-ledger-specific proof +
    actual persisted existing host policy closure and two distinct samples.
    `verify_policy` must be actual trusted durable private readback, not UI.
    """
    if (not en.valid() or not en.adapter_enabled or not en.independent_isolation_enrolled or type(key) is not bytes or len(key)!=32
        or not h.digest(en.authority_key_sha256) or not hmac.compare_digest(hashlib.sha256(key).hexdigest(),en.authority_key_sha256)
        or not callable(verify_policy)):return None
    p=verify(envelope,key)
    if p is None or (p.enrollment_fingerprint,p.old_epoch,p.incident_highwater,p.generation_highwater,p.pending_incident,p.latest_nonce_hash)!=reset:return None
    if not all(getattr(p,k) is True for k in ('actual_distinct_os_boot','independently_attested_new_owner','old_owners_retired','output_safety_verified','prior_protected_clear','prior_incident_reconciled')):return None
    if p.pending_reconciled is not (p.pending_incident is not None):return None
    if not (healthy_current(first,en,now,wall) and healthy_current(second,en,now,wall) and first.host_epoch==second.host_epoch==p.new_epoch
        and first.sample_seq<second.sample_seq and h.MIN_SEPARATION<=second.monotonic_ms-first.monotonic_ms<=TTL
        and h.MIN_SEPARATION<=second.wall_ms-first.wall_ms<=TTL and abs((second.wall_ms-first.wall_ms)-(second.monotonic_ms-first.monotonic_ms))<=5000
        and p.second_evidence_sha==h._evidence_sha(second) and p.first_evidence_sha==h._evidence_sha(first)
        and second.monotonic_ms<=p.issued_mono_ms<=now<=p.expires_mono_ms):return None
    try:trusted=verify_policy(policy)
    except (OSError,ValueError,TypeError,RuntimeError,AttributeError):return None
    if (trusted is not True or not h.valid_state(policy) or p.policy_state_sha!=sha(policy)
        or (policy['epoch'],policy['sample_seq'],policy['mono'],policy['wall'],policy['evidence_digest'])!=(second.host_epoch,second.sample_seq,second.monotonic_ms,second.wall_ms,h._evidence_sha(second))
        or policy['incident'] is not None or policy['phase'] not in ('healthy','recovered') or policy['fault']!='healthy' or policy['ordinal']<p.incident_highwater):return None
    comp=policy['completion']
    if p.incident_highwater and (comp is None or comp['kind'] not in ('verified_handoff_open','reconciled_handoff_open') or comp['wall_ms']>second.wall_ms):return None
    # A still-pending old outcome needs a *new boot* reconciliation, not a
    # cached completion from before the unresolved attempt. If the exact old
    # incident already closed, a later healthy natural reboot does not require
    # inventing another failure/handoff; signed prior-incident proof is still
    # bound to the exact highwater and all current owner checks remain strict.
    if p.pending_incident is not None and comp['wall_ms']<second.wall_ms-second.monotonic_ms-TTL:return None
    return p
