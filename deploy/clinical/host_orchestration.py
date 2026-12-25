"""Independent pure host fault classification and fenced orchestration.

Not a new USB owner, no subprocess/device/network access. Native enumeration
only and dedicated WSL termination are distinct advisory action types. An
external, durable guardian/dispatcher must attest its current fence; no
authenticated production issuer or real executor is present in this module.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import copy
import hashlib
import hmac
import json
import re

ROLES=("hid","lighting","audio","rfid")
CHAIN=("hid","lighting","audio")
ACTIONS=("native_upstream_reenumerate","terminate_exact_wsl")
# Existing single-role and Boot recoveries remain separately owned.
FAULTS=("healthy","native_windows_unavailable","usbipd_unavailable","all_roles_lost_code43",
        "all_roles_lost","partial_role_loss","ambiguous_identity","power_unproved",
        "wsl_unavailable","wsl_unresponsive","guest_missing","guest_stale",
        "core_unavailable","api_unreachable","api_auth_failed","api_degraded",
        "observer_stale","boot_task_unavailable","unknown")
PHASES=("unknown","suspect","blocked","escalated","planned","verifying","handoff","healthy","recovered")
REASONS=("initial","healthy","insufficient_samples","clock_changed","source_stale","protected_owner",
         "maintenance_unknown","authority_unenrolled","lease_missing_or_stale","fence_unproved",
         "power_unproved","native_identity_unproved","native_branch_not_exclusive","native_loss_unproved",
         "wsl_scope_unproved","wsl_consumers_unproved","physical_interlock_unproved",
         "existing_role_dispatcher","existing_boot_owner","existing_boot_retry","no_safe_action",
         "attempt_budget","backoff","plan_available","attempt_reserved","final_preflight_denied",
         "await_native_enumeration","native_enumeration_observed","await_new_guest_owner",
         "guest_handoff_only","await_verified_open","reconciliation_required","observer_stale",
         "remote_maintenance","recovered","ledger_invalid")
OUTCOMES=("reserved","blocked_after_reservation","simulated_native_ok","simulated_wsl_ok",
          "simulated_failed","simulated_uncertain","native_enumeration_observed","guest_handoff_only",
          "recovered","reconciled")
LAYER_VALUES={
 "windows":("alive","unavailable","unknown"),
 "usbipd":("reachable","unavailable","unknown"),
 "wsl_listed":("running","stopped","unknown"),
 "wsl_shell":("responsive","unresponsive","unknown"),
 "guest":("fresh","missing","stale","duplicate","previous","timeout","unknown"),
 "core":("owned","absent","unproven","unknown"),
 "api":("ready","degraded","unreachable","timeout","auth_failed","unknown"),
 "observer":("fresh","stale","missing","previous","unknown"),
 "power":("verified","unstable","unknown"),
 "visit":("clear","active","urgent","unknown"),
 "boot_task":("running","ready","disabled","mismatch","unknown"),
 "observer_task":("running","ready","disabled","mismatch","unknown"),
 "boot_retry_policy":("bounded_3x1m","unproved","unknown"),
 "native_role":("present","missing","code43","ambiguous","unknown"),
 "guest_role":("bound","absent","unbound","unknown"),
}
TTL={k:30_000 for k in LAYER_VALUES};TTL.update(guest=45_000,observer=90_000)
SOURCE_ACTION_TTL=5_000
LEASE_TTL=5_000
FAULT_SPAN=30_000
FAULT_SAMPLES=3
MIN_SEPARATION=2_000
VERIFY_TIMEOUT=120_000
STAGE_COOLDOWN=30_000
INCIDENT_WINDOW=86_400_000
MAX_WINDOW_ACTIONS=3
MAX_RECENT=32
MAX_INT=(1<<53)-1


def integer(v,lo=0,hi=MAX_INT):return type(v) is int and lo<=v<=hi
def digest(v):return isinstance(v,str) and re.fullmatch(r"[a-f0-9]{64}",v) is not None
def opaque(v):return isinstance(v,str) and re.fullmatch(r"[a-f0-9]{32}",v) is not None
def tristate(v):return v is None or type(v) is bool

def resolution_pair(epoch,seq):return (epoch is None and type(seq) is int and seq==0) or (opaque(epoch) and integer(seq,1))


@dataclass(frozen=True)
class Fact:
    value:str="unknown"
    observed_mono_ms:int|None=None


@dataclass(frozen=True)
class RoleObservation:
    role:str
    native:Fact=field(default_factory=Fact)
    guest:Fact=field(default_factory=Fact)
    # Unique approved native bus/device records, not multiple interface children.
    bus_count:int|None=None
    attached_count:int|None=None
    shared_count:int|None=None
    exact_enrolled:bool|None=None
    fingerprint:str|None=None


@dataclass(frozen=True)
class BranchObservation:
    observed_mono_ms:int
    target_fingerprint:str|None
    exact_enrolled:bool
    dedicated:bool
    target_matches:int
    target_bus_count:int
    problem_code:int|None
    parent_healthy:bool
    parent_known:bool
    other_same_port_count:int
    present_child_count:int
    target_owned_or_shared_count:int
    original_hub_present:bool
    expected_role_set:tuple[str,...]
    # Post-action positive enumeration assertion from actual native enrolment.
    original_hub_exact:bool=False
    returned_roles_exact:bool=False


@dataclass(frozen=True)
class WslObservation:
    observed_mono_ms:int
    distro_fingerprint:str|None
    exact_enrolled:bool
    dedicated:bool
    registered_count:int
    running_count:int
    exact_registered_target:bool
    exact_running_target:bool
    foreign_clients:int
    unknown_clients:int
    boot_owner_exact:bool
    old_owner_fenced:bool


@dataclass(frozen=True)
class FenceObservation:
    observed_mono_ms:int
    host_epoch:str
    incident_id:int
    generation:int
    fence_fingerprint:str
    owner_key:str
    # Positive read-back from independent guardian, not core self-assertion.
    attested:bool
    closed:bool
    attach_closed:bool
    admission_closed:bool
    egress_closed:bool
    old_outputs_revoked:bool
    prior_active_urgent_clear:bool
    resolved_protected_epoch:str|None
    resolved_protected_seq:int


@dataclass(frozen=True)
class RebindObservation:
    observed_mono_ms:int
    host_epoch:str
    incident_id:int
    fence_fingerprint:str
    fence_generation:int
    new_owner_key:str
    new_owner_generation:int
    # Produced only by the actual owner-rebind authority; never from PnP.
    attested:bool
    changed_host_generation:bool
    changed_guest_generation:bool
    old_owner_released:bool
    all_required_guest_bound:bool
    verified_onhook:bool
    fresh_dark_host_write:bool
    current_dark_writer:bool
    handoff_only:bool


@dataclass(frozen=True)
class OpenObservation:
    observed_mono_ms:int
    host_epoch:str
    incident_id:int
    fence_fingerprint:str
    fence_generation:int
    new_owner_key:str
    new_owner_generation:int
    # New independent permit/observation AFTER handoff, never issued here.
    attested:bool
    admission_open:bool
    no_old_output:bool
    runtime_ready:bool


@dataclass(frozen=True)
class Enrollment:
    upstream_target_fingerprint:str|None=None
    wsl_target_fingerprint:str|None=None
    guardian_key_sha256:str|None=None
    enabled:bool=False
    # Separate enrollment for independently qualified hardware quarantine.
    quarantine_qualified:bool=False


@dataclass(frozen=True)
class HostRecoveryLease:
    action:str
    target_fingerprint:str
    host_epoch:str
    incident_id:int
    generation:int
    owner_key:str
    nonce:str
    issued_mono_ms:int
    expires_mono_ms:int
    observed_seq:int
    fence_fingerprint:str
    maintenance_held:bool
    durable_ack:bool
    attach_closed:bool
    admission_closed:bool
    egress_closed:bool
    old_outputs_revoked:bool
    cleanup_complete:bool
    inflight_drained:bool
    no_foreign_consumer:bool
    active_visit:bool|None
    urgent:bool|None
    verified_onhook:bool
    verified_dark:bool
    onhook_mono_ms:int|None
    dark_mono_ms:int|None
    physical_isolation_attested:bool
    attach_dispatch_exclusive:bool
    fence_readback:bool
    output_behavior_qualified:bool
    guest_cleanup_known:bool
    prior_active_urgent_clear:bool
    resolved_protected_epoch:str|None
    resolved_protected_seq:int


@dataclass(frozen=True)
class HostEvidence:
    host_epoch:str
    sample_seq:int
    monotonic_ms:int
    wall_ms:int
    windows:Fact=field(default_factory=Fact)
    usbipd:Fact=field(default_factory=Fact)
    wsl_listed:Fact=field(default_factory=Fact)
    wsl_shell:Fact=field(default_factory=Fact)
    guest:Fact=field(default_factory=Fact)
    core:Fact=field(default_factory=Fact)
    api:Fact=field(default_factory=Fact)
    observer:Fact=field(default_factory=Fact)
    power:Fact=field(default_factory=Fact)
    visit:Fact=field(default_factory=Fact)
    boot_task:Fact=field(default_factory=Fact)
    observer_task:Fact=field(default_factory=Fact)
    boot_retry_policy:Fact=field(default_factory=Fact)
    roles:tuple[RoleObservation,...]=()
    branch:BranchObservation|None=None
    wsl:WslObservation|None=None
    fence:FenceObservation|None=None
    rebind:RebindObservation|None=None
    opened:OpenObservation|None=None
    remote_maintenance:bool=False


def fact_valid(f,k):
    return isinstance(f,Fact) and f.value in LAYER_VALUES[k] and (f.observed_mono_ms is None or integer(f.observed_mono_ms,1))


def age(e,stamp):
    if not integer(stamp,1):return None
    diff=e.monotonic_ms-stamp
    return diff if integer(diff,0) else None


def current(e,f,k,limit=None):
    a=age(e,f.observed_mono_ms)
    if a is not None and a<=(TTL[k] if limit is None else limit):return f.value
    if a is not None and limit is None and k in ("guest","observer") and f.value=="fresh":return "stale"
    return "unknown"


def fresh(e,stamp,limit=SOURCE_ACTION_TTL):
    a=age(e,stamp)
    return a is not None and a<=limit


def _bools(obj,names):return all(type(getattr(obj,k)) is bool for k in names)


def evidence_valid(e):
    if (not isinstance(e,HostEvidence) or not opaque(e.host_epoch) or not integer(e.sample_seq,1)
            or not integer(e.monotonic_ms,1) or not integer(e.wall_ms,1) or type(e.remote_maintenance) is not bool):return False
    if not all(fact_valid(getattr(e,k),k) for k in LAYER_VALUES if k not in ("native_role","guest_role")):return False
    if not isinstance(e.roles,tuple) or len(e.roles)>len(ROLES):return False
    roles=set()
    for r in e.roles:
        if (not isinstance(r,RoleObservation) or r.role not in ROLES or r.role in roles
                or not fact_valid(r.native,"native_role") or not fact_valid(r.guest,"guest_role")
                or not all(v is None or integer(v,0,4096) for v in (r.bus_count,r.attached_count,r.shared_count))
                or not tristate(r.exact_enrolled) or (r.fingerprint is not None and not digest(r.fingerprint))):return False
        roles.add(r.role)
    b=e.branch
    if b is not None and (not isinstance(b,BranchObservation) or not integer(b.observed_mono_ms,1)
            or b.target_fingerprint is not None and not digest(b.target_fingerprint)
            or b.problem_code is not None and not integer(b.problem_code,0,65535)
            or not _bools(b,("exact_enrolled","dedicated","parent_healthy","parent_known","original_hub_present","original_hub_exact","returned_roles_exact"))
            or not all(integer(getattr(b,k),0,4096) for k in ("target_matches","target_bus_count","other_same_port_count","present_child_count","target_owned_or_shared_count"))
            or not isinstance(b.expected_role_set,tuple) or len(b.expected_role_set)>4
            or any(r not in ROLES for r in b.expected_role_set) or len(set(b.expected_role_set))!=len(b.expected_role_set)):return False
    w=e.wsl
    if w is not None and (not isinstance(w,WslObservation) or not integer(w.observed_mono_ms,1)
            or w.distro_fingerprint is not None and not digest(w.distro_fingerprint)
            or not _bools(w,("exact_enrolled","dedicated","exact_registered_target","exact_running_target","boot_owner_exact","old_owner_fenced"))
            or not all(integer(getattr(w,k),0,4096) for k in ("registered_count","running_count","foreign_clients","unknown_clients"))):return False
    f=e.fence
    if f is not None and (not isinstance(f,FenceObservation) or not opaque(f.host_epoch) or not digest(f.fence_fingerprint)
            or not digest(f.owner_key) or not all(integer(getattr(f,k),1) for k in ("observed_mono_ms","incident_id","generation"))
            or not _bools(f,("attested","closed","attach_closed","admission_closed","egress_closed","old_outputs_revoked","prior_active_urgent_clear"))
            or not resolution_pair(f.resolved_protected_epoch,f.resolved_protected_seq)):return False
    for v,cls,booleans in ((e.rebind,RebindObservation,("attested","changed_host_generation","changed_guest_generation","old_owner_released","all_required_guest_bound","verified_onhook","fresh_dark_host_write","current_dark_writer","handoff_only")),
                           (e.opened,OpenObservation,("attested","admission_open","no_old_output","runtime_ready"))):
        if v is not None and (not isinstance(v,cls) or not opaque(v.host_epoch) or not digest(v.fence_fingerprint)
                or not digest(v.new_owner_key) or not all(integer(getattr(v,k),1) for k in ("observed_mono_ms","incident_id","fence_generation","new_owner_generation"))
                or not _bools(v,booleans)):return False
    return True


def enrollment_valid(en):
    return isinstance(en,Enrollment) and _bools(en,("enabled","quarantine_qualified")) and all(v is None or digest(v) for v in
        (en.upstream_target_fingerprint,en.wsl_target_fingerprint,en.guardian_key_sha256))


def _rolemap(e):return {r.role:r for r in e.roles}
def _rolefact(e,r,k,limit=None):
    x=_rolemap(e).get(r)
    return current(e,x.native if k=="native_role" else x.guest,k,limit) if x else "unknown"


def classify(e):
    """Independent fault diagnosis, not action authority; protected visit is orthogonal."""
    if not evidence_valid(e):raise ValueError("invalid_host_evidence")
    layers={k:current(e,getattr(e,k),k) for k in LAYER_VALUES if k not in ("native_role","guest_role")}
    native={r:_rolefact(e,r,"native_role") for r in CHAIN}
    guest={r:_rolefact(e,r,"guest_role") for r in CHAIN}
    if layers["windows"]!="alive":return "native_windows_unavailable" if layers["windows"]=="unavailable" else "unknown"
    if "ambiguous" in native.values():return "ambiguous_identity"
    if layers["power"]=="unstable":return "power_unproved"
    if layers["usbipd"]=="unavailable":return "usbipd_unavailable"
    absent={"missing","code43"}
    if all(v in absent for v in native.values()):
        b=e.branch
        if b is not None and fresh(e,b.observed_mono_ms,TTL["native_role"]) and b.problem_code==43:
            return "all_roles_lost_code43"
        return "all_roles_lost"
    if (any(v in absent for v in native.values()) and any(v=="present" for v in native.values())):
        return "partial_role_loss"
    if layers["wsl_listed"]=="stopped":return "wsl_unavailable"
    if layers["wsl_listed"]=="running" and layers["wsl_shell"]=="unresponsive":return "wsl_unresponsive"
    if layers["boot_task"] in ("disabled","mismatch"):return "boot_task_unavailable"
    if layers["guest"]=="missing":return "guest_missing"
    if layers["guest"] in ("stale","duplicate","previous","timeout"):return "guest_stale"
    if layers["core"] in ("absent","unproven"):return "core_unavailable"
    if layers["api"]=="auth_failed":return "api_auth_failed"
    if layers["api"] in ("unreachable","timeout"):return "api_unreachable"
    if layers["api"]=="degraded":return "api_degraded"
    if layers["observer"] in ("stale","missing","previous"):return "observer_stale"
    # A running distro is not necessarily a working shell or Clinical core.
    if (all(native[r]=="present" and guest[r]=="bound" for r in CHAIN)
            and all(layers[k]==v for k,v in (("usbipd","reachable"),("wsl_listed","running"),
                ("wsl_shell","responsive"),("guest","fresh"),("core","owned"),("api","ready"),
                ("observer","fresh"),("boot_task","running")))):
        return "healthy"
    return "unknown"


def _lease_shape(l):
    return (isinstance(l,HostRecoveryLease) and l.action in ACTIONS and digest(l.target_fingerprint)
            and opaque(l.host_epoch) and opaque(l.nonce) and digest(l.owner_key) and digest(l.fence_fingerprint)
            and all(integer(getattr(l,k),1) for k in ("incident_id","generation","issued_mono_ms","expires_mono_ms","observed_seq"))
            and 0<l.expires_mono_ms-l.issued_mono_ms<=LEASE_TTL
            and all(v is None or integer(v,1) for v in (l.onhook_mono_ms,l.dark_mono_ms))
            and all(tristate(v) for v in (l.active_visit,l.urgent))
            and _bools(l,("maintenance_held","durable_ack","attach_closed","admission_closed","egress_closed",
                "old_outputs_revoked","cleanup_complete","inflight_drained","no_foreign_consumer","verified_onhook",
                "verified_dark","physical_isolation_attested","attach_dispatch_exclusive","fence_readback",
                "output_behavior_qualified","guest_cleanup_known","prior_active_urgent_clear"))
            and (l.onhook_mono_ms is not None)==l.verified_onhook and (l.dark_mono_ms is not None)==l.verified_dark
            and (l.guest_cleanup_known or not l.cleanup_complete)
            and resolution_pair(l.resolved_protected_epoch,l.resolved_protected_seq))


def sign_host_lease(lease,key):
    """Synthetic/test or separately enrolled external guardian ONLY. No mint CLI."""
    if type(key) is not bytes or len(key)!=32 or not _lease_shape(lease):raise ValueError("invalid_host_lease")
    data=asdict(lease);wire=json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
    return {"lease":data,"mac":hmac.new(key,wire,hashlib.sha256).hexdigest()}


def verify_host_lease(envelope,key):
    if type(key) is not bytes or len(key)!=32 or not isinstance(envelope,dict) or set(envelope)!={"lease","mac"} or not digest(envelope["mac"]) or not isinstance(envelope["lease"],dict):return None
    try:
        lease=HostRecoveryLease(**envelope["lease"])
        if not _lease_shape(lease):return None
        return lease if hmac.compare_digest(sign_host_lease(lease,key)["mac"],envelope["mac"]) else None
    except (ValueError,TypeError,UnicodeError,OverflowError,RecursionError):return None


def _evidence_sha(e):
    return hashlib.sha256(json.dumps(asdict(e),sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")).hexdigest()


def initial():
    return dict(v=1,epoch=None,sample_seq=0,sequence=0,mono=0,wall=0,observed_ms=0,history=[],evidence_digest=None,
                ordinal=0,incident=None,fault="unknown",fault_count=0,fault_since=0,fault_last=0,
                phase="unknown",reason="initial",recent=[],healthy_count=0,healthy_last=0,completion=None,protected_epoch=None,protected_seq=0)


def _note(s,e,phase,reason,action=None,outcome=None):
    if (s["phase"],s["reason"])!=(phase,reason) or outcome or not s["recent"] or s["recent"][-1]["failure_class"]!=s["fault"]:
        s["recent"]=(s["recent"]+[dict(sequence=s["sequence"],wall_ms=e.wall_ms,monotonic_ms=e.monotonic_ms,
                         phase=phase,reason=reason,failure_class=s["fault"],action=action,outcome=outcome)])[-MAX_RECENT:]
    s["phase"],s["reason"]=phase,reason
    return s


def _incident(s,e):
    if s["incident"] is None:
        s["ordinal"]+=1
        s["incident"]=dict(ordinal=s["ordinal"],started_wall_ms=e.wall_ms,attempts=[],pending=None,used_nonces=[],
            last_action=None,last_outcome=None,due=0,verify_until=0,reconcile=False,fence=None,final_authorized_seq=None,
            native_enumeration="unverified",native_count=0,native_last=0,rebind=None,open_count=0,open_last=0)
    return s["incident"]


def _branch_ok(e,en):
    b=e.branch;roles=_rolemap(e)
    return (b is not None and fresh(e,b.observed_mono_ms) and digest(en.upstream_target_fingerprint)
            and b.target_fingerprint==en.upstream_target_fingerprint and b.exact_enrolled and b.dedicated
            and b.target_matches==1 and b.target_bus_count==1 and b.problem_code==43
            and b.parent_healthy and b.parent_known and b.other_same_port_count==0 and b.present_child_count==0
            and b.target_owned_or_shared_count==0 and not b.original_hub_present
            and set(b.expected_role_set)==set(CHAIN)
            and all(r in roles and _rolefact(e,r,"native_role",SOURCE_ACTION_TTL) in ("missing","code43")
                    and roles[r].exact_enrolled is True and roles[r].bus_count==roles[r].attached_count==roles[r].shared_count==0
                    for r in CHAIN))


def _wsl_ok(e,en):
    w=e.wsl
    return (w is not None and fresh(e,w.observed_mono_ms) and digest(en.wsl_target_fingerprint)
            and w.distro_fingerprint==en.wsl_target_fingerprint and w.exact_enrolled and w.dedicated
            and w.registered_count==w.running_count==1 and w.exact_registered_target and w.exact_running_target
            and w.foreign_clients==0 and w.unknown_clients==0 and w.boot_owner_exact and w.old_owner_fenced
            and current(e,e.wsl_listed,"wsl_listed",SOURCE_ACTION_TTL)=="running"
            and current(e,e.wsl_shell,"wsl_shell",SOURCE_ACTION_TTL)=="unresponsive")


def _fence_match(e,l):
    f=e.fence
    return (f is not None and fresh(e,f.observed_mono_ms) and f.host_epoch==e.host_epoch
            and f.incident_id==l.incident_id and f.generation==l.generation
            and f.owner_key==l.owner_key and f.fence_fingerprint==l.fence_fingerprint
            and f.resolved_protected_epoch==l.resolved_protected_epoch and f.resolved_protected_seq==l.resolved_protected_seq
            and all(getattr(f,k) is True for k in ("attested","closed","attach_closed","admission_closed",
                                                  "egress_closed","old_outputs_revoked","prior_active_urgent_clear")))


def _lease_ok(e,en,inc,l,action,*,reserved=False,protected_epoch=None,protected_seq=0):
    target=en.upstream_target_fingerprint if action==ACTIONS[0] else en.wsl_target_fingerprint
    if (not _lease_shape(l) or l.action!=action or l.target_fingerprint!=target or l.host_epoch!=e.host_epoch
            or l.incident_id!=inc["ordinal"] or l.observed_seq!=e.sample_seq
            or not l.issued_mono_ms<=e.monotonic_ms<l.expires_mono_ms
            or (not reserved and l.nonce in inc["used_nonces"])):return "lease_missing_or_stale"
    if (not _fence_match(e,l) or not all(getattr(l,k) is True for k in ("maintenance_held","durable_ack",
        "attach_closed","admission_closed","egress_closed","old_outputs_revoked","inflight_drained",
        "no_foreign_consumer","attach_dispatch_exclusive","fence_readback","prior_active_urgent_clear"))):return "fence_unproved"
    if inc["fence"] is not None and inc["fence"]!=dict(fingerprint=l.fence_fingerprint,generation=l.generation,owner_key=l.owner_key):
        return "fence_unproved"
    visit=current(e,e.visit,"visit",SOURCE_ACTION_TTL)
    if visit in ("active","urgent") or l.active_visit is True or l.urgent is True:return "protected_owner"
    if (l.resolved_protected_epoch,l.resolved_protected_seq)!=(protected_epoch,protected_seq):return "protected_owner"
    if current(e,e.power,"power",SOURCE_ACTION_TTL)!="verified":return "power_unproved"
    if current(e,e.windows,"windows",SOURCE_ACTION_TTL)!="alive":return "source_stale"
    if action==ACTIONS[0]:
        if not _branch_ok(e,en):return "native_branch_not_exclusive"
        if current(e,e.usbipd,"usbipd",SOURCE_ACTION_TTL)!="reachable":return "source_stale"
        # This is native ENUMERATION ONLY. No guest attach, resume, admission,
        # dark or owner proof may be inferred from recovered Windows devices.
        if not (en.quarantine_qualified and l.physical_isolation_attested and l.output_behavior_qualified):
            return "physical_interlock_unproved"
        # Unknown current hook/visit/cleanup is permitted ONLY in this
        # independently output-inhibited, durable attach/admission quarantine,
        # and only with positive durable no-unresolved-prior-active/urgent.
        # Known active/urgent (above) or known incomplete cleanup still block.
        # Neither unknown cleanup nor unknown hook/dark is called complete.
        if l.guest_cleanup_known and not l.cleanup_complete:
            return "fence_unproved"
        if l.verified_onhook and not fresh(e,l.onhook_mono_ms) or l.verified_dark and not fresh(e,l.dark_mono_ms):
            return "physical_interlock_unproved"
        return None
    if not _wsl_ok(e,en):return "wsl_consumers_unproved"
    if (visit!="clear" or l.active_visit is not False or l.urgent is not False
            or not l.guest_cleanup_known or not l.cleanup_complete
            or not l.verified_onhook or not l.verified_dark
            or not fresh(e,l.onhook_mono_ms) or not fresh(e,l.dark_mono_ms)):
        return "physical_interlock_unproved"
    # Native role identities must be unambiguous. All old guest outputs remain
    # externally fenced while exact distro alone is terminated.
    if any(_rolefact(e,r,"native_role",SOURCE_ACTION_TTL) not in ("present","missing","code43") for r in CHAIN):
        return "native_identity_unproved"
    return None


def _key_ok(en,key):
    return enrollment_valid(en) and en.enabled and type(key) is bytes and len(key)==32 and digest(en.guardian_key_sha256) and hmac.compare_digest(hashlib.sha256(key).hexdigest(),en.guardian_key_sha256)


def _plan(e,l):
    return dict(action=l.action,target_fingerprint=l.target_fingerprint,host_epoch=l.host_epoch,
                incident_id=l.incident_id,generation=l.generation,owner_key=l.owner_key,nonce=l.nonce,
                fence_fingerprint=l.fence_fingerprint,observed_seq=e.sample_seq,expires_mono_ms=l.expires_mono_ms)


def _same_plan(a,b):
    keys=("action","target_fingerprint","host_epoch","incident_id","generation","owner_key","nonce","fence_fingerprint")
    return isinstance(a,dict) and isinstance(b,dict) and all(a.get(k)==b.get(k) for k in keys)


def _native_returned(e,inc):
    b=e.branch;roles=_rolemap(e);f=inc["fence"]
    return (f is not None and e.fence is not None and fresh(e,e.fence.observed_mono_ms)
            and e.fence.attested and e.fence.closed and e.fence.attach_closed and e.fence.egress_closed
            and e.fence.admission_closed and e.fence.old_outputs_revoked
            and e.fence.generation==f["generation"] and e.fence.fence_fingerprint==f["fingerprint"] and e.fence.owner_key==f["owner_key"]
            and e.fence.host_epoch==e.host_epoch and e.fence.incident_id==inc["ordinal"]
            and b is not None and fresh(e,b.observed_mono_ms) and b.original_hub_present and b.original_hub_exact
            and b.returned_roles_exact and b.problem_code in (None,0) and b.target_matches==0
            and b.other_same_port_count==0 and set(b.expected_role_set)==set(CHAIN)
            and all(r in roles and _rolefact(e,r,"native_role",SOURCE_ACTION_TTL)=="present" and
                    roles[r].exact_enrolled is True and roles[r].bus_count==1 and roles[r].attached_count==0
                    for r in CHAIN))


def _rebind_ok(e,inc):
    r=e.rebind;f=inc["fence"]
    current_fence=e.fence
    return (r is not None and f is not None and fresh(e,r.observed_mono_ms)
            and current_fence is not None and fresh(e,current_fence.observed_mono_ms)
            and current_fence.attested and current_fence.closed and current_fence.admission_closed and current_fence.old_outputs_revoked
            and current_fence.host_epoch==e.host_epoch and current_fence.incident_id==inc["ordinal"]
            and current_fence.fence_fingerprint==f["fingerprint"] and current_fence.generation==f["generation"]
            and r.host_epoch==e.host_epoch and r.incident_id==inc["ordinal"] and r.fence_fingerprint==f["fingerprint"]
            and r.fence_generation==f["generation"] and r.new_owner_key!=f["owner_key"]
            and all(getattr(r,k) is True for k in ("attested","changed_host_generation","changed_guest_generation","old_owner_released",
                "all_required_guest_bound","verified_onhook","fresh_dark_host_write","current_dark_writer","handoff_only"))
            and all(_rolefact(e,x,"guest_role",SOURCE_ACTION_TTL)=="bound" for x in CHAIN)
            and current(e,e.guest,"guest",SOURCE_ACTION_TTL)=="fresh"
            and current(e,e.wsl_shell,"wsl_shell",SOURCE_ACTION_TTL)=="responsive"
            and current(e,e.core,"core",SOURCE_ACTION_TTL)=="owned")


def _open_ok(e,inc):
    r=inc["rebind"];o=e.opened;f=inc["fence"]
    current_fence=e.fence
    return (r is not None and o is not None and f is not None and fresh(e,o.observed_mono_ms)
            and current_fence is not None and fresh(e,current_fence.observed_mono_ms)
            and current_fence.attested and not current_fence.closed and not current_fence.admission_closed
            and not current_fence.egress_closed and current_fence.old_outputs_revoked
            and current_fence.host_epoch==e.host_epoch and current_fence.incident_id==inc["ordinal"]
            and current_fence.fence_fingerprint==f["fingerprint"] and current_fence.generation==f["generation"]
            and current_fence.owner_key==r["owner_key"]
            and o.host_epoch==e.host_epoch and o.incident_id==inc["ordinal"] and o.fence_fingerprint==f["fingerprint"]
            and o.fence_generation==f["generation"] and o.new_owner_key==r["owner_key"]
            and o.new_owner_generation==r["owner_generation"]
            and o.attested and o.admission_open and o.no_old_output and o.runtime_ready
            and classify(e)=="healthy")


def step(state,e:HostEvidence,en=Enrollment(),envelope=None,key=None):
    """Observation→advisory plan; no reservation, execution or fence release."""
    if not evidence_valid(e) or not enrollment_valid(en):raise ValueError("invalid_host_evidence")
    s=copy.deepcopy(state)
    if s["epoch"]==e.host_epoch and e.sample_seq<=s["sample_seq"]:return s,None
    elapsed=e.monotonic_ms-s["mono"]
    changed=s["epoch"] is not None and (s["epoch"]!=e.host_epoch or elapsed<=0 or elapsed>300_000 or abs(e.wall_ms-s["wall"]-elapsed)>5000)
    if s["epoch"] is not None and not changed:s["observed_ms"]+=elapsed
    s["history"]=[x for x in s["history"] if s["observed_ms"]-x["observed_ms"]<INCIDENT_WINDOW]
    s.update(epoch=e.host_epoch,sample_seq=e.sample_seq,sequence=s["sequence"]+1,mono=e.monotonic_ms,wall=e.wall_ms,evidence_digest=_evidence_sha(e))
    fault=classify(e);old=s["fault"];s["fault"]=fault
    if current(e,e.visit,"visit") in ("active","urgent"):
        s["protected_epoch"],s["protected_seq"]=e.host_epoch,e.sample_seq
    inc=s["incident"]
    if changed:
        s.update(fault_count=0,fault_since=0,fault_last=0,healthy_count=0,healthy_last=0)
        if inc:
            inc["due"]=e.monotonic_ms+600_000
            inc["verify_until"]=0
            if inc["attempts"] or inc["pending"]:inc["reconcile"]=True
        return _note(s,e,"unknown","clock_changed"),None

    if fault=="healthy" and not inc:
        if e.remote_maintenance:return _note(s,e,"blocked","remote_maintenance"),None
        if not s["healthy_count"] or e.monotonic_ms-s["healthy_last"]>=MIN_SEPARATION:
            s["healthy_count"]=min(2,s["healthy_count"]+1);s["healthy_last"]=e.monotonic_ms
        return _note(s,e,"healthy" if s["healthy_count"]>=2 else "suspect","healthy" if s["healthy_count"]>=2 else "insufficient_samples"),None
    if not inc:inc=_incident(s,e)
    if fault==old and e.monotonic_ms-s["fault_last"]>=MIN_SEPARATION and s["fault_count"]:
        s["fault_count"]=min(FAULT_SAMPLES,s["fault_count"]+1);s["fault_last"]=e.monotonic_ms
    elif fault!=old or not s["fault_count"]:
        s.update(fault_count=1,fault_since=e.monotonic_ms,fault_last=e.monotonic_ms)
    if e.remote_maintenance:
        return _note(s,e,"blocked","remote_maintenance"),None
    if current(e,e.visit,"visit") in ("active","urgent"):
        return _note(s,e,"blocked","protected_owner"),None
    if inc["pending"] or inc["reconcile"]:
        # Reserved/uncertain actions cannot be replayed, even if health returns.
        # Only a wholly new independently attested rebind/open may reconcile.
        if _rebind_ok(e,inc):
            r=e.rebind;identity=dict(owner_key=r.new_owner_key,owner_generation=r.new_owner_generation)
            if inc["rebind"]!=identity:inc["rebind"]=identity;inc["open_count"]=0;inc["open_last"]=0
        if inc["rebind"] and _open_ok(e,inc):
            if not inc["open_count"] or e.monotonic_ms-inc["open_last"]>=MIN_SEPARATION:
                inc["open_count"]+=1;inc["open_last"]=e.monotonic_ms
            if inc["open_count"]>=2:
                s["completion"]=dict(kind="reconciled_handoff_open",wall_ms=e.wall_ms,sequence=s["sequence"])
                s["incident"]=None;return _note(s,e,"recovered","recovered",inc["last_action"],"reconciled"),None
        else:inc["open_count"]=0
        return _note(s,e,"escalated","reconciliation_required"),None

    # Post-action verification survives change of failure class. Native
    # enumeration cannot imply guest/core/routing recovery.
    if inc["last_outcome"]=="simulated_native_ok" and inc["native_enumeration"]!="observed":
        if _native_returned(e,inc):
            if not inc["native_count"] or e.monotonic_ms-inc["native_last"]>=MIN_SEPARATION:
                inc["native_count"]+=1;inc["native_last"]=e.monotonic_ms
            if inc["native_count"]>=2:
                inc["native_enumeration"]="observed";inc["last_outcome"]="native_enumeration_observed";inc["verify_until"]=e.monotonic_ms+VERIFY_TIMEOUT
                return _note(s,e,"verifying","native_enumeration_observed",inc["last_action"],"native_enumeration_observed"),None
        else:inc["native_count"]=0
        if e.monotonic_ms>=inc["verify_until"]:
            inc["reconcile"]=True;return _note(s,e,"escalated","reconciliation_required"),None
        return _note(s,e,"verifying","await_native_enumeration"),None

    if inc["attempts"] and _rebind_ok(e,inc):
        r=e.rebind
        identity=dict(owner_key=r.new_owner_key,owner_generation=r.new_owner_generation)
        if inc["rebind"]!=identity:
            inc["rebind"]=identity;inc["open_count"]=0;inc["open_last"]=0
            return _note(s,e,"handoff","guest_handoff_only",inc["last_action"],"guest_handoff_only"),None
    if inc["rebind"]:
        if _open_ok(e,inc):
            if not inc["open_count"] or e.monotonic_ms-inc["open_last"]>=MIN_SEPARATION:
                inc["open_count"]+=1;inc["open_last"]=e.monotonic_ms
            if inc["open_count"]>=2:
                s["completion"]=dict(kind="verified_handoff_open",wall_ms=e.wall_ms,sequence=s["sequence"])
                s["incident"]=None;return _note(s,e,"recovered","recovered",inc["last_action"],"recovered"),None
        else:inc["open_count"]=0
        if inc["verify_until"] and e.monotonic_ms>=inc["verify_until"]:
            inc["reconcile"]=True;return _note(s,e,"escalated","reconciliation_required"),None
        return _note(s,e,"handoff","await_verified_open"),None
    if inc["attempts"] and inc["verify_until"] and e.monotonic_ms>=inc["verify_until"]:
        inc["reconcile"]=True;return _note(s,e,"escalated","reconciliation_required"),None

    if fault=="healthy" and not inc["attempts"]:
        if not s["healthy_count"] or e.monotonic_ms-s["healthy_last"]>=MIN_SEPARATION:
            s["healthy_count"]+=1;s["healthy_last"]=e.monotonic_ms
        if s["healthy_count"]>=2:
            s["completion"]=dict(kind="observed_runtime_only",wall_ms=e.wall_ms,sequence=s["sequence"])
            s["incident"]=None;return _note(s,e,"recovered","recovered",None,"recovered"),None
        return _note(s,e,"verifying","insufficient_samples"),None
    s["healthy_count"]=0;s["healthy_last"]=0
    if s["fault_count"]<FAULT_SAMPLES or e.monotonic_ms-s["fault_since"]<FAULT_SPAN:
        return _note(s,e,"suspect","insufficient_samples"),None
    if fault=="partial_role_loss":return _note(s,e,"blocked","existing_role_dispatcher"),None
    if fault in ("core_unavailable","boot_task_unavailable"):
        reason="existing_boot_retry" if current(e,e.boot_retry_policy,"boot_retry_policy")=="bounded_3x1m" else "existing_boot_owner"
        return _note(s,e,"blocked",reason),None
    action=ACTIONS[0] if fault=="all_roles_lost_code43" else ACTIONS[1] if fault=="wsl_unresponsive" else None
    if action is None:
        if inc["attempts"]:return _note(s,e,"verifying","await_new_guest_owner"),None
        return _note(s,e,"escalated","observer_stale" if fault=="observer_stale" else "no_safe_action"),None
    if action in inc["attempts"] or len(s["history"])>=MAX_WINDOW_ACTIONS:
        return _note(s,e,"escalated","attempt_budget"),None
    if e.monotonic_ms<inc["due"]:return _note(s,e,"blocked","backoff"),None
    if not _key_ok(en,key):return _note(s,e,"blocked","authority_unenrolled"),None
    l=verify_host_lease(envelope,key)
    reason=_lease_ok(e,en,inc,l,action,protected_epoch=s["protected_epoch"],protected_seq=s["protected_seq"])
    if reason:return _note(s,e,"blocked",reason),None
    return _note(s,e,"planned","plan_available",action),_plan(e,l)


def reserve(state,plan,e,en,envelope,key):
    """Second independent authenticated observation before durable reservation."""
    if (not isinstance(plan,dict) or not evidence_valid(e) or e.sample_seq<=plan.get("observed_seq",MAX_INT)
            or e.host_epoch!=plan.get("host_epoch") or e.monotonic_ms>=plan.get("expires_mono_ms",0)):
        return copy.deepcopy(state),None
    s,q=step(state,e,en,envelope,key)
    if not _same_plan(plan,q):return s,None
    inc=s["incident"];inc["attempts"].append(q["action"]);inc["used_nonces"].append(q["nonce"])
    inc["fence"]=dict(fingerprint=q["fence_fingerprint"],generation=q["generation"],owner_key=q["owner_key"])
    inc["pending"]=copy.deepcopy(q);inc["final_authorized_seq"]=None;inc["last_action"]=q["action"];inc["last_outcome"]="reserved"
    s["history"].append(dict(observed_ms=s["observed_ms"],wall_ms=e.wall_ms,action=q["action"]))
    s["sequence"]+=1
    return _note(s,e,"verifying","attempt_reserved",q["action"],"reserved"),copy.deepcopy(q)


def final_preflight(state,reservation,e,en,envelope,key):
    """Third signed read-back, AFTER reservation persistence; no replay."""
    s=copy.deepcopy(state);inc=s["incident"]
    if (not inc or inc["pending"]!=reservation or inc["reconcile"] or inc["final_authorized_seq"] is not None
            or s["sample_seq"]!=reservation.get("observed_seq") or not evidence_valid(e) or not _key_ok(en,key)
            or e.host_epoch!=reservation.get("host_epoch") or e.sample_seq<=reservation.get("observed_seq",MAX_INT)
            or e.monotonic_ms>=reservation.get("expires_mono_ms",0) or e.remote_maintenance
            or e.monotonic_ms<=s["mono"] or abs((e.wall_ms-s["wall"])-(e.monotonic_ms-s["mono"]))>5000):
        return s,False
    l=verify_host_lease(envelope,key)
    if current(e,e.visit,"visit") in ("active","urgent"):
        s["protected_epoch"],s["protected_seq"]=e.host_epoch,e.sample_seq
        return s,False
    if l is None or not _same_plan(reservation,_plan(e,l)) or _lease_ok(e,en,inc,l,reservation["action"],reserved=True,
            protected_epoch=s["protected_epoch"],protected_seq=s["protected_seq"]):
        return s,False
    if classify(e)!=("all_roles_lost_code43" if reservation["action"]==ACTIONS[0] else "wsl_unresponsive"):
        return s,False
    # No command is executed here. The exact current fence remains held by
    # the independent guardian; the caller must submit only the authorized
    # immutable reservation to the one enrolled native actuator.
    s.update(sample_seq=e.sample_seq,mono=e.monotonic_ms,wall=e.wall_ms,sequence=s["sequence"]+1,evidence_digest=_evidence_sha(e))
    inc["final_authorized_seq"]=e.sample_seq
    return s,True


def finish(state,reservation,e,outcome):
    """Consume only exact reservation; command result != health or fence release."""
    s=copy.deepcopy(state);inc=s["incident"]
    if (not inc or inc["pending"]!=reservation or outcome not in ("blocked_after_reservation","simulated_native_ok","simulated_wsl_ok","simulated_failed","simulated_uncertain")
            or not evidence_valid(e) or (e.host_epoch,e.sample_seq,e.monotonic_ms,e.wall_ms)!=(s["epoch"],s["sample_seq"],s["mono"],s["wall"])
            or s["evidence_digest"]!=_evidence_sha(e)):return s
    if outcome=="simulated_native_ok" and reservation["action"]!=ACTIONS[0] or outcome=="simulated_wsl_ok" and reservation["action"]!=ACTIONS[1]:return s
    # Successful simulated command must have actually passed final recheck;
    # caller's evidence sequence advances and is durably persisted beforehand.
    if outcome in ("simulated_native_ok","simulated_wsl_ok") and (inc["final_authorized_seq"]!=e.sample_seq or s["sample_seq"]!=e.sample_seq or s["sample_seq"]<=reservation["observed_seq"]):return s
    if current(e,e.visit,"visit") in ("active","urgent"):
        s["protected_epoch"],s["protected_seq"]=e.host_epoch,e.sample_seq
    inc["pending"]=None;inc["final_authorized_seq"]=None;inc["last_outcome"]=outcome;inc["due"]=e.monotonic_ms+STAGE_COOLDOWN
    s["sequence"]+=1
    if outcome=="simulated_native_ok":
        inc["native_enumeration"]="pending";inc["native_count"]=0;inc["verify_until"]=e.monotonic_ms+VERIFY_TIMEOUT
        return _note(s,e,"verifying","await_native_enumeration",reservation["action"],outcome)
    if outcome=="simulated_wsl_ok":
        inc["verify_until"]=e.monotonic_ms+VERIFY_TIMEOUT
        return _note(s,e,"verifying","await_new_guest_owner",reservation["action"],outcome)
    inc["reconcile"]=True
    return _note(s,e,"escalated","final_preflight_denied" if outcome=="blocked_after_reservation" else "reconciliation_required",reservation["action"],outcome)


def status(state,e,mode="observe"):
    """Bounded observer projection; no owner/target IDs, raw PnP output or lease."""
    if mode not in ("observe","simulate"):raise ValueError("invalid_mode")
    if (not evidence_valid(e) or (state["epoch"],state["sample_seq"],state["mono"],state["wall"])!=(e.host_epoch,e.sample_seq,e.monotonic_ms,e.wall_ms)
            or state["evidence_digest"]!=_evidence_sha(e)):
        raise ValueError("status_evidence_mismatch")
    inc=state["incident"]
    layer={k:current(e,getattr(e,k),k) for k in LAYER_VALUES if k not in ("native_role","guest_role")}
    ages={k:age(e,getattr(e,k).observed_mono_ms) for k in layer}
    rolemap=_rolemap(e)
    layer["native_roles"]={r:_rolefact(e,r,"native_role") for r in ROLES}
    layer["guest_roles"]={r:_rolefact(e,r,"guest_role") for r in ROLES}
    ages["native_roles"]={r:age(e,rolemap[r].native.observed_mono_ms) if r in rolemap else None for r in ROLES}
    ages["guest_roles"]={r:age(e,rolemap[r].guest.observed_mono_ms) if r in rolemap else None for r in ROLES}
    # The guest-owned positives cannot survive loss of its source receipt.
    # An independently measured native loopback timeout/auth denial remains
    # a real negative observation and is not suppressed by guest absence.
    if layer["guest"]!="fresh":
        layer["core"]="unknown";layer["guest_roles"]={r:"unknown" for r in ROLES}
        if layer["api"]=="ready":layer["api"]="unknown"
    ages["branch"]=age(e,e.branch.observed_mono_ms) if e.branch else None
    ages["wsl_scope"]=age(e,e.wsl.observed_mono_ms) if e.wsl else None
    f=e.fence
    layer["fence"]=("closed" if f.closed else "open") if f and f.attested and f.host_epoch==e.host_epoch and (not inc or f.incident_id==inc["ordinal"]) and fresh(e,f.observed_mono_ms) else "unknown"
    ages["fence"]=age(e,f.observed_mono_ms) if f else None
    # No signer data is retained in an observer projection. A plan/reservation
    # is not evidence that a lease remains valid now.
    layer["lease"]="unknown"
    ages["lease"]=None
    rebound=bool(inc and inc["rebind"] and _rebind_ok(e,inc) and e.rebind.new_owner_key==inc["rebind"]["owner_key"]
                 and e.rebind.new_owner_generation==inc["rebind"]["owner_generation"])
    opened=bool(inc and inc["rebind"] and _open_ok(e,inc))
    b=e.branch
    native_current=bool(inc and inc["native_enumeration"]=="observed" and b is not None and fresh(e,b.observed_mono_ms)
                        and b.original_hub_present and b.original_hub_exact and b.returned_roles_exact and b.problem_code in (None,0)
                        and all(r in rolemap and _rolefact(e,r,"native_role",SOURCE_ACTION_TTL)=="present"
                                and rolemap[r].exact_enrolled is True and rolemap[r].bus_count==1 for r in CHAIN))
    proof=dict(native_enumeration="observed" if native_current else "pending" if inc and inc["native_enumeration"]=="pending" else "unverified",
               guest_rebind="observed" if rebound else "unverified",hook="on_hook" if rebound else "unverified",
               dark="host_baseline_written" if rebound else "unverified",
               admission="observed_open" if opened else "handoff_only" if rebound else "closed" if layer["fence"]=="closed" else "unknown",
               runtime="ready" if layer["api"]=="ready" else "not_ready" if layer["api"] in ("degraded","unreachable","timeout","auth_failed") else "unknown")
    r_age=age(e,e.rebind.observed_mono_ms) if rebound else None
    ages["verification"]={"native_enumeration":max([age(e,b.observed_mono_ms),*[ages["native_roles"][r] for r in CHAIN]]) if native_current else None,
                          "guest_rebind":r_age,"hook":r_age,"dark":r_age,
                          "admission":age(e,e.opened.observed_mono_ms) if opened else r_age if rebound else ages["fence"] if layer["fence"]=="closed" else None,
                          "runtime":ages["api"]}
    return dict(v=1,mode=mode,remote_maintenance=e.remote_maintenance,host_epoch=e.host_epoch,sequence=state["sequence"],sampled_wall_ms=e.wall_ms,sampled_monotonic_ms=e.monotonic_ms,
                failure_class=state["fault"],phase=state["phase"],reason=state["reason"],layers=layer,layer_age_ms=ages,verification=proof,recovery_completion=copy.deepcopy(state["completion"]),
                incident=None if inc is None else dict(ordinal=inc["ordinal"],attempts=len(inc["attempts"]),last_action=inc["last_action"],last_outcome=inc["last_outcome"]))


def valid_state(s):
    """Bounded private journal validation; malformed state never replenishes budget."""
    try:
        if not isinstance(s,dict) or set(s)!=set(initial()) or s["v"]!=1:return False
        if not all(integer(s[k]) for k in ("sample_seq","sequence","mono","wall","observed_ms","ordinal","fault_count","fault_since","fault_last","healthy_count","healthy_last")):return False
        if s["epoch"] is not None and (not opaque(s["epoch"]) or not digest(s["evidence_digest"])):return False
        if s["epoch"] is None and s["evidence_digest"] is not None:return False
        if not resolution_pair(s["protected_epoch"],s["protected_seq"]):return False
        if s["fault"] not in FAULTS or s["phase"] not in PHASES or s["reason"] not in REASONS or s["fault_count"]>FAULT_SAMPLES or s["healthy_count"]>2:return False
        if not isinstance(s["history"],list) or len(s["history"])>MAX_WINDOW_ACTIONS:return False
        if not all(isinstance(x,dict) and set(x)=={"observed_ms","wall_ms","action"} and integer(x["observed_ms"],0,s["observed_ms"]) and integer(x["wall_ms"],1) and x["action"] in ACTIONS for x in s["history"]):return False
        if not isinstance(s["recent"],list) or len(s["recent"])>MAX_RECENT:return False
        for r in s["recent"]:
            if (not isinstance(r,dict) or set(r)!={"sequence","wall_ms","monotonic_ms","phase","reason","failure_class","action","outcome"}
                    or not all(integer(r[k],1) for k in ("sequence","wall_ms","monotonic_ms"))
                    or r["phase"] not in PHASES or r["reason"] not in REASONS or r["failure_class"] not in FAULTS
                    or r["action"] not in (None,*ACTIONS) or r["outcome"] not in (None,*OUTCOMES)):return False
        if any(a["sequence"]>=b["sequence"] for a,b in zip(s["recent"],s["recent"][1:])):return False
        completion=s["completion"]
        if completion is not None and (not isinstance(completion,dict) or set(completion)!={"kind","wall_ms","sequence"}
                or completion["kind"] not in ("observed_runtime_only","verified_handoff_open","reconciled_handoff_open")
                or not integer(completion["wall_ms"],1) or not integer(completion["sequence"],1,s["sequence"])):return False
        i=s["incident"]
        if i is None:return True
        required={"ordinal","started_wall_ms","attempts","pending","used_nonces","last_action","last_outcome","due","verify_until","reconcile","fence","final_authorized_seq","native_enumeration","native_count","native_last","rebind","open_count","open_last"}
        if not isinstance(i,dict) or set(i)!=required or not integer(i["ordinal"],1) or i["ordinal"]!=s["ordinal"]:return False
        if not all(integer(i[k]) for k in ("started_wall_ms","due","verify_until","native_count","native_last","open_count","open_last")):return False
        if type(i["reconcile"]) is not bool or i["native_enumeration"] not in ("unverified","pending","observed"):return False
        if not isinstance(i["attempts"],list) or len(i["attempts"])>len(ACTIONS) or len(set(i["attempts"]))!=len(i["attempts"]) or any(x not in ACTIONS for x in i["attempts"]):return False
        if not isinstance(i["used_nonces"],list) or len(i["used_nonces"])!=len(i["attempts"]) or not all(opaque(x) for x in i["used_nonces"]) or len(set(i["used_nonces"]))!=len(i["used_nonces"]):return False
        if i["last_action"] not in (None,*ACTIONS) or i["last_outcome"] not in (None,*OUTCOMES):return False
        f=i["fence"]
        if f is not None and (not isinstance(f,dict) or set(f)!={"fingerprint","generation","owner_key"} or not digest(f["fingerprint"]) or not digest(f["owner_key"]) or not integer(f["generation"],1)):return False
        rb=i["rebind"]
        if rb is not None and (not isinstance(rb,dict) or set(rb)!={"owner_key","owner_generation"} or not digest(rb["owner_key"]) or not integer(rb["owner_generation"],1)):return False
        p=i["pending"]
        if i["final_authorized_seq"] is not None and (p is None or not integer(i["final_authorized_seq"],1,s["sample_seq"])):return False
        if p is not None:
            if (not isinstance(p,dict) or set(p)!={"action","target_fingerprint","host_epoch","incident_id","generation","owner_key","nonce","fence_fingerprint","observed_seq","expires_mono_ms"}
                    or p["action"] not in i["attempts"] or p["nonce"] not in i["used_nonces"] or p["incident_id"]!=i["ordinal"]
                    or not opaque(p["host_epoch"]) or not all(digest(p[k]) for k in ("target_fingerprint","owner_key","fence_fingerprint"))
                    or not all(integer(p[k],1) for k in ("generation","observed_seq","expires_mono_ms"))):return False
        return True
    except (TypeError,ValueError,KeyError,AttributeError):return False


def wsl_compound_guard(state,reservation,e,en,envelope,key,*,distro_running,require_final=True):
    """Fresh continuation of the ONE existing terminate_exact_wsl reservation.

    This is not a new planner, lease issuer, action or budget. Caller must
    independently prove exact native registration/service/claim scope and
    durably consume each compound substep. The original lease has expired;
    only a fresh same-incident/nonce/fence witness can continue. A stopped
    distro is not a new unresponsive-running plan. Unknown protection denies.
    """
    try:
        if (type(distro_running) is not bool or type(require_final) is not bool or not valid_state(state)
                or not isinstance(reservation,dict) or reservation.get("action")!=ACTIONS[1]
                or not evidence_valid(e) or not _key_ok(en,key) or e.remote_maintenance):return False
        inc=state["incident"]
        if (not inc or inc["pending"]!=reservation or inc["reconcile"]
                or inc["ordinal"]!=reservation["incident_id"] or inc["last_action"]!=ACTIONS[1]
                or (state["epoch"],state["sample_seq"],state["mono"],state["wall"])!=(e.host_epoch,e.sample_seq,e.monotonic_ms,e.wall_ms)
                or state["evidence_digest"]!=_evidence_sha(e) or e.host_epoch!=reservation["host_epoch"]):return False
        if require_final and not integer(inc["final_authorized_seq"],reservation["observed_seq"]+1,e.sample_seq):return False
        if not require_final and (inc["final_authorized_seq"] is not None or e.sample_seq!=reservation["observed_seq"] or not distro_running):return False
        l=verify_host_lease(envelope,key)
        if (l is None or not _same_plan(reservation,_plan(e,l)) or l.action!=ACTIONS[1]
                or l.target_fingerprint!=en.wsl_target_fingerprint or l.observed_seq!=e.sample_seq
                or not l.issued_mono_ms<=e.monotonic_ms<l.expires_mono_ms
                or not _fence_match(e,l) or inc["fence"]!=dict(fingerprint=l.fence_fingerprint,generation=l.generation,owner_key=l.owner_key)
                or (l.resolved_protected_epoch,l.resolved_protected_seq)!=(state["protected_epoch"],state["protected_seq"])):return False
        if (current(e,e.visit,"visit",SOURCE_ACTION_TTL)!="clear" or l.active_visit is not False or l.urgent is not False
                or current(e,e.power,"power",SOURCE_ACTION_TTL)!="verified" or current(e,e.windows,"windows",SOURCE_ACTION_TTL)!="alive"
                or not all(getattr(l,k) is True for k in ("maintenance_held","durable_ack","attach_closed","admission_closed","egress_closed",
                      "old_outputs_revoked","cleanup_complete","inflight_drained","no_foreign_consumer","verified_onhook","verified_dark",
                      "attach_dispatch_exclusive","fence_readback","guest_cleanup_known","prior_active_urgent_clear"))
                or not fresh(e,l.onhook_mono_ms) or not fresh(e,l.dark_mono_ms)
                or any(_rolefact(e,r,"native_role",SOURCE_ACTION_TTL) not in ("present","missing","code43") for r in CHAIN)):return False
        w=e.wsl
        if (w is None or not fresh(e,w.observed_mono_ms) or w.distro_fingerprint!=en.wsl_target_fingerprint
                or not w.exact_enrolled or not w.dedicated or w.registered_count!=1 or not w.exact_registered_target
                or w.running_count!=int(distro_running) or w.exact_running_target is not distro_running
                or w.foreign_clients!=0 or w.unknown_clients!=0 or not w.boot_owner_exact or not w.old_owner_fenced
                or current(e,e.wsl_listed,"wsl_listed",SOURCE_ACTION_TTL)!=("running" if distro_running else "stopped")):return False
        return not distro_running or current(e,e.wsl_shell,"wsl_shell",SOURCE_ACTION_TTL)=="unresponsive"
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):return False
