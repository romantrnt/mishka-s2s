"""Read-only native SCM status and durable one-host-restart budget.

No StartService/ControlService, WSL start/terminate, host reboot command,
registration, network action or live actuator. Separate explicit user and
independent guardian approval required even for the advisory restart ticket.
The actual production authority is not enrolled by this source.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import copy
import ctypes
import hashlib
import hmac
import json
import os
import re
import sys
import argparse
from pathlib import Path

if __package__:
    from . import healer_supervisor as store
else:
    import healer_supervisor as store

SCM_STATES={1:"stopped",2:"start_pending",3:"stop_pending",4:"running",5:"continue_pending",6:"pause_pending",7:"paused"}
SCM_ABSOLUTE_MS=45_000
SCM_MAX_WAIT_HINT_MS=10_000
ZERO_HINT_GRACE_MS=5_000
PROOF_MS=5_000
MAX_RECORDS=32
MAX_INT=(1<<53)-1
SERVICE="WslService"
RESTART_JOURNAL="host-restart-journal.json"
RESTART_STATUS="host-restart-status.json"


def intv(v,lo=0,hi=MAX_INT):return type(v) is int and lo<=v<=hi
def digest(v):return isinstance(v,str) and re.fullmatch(r"[a-f0-9]{64}",v) is not None
def opaque(v):return isinstance(v,str) and re.fullmatch(r"[a-f0-9]{32}",v) is not None


@dataclass(frozen=True)
class ServiceObservation:
    host_epoch:str
    sequence:int
    monotonic_ms:int
    wall_ms:int
    state_code:int|None
    checkpoint:int|None
    wait_hint_ms:int|None
    win32_exit:int|None
    service_exit:int|None
    native_query_exact:bool
    operation_uncertain:bool=False


def service_initial():
    return dict(v=1,epoch=None,sequence=0,mono=0,wall=0,state_code=None,checkpoint=None,wait_hint_ms=None,
                pending_since=None,last_progress=None,progress_hint=0,progress_checkpoint=None,pending_budget_unknown=False,uncertain=False,phase="unknown")


def service_observation_valid(e):
    return (isinstance(e,ServiceObservation) and opaque(e.host_epoch) and all(intv(getattr(e,k),1) for k in ("sequence","monotonic_ms","wall_ms"))
            and type(e.native_query_exact) is bool and type(e.operation_uncertain) is bool
            and (e.state_code is None or type(e.state_code) is int and e.state_code in SCM_STATES)
            and all(x is None or intv(x,0,0xffffffff) for x in (e.checkpoint,e.wait_hint_ms,e.win32_exit,e.service_exit))
            and (not e.native_query_exact or e.state_code in SCM_STATES and all(x is not None for x in (e.checkpoint,e.wait_hint_ms,e.win32_exit,e.service_exit))))


def service_state_valid(s):
    if not isinstance(s,dict) or set(s)!=set(service_initial()) or type(s["v"]) is not int or s["v"]!=1:return False
    if s["epoch"] is not None and not opaque(s["epoch"]):return False
    if not all(intv(s[k]) for k in ("sequence","mono","wall","progress_hint")) or s["progress_hint"]>SCM_MAX_WAIT_HINT_MS:return False
    if s["state_code"] is not None and (type(s["state_code"]) is not int or s["state_code"] not in SCM_STATES):return False
    if not all(s[k] is None or intv(s[k],0,0xffffffff) for k in ("checkpoint","wait_hint_ms","progress_checkpoint")):return False
    if not all(s[k] is None or intv(s[k],1,s["mono"]) for k in ("pending_since","last_progress")):return False
    if (s["pending_since"] is None)!=(s["last_progress"] is None):return False
    if s["pending_since"] is not None and (s["last_progress"]<s["pending_since"] or s["progress_checkpoint"] is None):return False
    return (type(s["uncertain"]) is bool and type(s["pending_budget_unknown"]) is bool
            and s["phase"] in ("unknown","observed","stop_pending","no_progress_signal","stalled","reconciliation_required"))


def service_step(state,e):
    if not service_observation_valid(e) or not service_state_valid(state):raise ValueError("invalid_scm_observation")
    s=copy.deepcopy(state)
    if s["epoch"]==e.host_epoch and e.sequence<=s["sequence"]:return s
    previous=s["state_code"];delta=e.monotonic_ms-s["mono"]
    changed=s["epoch"] is not None and (s["epoch"]!=e.host_epoch or delta<=0 or delta>300_000 or abs(e.wall_ms-s["wall"]-delta)>5000)
    s.update(epoch=e.host_epoch,sequence=e.sequence,mono=e.monotonic_ms,wall=e.wall_ms,
             uncertain=s["uncertain"] or e.operation_uncertain)
    if changed:
        # A pending native operation cannot acquire another timeout/retry
        # budget merely because the observer or the host was restarted.
        earlier_pending=s["pending_since"] is not None or previous==3
        s["uncertain"]=s["uncertain"] or earlier_pending
        s["pending_budget_unknown"]=s["pending_budget_unknown"] or earlier_pending
        s.update(pending_since=None,last_progress=None,progress_hint=0,progress_checkpoint=None,phase="reconciliation_required" if s["uncertain"] else "unknown")
    if not e.native_query_exact:
        s.update(state_code=None,checkpoint=None,wait_hint_ms=None,phase="reconciliation_required" if s["uncertain"] else "unknown")
        return s
    s.update(state_code=e.state_code,checkpoint=e.checkpoint,wait_hint_ms=e.wait_hint_ms)
    if e.state_code!=3:
        s.update(pending_since=None,last_progress=None,progress_hint=0,progress_checkpoint=None,
                 phase="reconciliation_required" if s["uncertain"] else "observed")
        return s
    if s["pending_since"] is None:
        s.update(pending_since=e.monotonic_ms,last_progress=e.monotonic_ms,progress_checkpoint=e.checkpoint,
                 progress_hint=min(e.wait_hint_ms,SCM_MAX_WAIT_HINT_MS))
    elif e.checkpoint>s["progress_checkpoint"]:
        # A real advancing SCM checkpoint can move the relative wait, never
        # the absolute deadline. WaitHint changes without progress do not.
        s.update(last_progress=e.monotonic_ms,progress_checkpoint=e.checkpoint,progress_hint=min(e.wait_hint_ms,SCM_MAX_WAIT_HINT_MS))
    # Keep a distinct highwater through unknown polls and checkpoint regression;
    # the current displayed checkpoint remains the actual numeric observation.
    elapsed=e.monotonic_ms-s["pending_since"];relative=e.monotonic_ms-s["last_progress"]
    limit=s["progress_hint"] or ZERO_HINT_GRACE_MS
    if s["pending_budget_unknown"]:
        s["phase"]="reconciliation_required"
    elif elapsed>=SCM_ABSOLUTE_MS or relative>=limit:
        s["phase"]="stalled"
    elif s["progress_hint"]==0:
        s["phase"]="no_progress_signal"
    else:s["phase"]="stop_pending"
    return s


def service_status(state,e):
    if not service_observation_valid(e) or not service_state_valid(state) or (state["epoch"],state["sequence"],state["mono"],state["wall"])!=(e.host_epoch,e.sequence,e.monotonic_ms,e.wall_ms):
        raise ValueError("scm_status_mismatch")
    pending=state["pending_since"]
    return dict(v=1,mode="observe",sampled_wall_ms=e.wall_ms,sampled_monotonic_ms=e.monotonic_ms,
        service="wsl_service",state=SCM_STATES.get(e.state_code,"unknown") if e.native_query_exact else "unknown",
        checkpoint=e.checkpoint if e.native_query_exact else None,wait_hint_ms=e.wait_hint_ms if e.native_query_exact else None,
        win32_exit=e.win32_exit if e.native_query_exact else None,service_exit=e.service_exit if e.native_query_exact else None,
        phase=state["phase"],operation_uncertain=state["uncertain"],
        pending_elapsed_ms=None if pending is None else e.monotonic_ms-pending,
        absolute_limit_ms=SCM_ABSOLUTE_MS,automatic_retry_allowed=False,force_allowed=False,
        start_authorized=False)


class NativeScm:
    """Actual fixed-name local query using only SCM CONNECT + QUERY_STATUS."""
    def read(self,host_epoch,sequence,monotonic_ms,wall_ms,operation_uncertain=False):
        if os.name!="nt":
            raise OSError("windows_required")
        from ctypes import wintypes as W
        class Status(ctypes.Structure):
            _fields_=[(x,W.DWORD) for x in ("service_type","state","controls","win32_exit","service_exit",
                                                    "checkpoint","wait_hint","pid","flags")]
        a=ctypes.WinDLL("advapi32",use_last_error=True)
        a.OpenSCManagerW.argtypes=[W.LPCWSTR,W.LPCWSTR,W.DWORD];a.OpenSCManagerW.restype=W.HANDLE
        a.OpenServiceW.argtypes=[W.HANDLE,W.LPCWSTR,W.DWORD];a.OpenServiceW.restype=W.HANDLE
        a.QueryServiceStatusEx.argtypes=[W.HANDLE,W.DWORD,ctypes.c_void_p,W.DWORD,ctypes.POINTER(W.DWORD)]
        a.QueryServiceStatusEx.restype=W.BOOL
        a.CloseServiceHandle.argtypes=[W.HANDLE];a.CloseServiceHandle.restype=W.BOOL
        unknown=ServiceObservation(host_epoch,sequence,monotonic_ms,wall_ms,None,None,None,None,None,False,operation_uncertain)
        scm=a.OpenSCManagerW(None,None,1) # SC_MANAGER_CONNECT only
        if not scm:return unknown
        try:
            svc=a.OpenServiceW(scm,SERVICE,4) # SERVICE_QUERY_STATUS only
            if not svc:return unknown
            try:
                status=Status();needed=W.DWORD()
                if not a.QueryServiceStatusEx(svc,0,ctypes.byref(status),ctypes.sizeof(status),ctypes.byref(needed)):
                    return unknown
                e=ServiceObservation(host_epoch,sequence,monotonic_ms,wall_ms,status.state,status.checkpoint,
                    status.wait_hint,status.win32_exit,status.service_exit,True,operation_uncertain)
                return e if service_observation_valid(e) else unknown
            finally:a.CloseServiceHandle(svc)
        finally:a.CloseServiceHandle(scm)


@dataclass(frozen=True)
class RestartEnrollment:
    host_fingerprint:str|None=None
    guardian_key_sha256:str|None=None
    enabled:bool=False


@dataclass(frozen=True)
class RestartContext:
    # incident_fingerprint is a durable guardian ledger identity, NOT the
    # restarting observer epoch or the OS boot identifier.
    incident_fingerprint:str
    host_fingerprint:str
    native_boot_fingerprint:str
    host_epoch:str
    sequence:int
    monotonic_ms:int
    wall_ms:int
    fence_fingerprint:str
    fence_generation:int
    proof_mono_ms:int
    native_host_attested:bool
    independent_preboot_power_path:bool
    exact_boot_task_bounded_retry:bool
    durable_fence_attested:bool
    attach_closed:bool
    admission_closed:bool
    egress_closed:bool
    old_outputs_revoked:bool
    old_owners_retired:bool
    no_foreign_consumer:bool
    prior_active_urgent_clear:bool
    active_visit:bool|None
    urgent:bool|None
    verified_onhook:bool
    verified_dark:bool
    postboot_owner_verified:bool=False
    postboot_health_verified:bool=False


@dataclass(frozen=True)
class RestartApproval:
    incident_fingerprint:str
    host_fingerprint:str
    native_boot_fingerprint:str
    host_epoch:str
    sequence:int
    fence_fingerprint:str
    fence_generation:int
    explicit_user_approval:bool
    user_approval_receipt_sha256:str
    nonce:str
    issued_mono_ms:int
    expires_mono_ms:int


def _ctx(e):
    return (isinstance(e,RestartContext) and all(digest(getattr(e,k)) for k in ("incident_fingerprint","host_fingerprint","native_boot_fingerprint","fence_fingerprint"))
            and opaque(e.host_epoch) and all(intv(getattr(e,k),1) for k in ("sequence","monotonic_ms","wall_ms","fence_generation","proof_mono_ms"))
            and all(type(getattr(e,k)) is bool for k in ("native_host_attested","independent_preboot_power_path",
              "exact_boot_task_bounded_retry","durable_fence_attested","attach_closed","admission_closed","egress_closed",
              "old_outputs_revoked","old_owners_retired","no_foreign_consumer","prior_active_urgent_clear","verified_onhook","verified_dark",
              "postboot_owner_verified","postboot_health_verified"))
            and all(x is None or type(x) is bool for x in (e.active_visit,e.urgent)))


def _approval(a):
    return (isinstance(a,RestartApproval) and all(digest(getattr(a,k)) for k in ("incident_fingerprint","host_fingerprint","native_boot_fingerprint",
                "fence_fingerprint","user_approval_receipt_sha256")) and opaque(a.host_epoch) and opaque(a.nonce)
            and all(intv(getattr(a,k),1) for k in ("sequence","fence_generation","issued_mono_ms","expires_mono_ms"))
            and type(a.explicit_user_approval) is bool and 0<a.expires_mono_ms-a.issued_mono_ms<=PROOF_MS)


def sign_restart_approval(a,key):
    if type(key) is not bytes or len(key)!=32 or not _approval(a):raise ValueError("invalid_restart_approval")
    raw=asdict(a);wire=json.dumps(raw,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
    return dict(approval=raw,mac=hmac.new(key,wire,hashlib.sha256).hexdigest())


def verify_restart_approval(witness,key):
    if type(key) is not bytes or len(key)!=32 or not isinstance(witness,dict) or set(witness)!={"approval","mac"} or not digest(witness["mac"]) or not isinstance(witness["approval"],dict):return None
    try:
        a=RestartApproval(**witness["approval"])
        return a if _approval(a) and hmac.compare_digest(sign_restart_approval(a,key)["mac"],witness["mac"]) else None
    except (ValueError,TypeError,UnicodeError,OverflowError,RecursionError):return None


def _context_sha(e):
    return hashlib.sha256(json.dumps(asdict(e),sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")).hexdigest()


def restart_initial():return dict(v=1,records=[])


def _key(en,key):
    return (isinstance(en,RestartEnrollment) and en.enabled is True and digest(en.host_fingerprint)
            and digest(en.guardian_key_sha256) and type(key) is bytes and len(key)==32
            and hmac.compare_digest(hashlib.sha256(key).hexdigest(),en.guardian_key_sha256))


def _permitted(e,en,witness,key):
    a=verify_restart_approval(witness,key) if _key(en,key) else None
    if not _ctx(e) or not a or not a.explicit_user_approval:return False
    if any(getattr(e,k)!=getattr(a,k) for k in ("incident_fingerprint","host_fingerprint","native_boot_fingerprint","host_epoch","sequence","fence_fingerprint","fence_generation")):return False
    if en.host_fingerprint!=e.host_fingerprint or not a.issued_mono_ms<=e.monotonic_ms<a.expires_mono_ms or not 0<=e.monotonic_ms-e.proof_mono_ms<=PROOF_MS:return False
    return (e.active_visit is False and e.urgent is False and
            all(getattr(e,k) is True for k in ("native_host_attested","independent_preboot_power_path",
                "exact_boot_task_bounded_retry","durable_fence_attested","attach_closed","admission_closed","egress_closed",
                "old_outputs_revoked","old_owners_retired","no_foreign_consumer","prior_active_urgent_clear","verified_onhook","verified_dark")))


def restart_state_valid(s):
    if not isinstance(s,dict) or set(s)!={"v","records"} or s["v"]!=1 or not isinstance(s["records"],list) or len(s["records"])>MAX_RECORDS:return False
    seen=set()
    for r in s["records"]:
        if (not isinstance(r,dict) or set(r)!={"incident_fingerprint","host_fingerprint","old_boot_fingerprint","host_epoch","reservation_seq","reserved_wall_ms",
            "fence_fingerprint","fence_generation","approval_sha256","nonce","expires_mono_ms","authorized_seq","phase","new_boot_fingerprint",
            "last_epoch","last_seq","last_mono","last_wall","seen_epochs","postboot_count","last_postboot_mono","last_context_digest","authorized_context_digest"}
            or not all(digest(r[k]) for k in ("incident_fingerprint","host_fingerprint","old_boot_fingerprint","fence_fingerprint","approval_sha256"))
            or not opaque(r["host_epoch"]) or not opaque(r["nonce"])
            or not all(intv(r[k],1) for k in ("reservation_seq","reserved_wall_ms","fence_generation","expires_mono_ms"))
            or r["authorized_seq"] is not None and not intv(r["authorized_seq"],r["reservation_seq"]+1)
            or not opaque(r["last_epoch"]) or not digest(r["last_context_digest"]) or not all(intv(r[k],1) for k in ("last_seq","last_mono","last_wall"))
            or (r["authorized_seq"] is None and r["authorized_context_digest"] is not None)
            or (r["authorized_seq"] is not None and not digest(r["authorized_context_digest"]))
            or not isinstance(r["seen_epochs"],list) or len(r["seen_epochs"])>16 or not all(opaque(x) for x in r["seen_epochs"])
            or len(set(r["seen_epochs"]))!=len(r["seen_epochs"]) or r["last_epoch"] in r["seen_epochs"]
            or not intv(r["postboot_count"],0,2) or not intv(r["last_postboot_mono"],0,r["last_mono"])
            or r["phase"] not in ("reserved","blocked_after_reservation","simulated_dispatched","uncertain","new_boot_observed","verified_postboot")
            or r["new_boot_fingerprint"] is not None and (not digest(r["new_boot_fingerprint"]) or r["new_boot_fingerprint"]==r["old_boot_fingerprint"])):return False
        key=(r["incident_fingerprint"],r["host_fingerprint"])
        if key in seen:return False
        seen.add(key)
    return True


def reserve_restart(state,e,en,witness,key):
    """One budget per exact durable incident+host across observer/OS boots."""
    if not restart_state_valid(state):raise ValueError("restart_ledger_invalid")
    s=copy.deepcopy(state)
    if not _permitted(e,en,witness,key):return s,None
    a=verify_restart_approval(witness,key)
    if len(s["records"])>=MAX_RECORDS or any((r["incident_fingerprint"]==e.incident_fingerprint and r["host_fingerprint"]==e.host_fingerprint)
            or r["nonce"]==a.nonce or r["approval_sha256"]==a.user_approval_receipt_sha256 for r in s["records"]):return s,None
    reservation=dict(incident_fingerprint=e.incident_fingerprint,host_fingerprint=e.host_fingerprint,
        old_boot_fingerprint=e.native_boot_fingerprint,host_epoch=e.host_epoch,reservation_seq=e.sequence,reserved_wall_ms=e.wall_ms,
        fence_fingerprint=e.fence_fingerprint,fence_generation=e.fence_generation,
        approval_sha256=a.user_approval_receipt_sha256,nonce=a.nonce,expires_mono_ms=a.expires_mono_ms,
        authorized_seq=None,phase="reserved",new_boot_fingerprint=None,last_epoch=e.host_epoch,last_seq=e.sequence,
        last_mono=e.monotonic_ms,last_wall=e.wall_ms,last_context_digest=_context_sha(e),authorized_context_digest=None,
        seen_epochs=[],postboot_count=0,last_postboot_mono=0)
    s["records"].append(reservation)
    return s,copy.deepcopy(reservation)


def _record(state,reservation):
    return next((r for r in state["records"] if r["incident_fingerprint"]==reservation.get("incident_fingerprint")
                 and r["host_fingerprint"]==reservation.get("host_fingerprint") and r["nonce"]==reservation.get("nonce")
                 and r["approval_sha256"]==reservation.get("approval_sha256") and r["old_boot_fingerprint"]==reservation.get("old_boot_fingerprint")
                 and r["host_epoch"]==reservation.get("host_epoch") and r["reservation_seq"]==reservation.get("reservation_seq")
                 and r["fence_fingerprint"]==reservation.get("fence_fingerprint") and r["fence_generation"]==reservation.get("fence_generation")
                 and r["expires_mono_ms"]==reservation.get("expires_mono_ms")),None)


def authorize_restart(state,reservation,e,en,witness,key):
    """Separate fresh signed readback AFTER caller durably saves reservation."""
    if not restart_state_valid(state):raise ValueError("restart_ledger_invalid")
    s=copy.deepcopy(state);r=_record(s,reservation)
    if (r is None or r["phase"]!="reserved" or r["authorized_seq"] is not None or not _permitted(e,en,witness,key)
            or r["last_epoch"]!=r["host_epoch"] or r["last_seq"]!=r["reservation_seq"]
            or e.sequence<=r["reservation_seq"] or e.monotonic_ms<=r["last_mono"] or e.host_epoch!=r["host_epoch"] or e.native_boot_fingerprint!=r["old_boot_fingerprint"]
            or e.incident_fingerprint!=r["incident_fingerprint"] or e.host_fingerprint!=r["host_fingerprint"]
            or e.fence_fingerprint!=r["fence_fingerprint"] or e.fence_generation!=r["fence_generation"]
            or e.monotonic_ms>=r["expires_mono_ms"]):return s,False
    a=verify_restart_approval(witness,key)
    if a.nonce!=r["nonce"] or a.user_approval_receipt_sha256!=r["approval_sha256"]:return s,False
    r["authorized_seq"]=e.sequence;r["authorized_context_digest"]=_context_sha(e)
    r.update(last_seq=e.sequence,last_mono=e.monotonic_ms,last_wall=e.wall_ms,last_context_digest=_context_sha(e))
    return s,True


def finish_restart(state,reservation,e,outcome):
    """Simulated dispatch or uncertain result; even timeout spends budget."""
    if not restart_state_valid(state):raise ValueError("restart_ledger_invalid")
    s=copy.deepcopy(state);r=_record(s,reservation)
    if (r is None or r["phase"]!="reserved" or outcome not in ("simulated_dispatched","uncertain","blocked_after_reservation")
            or not _ctx(e) or e.host_epoch!=r["host_epoch"] or e.native_boot_fingerprint!=r["old_boot_fingerprint"]
            or e.incident_fingerprint!=r["incident_fingerprint"] or e.host_fingerprint!=r["host_fingerprint"]):return s
    if outcome=="simulated_dispatched" and (r["authorized_seq"]!=e.sequence or r["last_seq"]!=e.sequence
            or r["last_mono"]!=e.monotonic_ms or r["last_wall"]!=e.wall_ms or r["authorized_context_digest"]!=_context_sha(e)):return s
    r["phase"]=outcome
    return s


def observe_restart(state,e):
    """New OS boot observation is not permission, service readiness or retry."""
    if not restart_state_valid(state) or not _ctx(e):raise ValueError("restart_ledger_invalid")
    s=copy.deepcopy(state)
    for r in s["records"]:
        if r["incident_fingerprint"]!=e.incident_fingerprint or r["host_fingerprint"]!=e.host_fingerprint:continue
        if not e.native_host_attested or not 0<=e.monotonic_ms-e.proof_mono_ms<=PROOF_MS:continue
        same_epoch=e.host_epoch==r["last_epoch"]
        if same_epoch:
            if e.sequence<=r["last_seq"] or e.monotonic_ms<=r["last_mono"]:continue
            delta=e.monotonic_ms-r["last_mono"]
            if abs(e.wall_ms-r["last_wall"]-delta)>5000:
                r["postboot_count"]=0;r["last_postboot_mono"]=0
                if r["phase"]=="verified_postboot":r["phase"]="new_boot_observed"
                r.update(last_seq=e.sequence,last_mono=e.monotonic_ms,last_wall=e.wall_ms,last_context_digest=_context_sha(e))
                continue
        else:
            if e.host_epoch in r["seen_epochs"]:continue
            r["seen_epochs"]=(r["seen_epochs"]+[r["last_epoch"]])[-16:]
            r["last_epoch"]=e.host_epoch;r["postboot_count"]=0;r["last_postboot_mono"]=0
        r.update(last_seq=e.sequence,last_mono=e.monotonic_ms,last_wall=e.wall_ms,last_context_digest=_context_sha(e))
        if e.native_boot_fingerprint==r["old_boot_fingerprint"]:
            if e.host_epoch!=r["host_epoch"] and r["phase"]=="reserved":r["phase"]="uncertain"
            continue
        if r["new_boot_fingerprint"] is None:r["new_boot_fingerprint"]=e.native_boot_fingerprint;r["phase"]="new_boot_observed"
        # Additional OS boot changes aren't a new opportunity to restart.
        if r["new_boot_fingerprint"]!=e.native_boot_fingerprint:
            r["phase"]="uncertain";r["postboot_count"]=0;r["last_postboot_mono"]=0
        elif e.postboot_owner_verified and e.postboot_health_verified:
            if not r["postboot_count"] or e.monotonic_ms-r["last_postboot_mono"]>=2000:
                r["postboot_count"]=min(2,r["postboot_count"]+1);r["last_postboot_mono"]=e.monotonic_ms
            if r["postboot_count"]>=2:r["phase"]="verified_postboot"
        else:
            r["postboot_count"]=0;r["last_postboot_mono"]=0
            if r["phase"]=="verified_postboot":r["phase"]="new_boot_observed"
    return s


def restart_status(state,e,mode="observe"):
    if not restart_state_valid(state) or not _ctx(e) or mode not in ("observe","simulate"):raise ValueError("restart_status_invalid")
    record=next((x for x in state["records"] if x["incident_fingerprint"]==e.incident_fingerprint and x["host_fingerprint"]==e.host_fingerprint),None)
    return dict(v=1,mode=mode,sampled_wall_ms=e.wall_ms,sampled_monotonic_ms=e.monotonic_ms,
        approval_required=True,budget_spent=record is not None,repeat_allowed=False,
        phase=record["phase"] if record else "not_reserved",
        new_boot_observed=bool(record and record["new_boot_fingerprint"] is not None),
        postboot_verified=bool(record and record["phase"]=="verified_postboot" and record["new_boot_fingerprint"]==e.native_boot_fingerprint
                              and e.native_host_attested and e.postboot_owner_verified and e.postboot_health_verified
                              and 0<=e.monotonic_ms-e.proof_mono_ms<=PROOF_MS
                              and (record["last_epoch"],record["last_seq"],record["last_mono"],record["last_wall"])==
                                  (e.host_epoch,e.sequence,e.monotonic_ms,e.wall_ms) and record["last_context_digest"]==_context_sha(e)),
        actual_restart_executor=False)


def demo(path):
    """One simulated lost reply across new observer and native boot epochs."""
    path=store.private_dir(path)
    base=1_800_000_000_000;key=b"r"*32;incident="a"*64;host="b"*64;boot="c"*64;epoch="1"*32;fence="d"*64
    en=RestartEnrollment(host,hashlib.sha256(key).hexdigest(),True)
    def ctx(seq,t,**kw):
        fields=dict(incident_fingerprint=incident,host_fingerprint=host,native_boot_fingerprint=boot,host_epoch=epoch,sequence=seq,
                    monotonic_ms=t,wall_ms=base+t,fence_fingerprint=fence,fence_generation=1,proof_mono_ms=t,native_host_attested=True,
                    independent_preboot_power_path=True,exact_boot_task_bounded_retry=True,durable_fence_attested=True,attach_closed=True,
                    admission_closed=True,egress_closed=True,old_outputs_revoked=True,old_owners_retired=True,no_foreign_consumer=True,
                    prior_active_urgent_clear=True,active_visit=False,urgent=False,verified_onhook=True,verified_dark=True)
        return RestartContext(**{**fields,**kw})
    def warrant(seq,t):
        return sign_restart_approval(RestartApproval(incident,host,boot,epoch,seq,fence,1,True,"e"*64,"2"*32,t,t+5000),key)
    with store.Ledger(path):
        if (path/RESTART_JOURNAL).exists() or (path/RESTART_STATUS).exists() or (path/store.JOURNAL).exists():raise ValueError("blank_demo_directory_required")
        s,r=reserve_restart(restart_initial(),ctx(1,1000),en,warrant(1,1000),key)
        if not r:raise ValueError("simulation_reservation")
        store.write_json(path,RESTART_JOURNAL,s)
        s,ok=authorize_restart(s,r,ctx(2,2000),en,warrant(2,2000),key)
        if not ok:raise ValueError("simulation_preflight")
        store.write_json(path,RESTART_JOURNAL,s)
        # No real command; demonstrate ambiguous result persisted.
        s=finish_restart(s,r,ctx(2,2000),"uncertain");store.write_json(path,RESTART_JOURNAL,s)
        new=ctx(1,3000,host_epoch="3"*32,native_boot_fingerprint="f"*64)
        s=observe_restart(store.read_json(path/RESTART_JOURNAL),new)
        store.write_json(path,RESTART_JOURNAL,s)
        result=restart_status(s,new,"simulate");store.write_json(path,RESTART_STATUS,result)
        if result["phase"]!="new_boot_observed" or not result["budget_spent"] or result["postboot_verified"]:raise ValueError("simulation_invariant")
        print("SIMULATION only: one reserved host restart, uncertain reply, different OS boot observed; no retry budget replenished, postboot readiness unverified.")


def main(argv=None):
    main=argparse.ArgumentParser(description=__doc__);sub=main.add_subparsers(dest="action")
    p=sub.add_parser("simulate");p.add_argument("--state-dir",required=True,type=Path)
    a=main.parse_args(argv)
    if not a.action:main.print_help();return 0
    try:demo(a.state_dir);return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        print("Host restart simulation unavailable; no native action executed.",file=sys.stderr);return 2

if __name__=="__main__":raise SystemExit(main())


@dataclass(frozen=True)
class CompoundPending:
    """Own command wait budget anchored at durable dispatch, not first poll."""
    operation:str
    host_epoch:str
    started_mono_ms:int
    last_sequence:int
    last_mono_ms:int
    checkpoint:int|None=None
    progress_mono_ms:int|None=None
    progress_hint_ms:int=0
    phase:str="waiting"


def compound_pending(operation,host_epoch,issued_mono_ms,sequence):
    if operation not in ("stop_service","start_service") or not opaque(host_epoch) or not intv(issued_mono_ms,1) or not intv(sequence,1):raise ValueError("compound_pending")
    return CompoundPending(operation,host_epoch,issued_mono_ms,sequence,issued_mono_ms)


def compound_pending_step(p,e):
    """Stop/start checkpoint wait, absolute bound never extended by progress.
    Timeout/stall never becomes success on a late terminal; no force/retry.
    """
    from dataclasses import replace
    if not isinstance(p,CompoundPending) or p.operation not in ("stop_service","start_service") or not service_observation_valid(e):raise ValueError("compound_pending")
    if p.phase in ("terminal","stalled","uncertain"):return p
    if e.host_epoch!=p.host_epoch or e.monotonic_ms<p.last_mono_ms:return replace(p,phase="uncertain")
    if e.sequence<=p.last_sequence or e.monotonic_ms==p.last_mono_ms:return p
    q=replace(p,last_sequence=e.sequence,last_mono_ms=e.monotonic_ms)
    if e.operation_uncertain or not e.native_query_exact:return replace(q,phase="uncertain")
    if e.monotonic_ms-p.started_mono_ms>=SCM_ABSOLUTE_MS:return replace(q,phase="stalled")
    pending,terminal=(3,1) if p.operation=="stop_service" else (2,4)
    if e.state_code==terminal:
        if e.win32_exit!=0 or e.service_exit!=0:return replace(q,phase="uncertain")
        return replace(q,phase="terminal")
    if e.state_code!=pending:return replace(q,phase="uncertain")
    if p.checkpoint is None or e.checkpoint>p.checkpoint:
        q=replace(q,checkpoint=e.checkpoint,progress_mono_ms=e.monotonic_ms,progress_hint_ms=min(e.wait_hint_ms,SCM_MAX_WAIT_HINT_MS))
    if q.progress_mono_ms is None:return replace(q,phase="uncertain")
    if e.monotonic_ms-q.progress_mono_ms>=(q.progress_hint_ms or ZERO_HINT_GRACE_MS):return replace(q,phase="stalled")
    return replace(q,phase="waiting")
