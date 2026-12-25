"""Pure, bounded outer Clinical recovery policy. No I/O, no live executor.

Observations are not permissions. A separate, enrolled dispatcher authority must
hold the real maintenance fence and issue a single-use lease. Until then the
production observer cannot authorize actions, even when the API is unreachable.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import copy
import hashlib
import hmac
import json
import re

ROLES = ("hid", "lighting", "audio", "rfid")
DETAIL_ROLES = ("hid", "lighting", "audio", "capture", "playback", "rfid")
REQUIRED = ("hid", "lighting", "audio", "capture", "playback")
ACTIONS = ("start_existing_boot", "pnp_restart_exact_role")
PHASES = ("healthy", "suspect", "blocked", "waiting", "planned", "verifying", "escalated", "unknown")
REASONS = ("initial", "healthy", "insufficient_samples", "probe_stale", "clock_changed",
           "task_mismatch", "task_unavailable", "wsl_unavailable", "owner_unproven",
           "service_absent", "api_unreachable", "api_degraded", "role_fault", "role_unknown",
           "protected_owner", "lease_missing", "dispatcher_busy", "remote_maintenance",
           "backoff", "plan_available", "attempt_pending", "awaiting_verification", "recovered",
           "attempt_budget", "reconciliation_required", "ledger_invalid")
OUTCOMES = ("planned", "simulated_ok", "simulated_failed", "simulated_uncertain", "recovered", "reconciled")
CHECKS = {"task": ("running", "ready", "disabled", "mismatch", "unknown"),
          "wsl": ("running", "stopped", "unknown"),
          "process": ("owned", "absent", "foreign_or_unproven", "unknown"),
          "api": ("ready", "degraded", "unreachable", "auth_failed", "unknown"),
          "safety": ("protected", "unproven", "leased_idle")}
ROLE_VALUES = ("ready", "failed", "unknown", "not_required")
RECENT_LIMIT = 32
OBS_MAX_MS = 45_000
LEASE_MAX_MS = 5_000
MIN_SAMPLE_SEPARATION = 2_000
FAULT_SAMPLES = 3
FAULT_MIN_SPAN_MS = 30_000
HEALTH_SAMPLES = 2
VERIFY_MS = 120_000
BACKOFF_MS = (30_000, 120_000, 600_000)
MAX_ATTEMPTS = len(BACKOFF_MS)
MAX_WINDOW_ATTEMPTS = 6
ATTEMPT_WINDOW_MS = 86_400_000
MAX_COUNTER = (1 << 53)-1


def integer(value, low=0, high=MAX_COUNTER):
    return type(value) is int and low <= value <= high


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def opaque(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


@dataclass(frozen=True)
class RecoveryLease:
    action: str
    role: str | None
    target_fingerprint: str
    owner_key: str
    generation: int
    incident_id: int
    nonce: str
    issued_mono_ms: int
    expires_mono_ms: int
    host_epoch: str
    maintenance_held: bool
    verified_onhook: bool
    onhook_mono_ms: int
    active_visit: bool
    urgent: bool
    cleanup_complete: bool
    fault_revoked: bool


@dataclass(frozen=True)
class Evidence:
    # Host-sampled timestamps and observation sequence, NOT WSL monotonic values.
    host_epoch: str
    sample_seq: int
    monotonic_ms: int
    wall_ms: int
    task: str = "unknown"
    wsl: str = "unknown"
    process: str = "unknown"
    api: str = "unknown"
    roles: dict = field(default_factory=dict)
    sampled_age_ms: int | None = None
    guest_epoch: str | None = None
    guest_seq: int | None = None
    owner_key: str | None = None
    generation: int | None = None
    # Positive proof of absence and exact enrolled task, never inferred from timeout.
    absence_attested: bool = False
    boot_target_fingerprint: str | None = None
    # A role planner may provide only an already attested exact target. A bare
    # hardware fault or a VID:PID is insufficient authority.
    role_targets: dict = field(default_factory=dict)
    dispatcher_exhausted: tuple = ()
    dispatcher_idle: bool = False
    active_visit: bool | None = None
    urgent: bool | None = None
    remote_maintenance: bool = False
    # The real observer never populates this. Only simulation fixtures do today.
    lease: RecoveryLease | None = None


def initial():
    return dict(v=1, epoch=None, sample_seq=0, sequence=0, last_mono_ms=0, last_wall_ms=0, guest_epoch=None,guest_seq=0,guest_seen=[],
                phase="unknown", reason="initial", fault=None, fault_count=0, fault_since_ms=0,
                fault_last_ms=0, healthy_count=0, healthy_last_ms=0, ordinal=0,
                incident=None, recent=[],observed_ms=0,attempt_history=[], guest_fresh=False)


def _enums(e):
    return (opaque(e.host_epoch) and integer(e.sample_seq,1) and integer(e.monotonic_ms,1)
            and integer(e.wall_ms,1) and all(getattr(e,k) in CHECKS[k] for k in ("task","wsl","process","api"))
            and isinstance(e.roles,dict) and set(e.roles) <= set(DETAIL_ROLES)
            and all(x in ROLE_VALUES for x in e.roles.values())
            and all(e.roles.get(k)!="not_required" for k in REQUIRED)
            and ((e.guest_epoch is None and e.guest_seq is None) or (opaque(e.guest_epoch) and integer(e.guest_seq,1)))
            and (e.owner_key is None or digest(e.owner_key))
            and (e.generation is None or integer(e.generation))
            and (e.boot_target_fingerprint is None or digest(e.boot_target_fingerprint))
            and isinstance(e.role_targets,dict) and set(e.role_targets)<=set(ROLES)
            and all(digest(x) for x in e.role_targets.values())
            and isinstance(e.dispatcher_exhausted,tuple)
            and all(k in ROLES for k in e.dispatcher_exhausted)
            and all(type(getattr(e,k)) is bool for k in ("absence_attested","dispatcher_idle","remote_maintenance"))
            and all(x is None or type(x) is bool for x in (e.active_visit,e.urgent))
            and (e.lease is None or isinstance(e.lease,RecoveryLease)))


def _fresh(e):
    return integer(e.sampled_age_ms,0,OBS_MAX_MS)


def _safe_roles(e):
    return {k:e.roles.get(k,"unknown") for k in DETAIL_ROLES}


def _fault(e):
    if e.task == "mismatch": return ("task_mismatch",None)
    if e.task not in ("running","ready"): return ("task_unavailable",None)
    if e.wsl != "running": return ("wsl_unavailable",None)
    if e.process == "absent": return ("service_absent",None)
    if e.process != "owned" or not digest(e.owner_key): return ("owner_unproven",None)
    if e.task != "running": return ("task_unavailable",None)
    if e.api in ("unreachable","auth_failed","unknown"): return ("api_unreachable",None)
    roles = _safe_roles(e)
    for role, details in (("hid",("hid",)),("lighting",("lighting",)),
                          ("audio",("audio","capture","playback")),("rfid",("rfid",))):
        if any(roles[k]=="failed" for k in details): return ("role_fault",role)
    if e.api != "ready": return ("api_degraded",None)
    if any(roles[k]!="ready" for k in REQUIRED): return ("role_unknown",None)
    if roles["rfid"]=="unknown": return ("role_unknown",None)
    return (None,None)


def _lease_valid(e, inc, action, role):
    l=e.lease; target=e.role_targets.get(role) if role else e.boot_target_fingerprint
    return (isinstance(l,RecoveryLease) and digest(target) and digest(e.owner_key)
            and integer(e.generation) and integer(l.generation) and integer(l.incident_id,1) and e.guest_epoch is not None and l.action==action and l.role==role
            and l.target_fingerprint==target and l.owner_key==e.owner_key
            and l.generation==e.generation and l.incident_id==inc["ordinal"]
            and opaque(l.nonce) and l.nonce not in inc["used_nonces"]
            and l.host_epoch==e.host_epoch
            and integer(l.issued_mono_ms,1) and integer(l.expires_mono_ms,1)
            and l.issued_mono_ms<=e.monotonic_ms<l.expires_mono_ms
            and 0<l.expires_mono_ms-l.issued_mono_ms<=LEASE_MAX_MS
            and integer(l.onhook_mono_ms,1)
            and 0<=e.monotonic_ms-l.onhook_mono_ms<=LEASE_MAX_MS
            and all(getattr(l,k) is True for k in ("maintenance_held","verified_onhook","cleanup_complete","fault_revoked"))
            and l.active_visit is False and l.urgent is False
            and e.active_visit is False and e.urgent is False
            and not e.remote_maintenance and e.sampled_age_ms<=LEASE_MAX_MS)


def _action(e, fault):
    reason,role=fault
    if reason=="service_absent" and e.task=="ready" and e.wsl=="running" and e.absence_attested:
        return "start_existing_boot",None
    if reason=="role_fault" and e.task=="running" and e.process=="owned" and e.api=="degraded":
        return "pnp_restart_exact_role",role
    return None,None


def _note(s,e,phase,reason,action=None,role=None,outcome=None):
    prev=(s["phase"],s["reason"])
    s["phase"],s["reason"]=phase,reason
    if prev!=(phase,reason) or outcome is not None:
        row=dict(sequence=s["sequence"],wall_ms=e.wall_ms,monotonic_ms=e.monotonic_ms,
                 phase=phase,reason=reason,action=action,role=role,outcome=outcome)
        s["recent"]=(s["recent"]+[row])[-RECENT_LIMIT:]
    return s


def _open_incident(s,e):
    if s["incident"] is None:
        s["ordinal"]+=1
        s["incident"]=dict(ordinal=s["ordinal"],started_wall_ms=e.wall_ms,attempts=0,
                           last_action=None,last_role=None,last_outcome=None,used_nonces=[],
                           due_mono_ms=0,verify_until_ms=0,pending=None,reconcile=False)


def _clock(s,e):
    # Host monotonic stamps are valid only within one running writer epoch.
    # A civil clock jump never gives credit to cooldown or the incident.
    if s["epoch"] is None:
        return False
    delta=e.monotonic_ms-s["last_mono_ms"]
    wall_delta=e.wall_ms-s["last_wall_ms"]
    return (s["epoch"]!=e.host_epoch or delta<=0 or delta>300_000
            or abs(wall_delta-delta)>5_000)


def step(state, e: Evidence):
    """Return (new_state, plan_or_none); never writes, executes, or grants readiness.

    Repeated, stale, wrong-epoch or unsupported evidence cannot produce a plan.
    An outstanding attempt is a durable fence until verified healthy or explicit
    reconciliation; reboot does not replenish attempts or replay the command.
    """
    s=copy.deepcopy(state)
    if not isinstance(e,Evidence) or not _enums(e):
        raise ValueError("invalid_evidence")
    if s["epoch"]==e.host_epoch and e.sample_seq<=s["sample_seq"]:
        return s,None
    changed=_clock(s,e)
    if s["epoch"] is not None and not changed:
        s["observed_ms"]+=e.monotonic_ms-s["last_mono_ms"]
    s["attempt_history"]=[r for r in s["attempt_history"] if s["observed_ms"]-r["observed_ms"]<ATTEMPT_WINDOW_MS]
    s["epoch"],s["sample_seq"]=e.host_epoch,e.sample_seq
    s["last_mono_ms"],s["last_wall_ms"]=e.monotonic_ms,e.wall_ms
    s["sequence"]+=1
    inc=s["incident"]
    # Repeated host polls cannot count the same WSL receipt as independent
    # guest health or recover a prior attempt. On a new publisher incarnation
    # remember prior epochs, so a delayed old publication cannot resurrect it.
    duplicate_guest=False
    if e.guest_epoch is not None:
        if e.guest_epoch==s["guest_epoch"]:
            duplicate_guest=e.guest_seq<=s["guest_seq"]
        else:
            duplicate_guest=e.guest_epoch in s["guest_seen"]
            if not duplicate_guest and s["guest_epoch"] is not None:
                s["guest_seen"]=(s["guest_seen"]+[s["guest_epoch"]])[-16:]
        if not duplicate_guest:
            s["guest_epoch"],s["guest_seq"]=e.guest_epoch,e.guest_seq
    s["guest_fresh"]=bool(_fresh(e) and not duplicate_guest and not changed)
    if changed:
        s.update(fault=None,fault_count=0,fault_since_ms=0,fault_last_ms=0,
                 healthy_count=0,healthy_last_ms=0)
        if inc:
            # Unknown downtime is not elapsed cooldown. Never replay a reserved
            # attempt after crash/restart; a real positive healthy proof may close it.
            inc["due_mono_ms"]=e.monotonic_ms+BACKOFF_MS[-1]
            inc["verify_until_ms"]=0
            if inc["pending"] or inc["last_outcome"]=="simulated_uncertain":
                inc["reconcile"]=True
        return _note(s,e,"unknown","clock_changed"),None

    if not _fresh(e) or duplicate_guest:
        s.update(healthy_count=0,healthy_last_ms=0)
        _open_incident(s,e)
        if s["fault"]!="probe_stale":
            s.update(fault="probe_stale",fault_count=1,fault_since_ms=e.monotonic_ms,fault_last_ms=e.monotonic_ms)
        elif e.monotonic_ms-s["fault_last_ms"]>=MIN_SAMPLE_SEPARATION:
            s["fault_count"]=min(FAULT_SAMPLES,s["fault_count"]+1)
            s["fault_last_ms"]=e.monotonic_ms
        if e.remote_maintenance: return _note(s,e,"blocked","remote_maintenance"),None
        if e.active_visit is True or e.urgent is True: return _note(s,e,"blocked","protected_owner"),None
        return _note(s,e,"escalated" if s["fault_count"]>=FAULT_SAMPLES and
                     e.monotonic_ms-s["fault_since_ms"]>=FAULT_MIN_SPAN_MS else "unknown","probe_stale"),None

    if e.remote_maintenance:
        s.update(fault=None,fault_count=0,fault_since_ms=0,fault_last_ms=0,healthy_count=0,healthy_last_ms=0)
        return _note(s,e,"blocked","remote_maintenance"),None
    fault=_fault(e)
    if fault==(None,None):
        s.update(fault=None,fault_count=0,fault_since_ms=0,fault_last_ms=0)
        if not s["healthy_count"] or e.monotonic_ms-s["healthy_last_ms"]>=MIN_SAMPLE_SEPARATION:
            s["healthy_count"]=min(HEALTH_SAMPLES,s["healthy_count"]+1)
            s["healthy_last_ms"]=e.monotonic_ms
        if inc:
            if s["healthy_count"]<HEALTH_SAMPLES:
                return _note(s,e,"verifying","awaiting_verification"),None
            outcome="reconciled" if inc["reconcile"] or inc["pending"] else "recovered"
            result=_note(s,e,"healthy","recovered",inc["last_action"],inc["last_role"],outcome)
            s["incident"]=None
            return result,None
        if s["healthy_count"]<HEALTH_SAMPLES:
            return _note(s,e,"suspect","insufficient_samples"),None
        return _note(s,e,"healthy","healthy"),None

    s.update(healthy_count=0,healthy_last_ms=0)
    _open_incident(s,e)
    inc=s["incident"]
    key=":".join(x for x in fault if x is not None)
    if s["fault"]!=key:
        s.update(fault=key,fault_count=1,fault_since_ms=e.monotonic_ms,fault_last_ms=e.monotonic_ms)
    elif e.monotonic_ms-s["fault_last_ms"]>=MIN_SAMPLE_SEPARATION:
        s["fault_count"]=min(FAULT_SAMPLES,s["fault_count"]+1)
        s["fault_last_ms"]=e.monotonic_ms
    if e.remote_maintenance:
        return _note(s,e,"blocked","remote_maintenance"),None
    if e.active_visit is True or e.urgent is True:
        return _note(s,e,"blocked","protected_owner"),None
    if inc["pending"] or inc["reconcile"]:
        return _note(s,e,"escalated","reconciliation_required"),None
    if inc["verify_until_ms"]>e.monotonic_ms:
        return _note(s,e,"verifying","awaiting_verification"),None
    if s["fault_count"]<FAULT_SAMPLES or e.monotonic_ms-s["fault_since_ms"]<FAULT_MIN_SPAN_MS:
        return _note(s,e,"suspect","insufficient_samples"),None
    if inc["attempts"]>=MAX_ATTEMPTS or len(s["attempt_history"])>=MAX_WINDOW_ATTEMPTS:
        return _note(s,e,"escalated","attempt_budget"),None
    if e.monotonic_ms<inc["due_mono_ms"]:
        return _note(s,e,"waiting","backoff"),None

    action,role=_action(e,fault)
    if action is None:
        return _note(s,e,"escalated",fault[0],None,fault[1]),None
    if action=="pnp_restart_exact_role" and (not e.dispatcher_idle or role not in e.dispatcher_exhausted):
        return _note(s,e,"blocked","dispatcher_busy",action,role),None
    if not _lease_valid(e,inc,action,role):
        return _note(s,e,"blocked","lease_missing",action,role),None
    l=e.lease
    plan=dict(action=action,role=role,incident_id=inc["ordinal"],sample_seq=e.sample_seq,
              host_epoch=e.host_epoch,owner_key=l.owner_key,generation=l.generation,
              target_fingerprint=l.target_fingerprint,nonce=l.nonce,expires_mono_ms=l.expires_mono_ms)
    return _note(s,e,"planned","plan_available",action,role),plan


def reserve(state, plan, fresh: Evidence):
    """Require a second fresh same-identity observation before reserving.

    The caller must commit this resulting reservation durably BEFORE executing.
    A planned request is not an attempt. A reserved request is never replayed.
    """
    if not isinstance(plan,dict) or not isinstance(fresh,Evidence):
        raise ValueError("invalid_plan")
    if (fresh.host_epoch!=plan.get("host_epoch") or fresh.sample_seq<=plan.get("sample_seq",MAX_COUNTER)
            or fresh.monotonic_ms>=plan.get("expires_mono_ms",0)):
        return copy.deepcopy(state),None
    s,next_plan=step(state,fresh)
    if not next_plan or any(next_plan.get(k)!=plan.get(k) for k in
                           ("action","role","incident_id","host_epoch","owner_key","generation","target_fingerprint","nonce","expires_mono_ms")):
        return s,None
    inc=s["incident"]
    inc["attempts"]+=1
    s["attempt_history"].append(dict(observed_ms=s["observed_ms"],wall_ms=fresh.wall_ms,action=plan["action"],role=plan["role"]))
    inc["used_nonces"].append(next_plan["nonce"])
    inc["last_action"],inc["last_role"],inc["last_outcome"]=plan["action"],plan["role"],"planned"
    inc["pending"]=copy.deepcopy(next_plan)
    s["sequence"]+=1
    return _note(s,fresh,"verifying","attempt_pending",plan["action"],plan["role"],"planned"),copy.deepcopy(next_plan)


def finish(state,e: Evidence,reservation,outcome):
    """Consume only the exact pending attempt. No external success == ready."""
    s=copy.deepcopy(state); inc=s["incident"]
    if (outcome not in ("simulated_ok","simulated_failed","simulated_uncertain")
            or not inc or not inc["pending"] or reservation!=inc["pending"]
            or not _enums(e) or s["epoch"]!=e.host_epoch
            or e.monotonic_ms<s["last_mono_ms"] or e.wall_ms<s["last_wall_ms"]):
        return s
    inc["pending"]=None
    inc["last_outcome"]=outcome
    inc["due_mono_ms"]=e.monotonic_ms+BACKOFF_MS[inc["attempts"]-1]
    inc["verify_until_ms"]=e.monotonic_ms+VERIFY_MS if outcome=="simulated_ok" else 0
    inc["reconcile"]=outcome=="simulated_uncertain"
    s["sequence"]+=1
    s["last_mono_ms"],s["last_wall_ms"]=e.monotonic_ms,e.wall_ms
    phase,reason=("escalated","reconciliation_required") if inc["reconcile"] else (
        ("verifying","awaiting_verification") if outcome=="simulated_ok" else ("waiting","backoff"))
    return _note(s,e,phase,reason,reservation["action"],reservation["role"],outcome)


def status(state,e: Evidence,mode="observe"):
    """Safe projection only: no owner/nonce, target, ID, path or raw probe output."""
    inc=state["incident"]
    stale=not state["guest_fresh"] or not _fresh(e) or state["reason"] in ("probe_stale","clock_changed","ledger_invalid")
    if mode not in ("observe","simulate"): raise ValueError("invalid_mode")
    action,role=_action(e,_fault(e))
    safety="protected" if e.active_visit is True or e.urgent is True else "unproven"
    if (not stale and safety!="protected" and mode=="simulate" and inc and action
            and _lease_valid(e,inc,action,role)):
        safety="leased_idle"
    return dict(v=1,supervisor_epoch=e.host_epoch,sequence=state["sequence"],
                sampled_wall_ms=e.wall_ms,sampled_monotonic_ms=e.monotonic_ms,
                mode=mode,phase=state["phase"],reason=state["reason"],
                checks=dict(task=e.task,wsl=e.wsl,process="unknown" if stale else e.process,
                            api="unknown" if stale else e.api,
                            roles={k:"unknown" for k in DETAIL_ROLES} if stale else _safe_roles(e),
                            safety=safety),
                incident=None if inc is None else {k:inc[k] for k in
                    ("ordinal","started_wall_ms","attempts","last_action","last_role","last_outcome")},
                recent=copy.deepcopy(state["recent"]))


def validate_journal(s):
    """Strict bounded disk state. Corruption is a fail-closed condition, not reset."""
    if not isinstance(s,dict) or set(s)!=set(initial()) or s.get("v")!=1:
        return False
    ints=("sample_seq","sequence","last_mono_ms","last_wall_ms","guest_seq","observed_ms","fault_count","fault_since_ms",
          "fault_last_ms","healthy_count","healthy_last_ms","ordinal")
    if not all(integer(s[k]) for k in ints) or s["phase"] not in PHASES or s["reason"] not in REASONS:
        return False
    if s["epoch"] is not None and not opaque(s["epoch"]): return False
    if (s["guest_epoch"] is not None and not opaque(s["guest_epoch"])
            or not isinstance(s["guest_seen"],list) or len(s["guest_seen"])>16
            or not all(opaque(x) for x in s["guest_seen"])
            or len(set(s["guest_seen"]))!=len(s["guest_seen"])
            or s["guest_epoch"] in s["guest_seen"]): return False
    if type(s["guest_fresh"]) is not bool: return False
    if s["fault"] is not None and (not isinstance(s["fault"],str) or s["fault"] not in {x for x in REASONS}|{"role_fault:"+r for r in ROLES}): return False
    if s["fault_count"]>FAULT_SAMPLES or s["healthy_count"]>HEALTH_SAMPLES: return False
    def transition(r):
        return (isinstance(r,dict) and set(r)=={"sequence","wall_ms","monotonic_ms","phase","reason","action","role","outcome"}
                and all(integer(r[k],1) for k in ("sequence","wall_ms","monotonic_ms"))
                and r["phase"] in PHASES and r["reason"] in REASONS and r["action"] in (None,*ACTIONS)
                and r["role"] in (None,*ROLES) and r["outcome"] in (None,*OUTCOMES))
    if (not isinstance(s["recent"],list) or len(s["recent"])>RECENT_LIMIT
            or not all(transition(r) for r in s["recent"])
            or any(a["sequence"]>=b["sequence"] for a,b in zip(s["recent"],s["recent"][1:]))
            or any(r["sequence"]>s["sequence"] for r in s["recent"])): return False
    history=s["attempt_history"]
    if (not isinstance(history,list) or len(history)>MAX_WINDOW_ATTEMPTS
            or not all(isinstance(r,dict) and set(r)=={"observed_ms","wall_ms","action","role"}
                       and integer(r["observed_ms"],0,s["observed_ms"]) and integer(r["wall_ms"],1)
                       and r["action"] in ACTIONS and r["role"] in (None,*ROLES) for r in history)
            or any(a["observed_ms"]>b["observed_ms"] for a,b in zip(history,history[1:]))): return False
    i=s["incident"]
    if i is None: return True
    if not isinstance(i,dict) or set(i)!={"ordinal","started_wall_ms","attempts","last_action","last_role","last_outcome",
                                          "used_nonces","due_mono_ms","verify_until_ms","pending","reconcile"}: return False
    if (not integer(i["ordinal"],1) or i["ordinal"]!=s["ordinal"] or not integer(i["started_wall_ms"],1)
            or not integer(i["attempts"],0,MAX_ATTEMPTS)
            or not integer(i["due_mono_ms"]) or not integer(i["verify_until_ms"])
            or i["last_action"] not in (None,*ACTIONS) or i["last_role"] not in (None,*ROLES)
            or i["last_outcome"] not in (None,*OUTCOMES) or type(i["reconcile"]) is not bool
            or not isinstance(i["used_nonces"],list) or len(i["used_nonces"])!=i["attempts"]
            or not all(opaque(n) for n in i["used_nonces"]) or len(set(i["used_nonces"]))!=i["attempts"]):
        return False
    p=i["pending"]
    if p is None: return True
    return (isinstance(p,dict) and set(p)=={"action","role","incident_id","sample_seq","host_epoch","owner_key","generation",
                                            "target_fingerprint","nonce","expires_mono_ms"}
            and p["action"] in ACTIONS and p["role"] in (None,*ROLES)
            and p["incident_id"]==i["ordinal"] and integer(p["sample_seq"],1)
            and opaque(p["host_epoch"]) and digest(p["owner_key"]) and integer(p["generation"])
            and digest(p["target_fingerprint"]) and p["nonce"] in i["used_nonces"]
            and integer(p["expires_mono_ms"],1))


def signed_lease(lease: RecoveryLease, key: bytes):
    """Simulation/enrollment seam, not a way to acquire the real runtime lock."""
    if type(key) is not bytes or len(key)!=32 or not isinstance(lease,RecoveryLease):
        raise ValueError("invalid_lease_witness")
    payload=asdict(lease)
    body=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
    return {"lease":payload,"mac":hmac.new(key,body,hashlib.sha256).hexdigest()}


def authenticated_lease(envelope, key: bytes):
    """Authenticates exact wire fields; policy still checks freshness and scope.

    Only the existing trusted dispatcher may ever hold the issuer key. The
    current real observer does not read a credential or accept any lease IPC.
    """
    if type(key) is not bytes or len(key)!=32 or not isinstance(envelope,dict) or set(envelope)!={"lease","mac"}:
        return None
    if not digest(envelope["mac"]) or not isinstance(envelope["lease"],dict): return None
    try:
        lease=RecoveryLease(**envelope["lease"])
        expected=signed_lease(lease,key)
        if not hmac.compare_digest(expected["mac"],envelope["mac"]): return None
        return lease
    except (TypeError,ValueError,UnicodeError,OverflowError,RecursionError):
        return None


def dispatcher_plan(state,evidence,envelope,issuer_key):
    """Authenticated advisory seam; caller must hold actual dispatcher fence."""
    from dataclasses import replace
    return step(state,replace(evidence,lease=authenticated_lease(envelope,issuer_key)))


def dispatcher_reserve(state,plan,second_evidence,envelope,issuer_key):
    """Second authenticated preflight; persist before any future apply."""
    from dataclasses import replace
    return reserve(state,plan,replace(second_evidence,lease=authenticated_lease(envelope,issuer_key)))
