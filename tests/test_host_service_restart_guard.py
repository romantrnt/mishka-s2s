"""Actual numeric SCM adapter through fake DLL + deterministic no-replay guards."""
from dataclasses import replace
from types import SimpleNamespace
import hashlib
import json
import pytest
from deploy.clinical import host_service_restart_guard as g
from deploy.clinical import healer_supervisor as store

EPOCH="1"*32;HOST="a"*64;BOOT="b"*64;INC="c"*64;FENCE="d"*64;KEY=b"r"*32;WALL=1_800_000_000_000
EN=g.RestartEnrollment(HOST,hashlib.sha256(KEY).hexdigest(),True)


def service(n,t,**kw):
    d=dict(host_epoch=EPOCH,sequence=n,monotonic_ms=t,wall_ms=WALL+t,state_code=3,checkpoint=0,wait_hint_ms=0,
           win32_exit=0,service_exit=0,native_query_exact=True)
    return g.ServiceObservation(**{**d,**kw})


def test_actual_numeric_stop_pending_zero_checkpoint_hint_no_progress():
    # The measured native SCM receipt was state3, CP0, WaitHint0 after the
    # authorized separate stop attempt had waited; no credit or further action.
    s=g.service_initial()
    e=service(1,1000,operation_uncertain=True);s=g.service_step(s,e)
    assert s["phase"]=="no_progress_signal"
    e=service(2,46000);s=g.service_step(s,e)
    q=g.service_status(s,e)
    assert q["state"]=="stop_pending" and q["checkpoint"]==q["wait_hint_ms"]==0 and q["phase"]=="stalled"
    assert q["operation_uncertain"] and q["pending_elapsed_ms"]==45000
    assert not q["automatic_retry_allowed"] and not q["start_authorized"] and not q["force_allowed"]
    assert g.service_state_valid(s)


def test_checkpoint_advance_relative_only_never_extends_absolute_limit():
    s=g.service_initial()
    for i,t in enumerate((1000,9000,17000,25000,33000,41000,46000),1):
        e=service(i,t,checkpoint=i,wait_hint_ms=999999)
        s=g.service_step(s,e)
        if t<46000:assert s["phase"]=="stop_pending"
    assert s["phase"]=="stalled" and s["progress_hint"]==g.SCM_MAX_WAIT_HINT_MS


def test_wait_hint_without_checkpoint_no_extension_and_regression_not_new_progress():
    s=g.service_initial();s=g.service_step(s,service(1,1000,checkpoint=5,wait_hint_ms=4000))
    s=g.service_step(s,service(2,3000,checkpoint=4,wait_hint_ms=9000))
    assert s["progress_checkpoint"]==5 and s["last_progress"]==1000
    s=g.service_step(s,service(3,5000,checkpoint=5,wait_hint_ms=999999))
    assert s["phase"]=="stalled" and s["last_progress"]==1000 and s["progress_hint"]==4000


def test_unknown_query_preserves_checkpoint_budget_and_no_fake_stopped():
    s=g.service_initial();s=g.service_step(s,service(1,1000,checkpoint=7,wait_hint_ms=8000))
    e=service(2,3000,state_code=None,checkpoint=None,wait_hint_ms=None,win32_exit=None,service_exit=None,native_query_exact=False)
    s=g.service_step(s,e)
    q=g.service_status(s,e);assert q["state"]=="unknown"
    assert s["progress_checkpoint"]==7 and s["pending_since"]==1000
    e=service(3,9000,checkpoint=6,wait_hint_ms=10000);s=g.service_step(s,e)
    assert s["phase"]=="stalled" and s["progress_checkpoint"]==7


def test_epoch_change_pending_unresolved_never_replenishes_wait_budget():
    s=g.service_step(g.service_initial(),service(1,1000,checkpoint=1,wait_hint_ms=3000))
    e=service(1,2000,host_epoch="2"*32,checkpoint=2,wait_hint_ms=5000)
    s=g.service_step(s,e)
    assert s["phase"]=="reconciliation_required" and s["pending_budget_unknown"] and s["uncertain"]
    e=service(2,5000,host_epoch="2"*32,state_code=1)
    s=g.service_step(s,e);q=g.service_status(s,e)
    assert q["state"]=="stopped" and q["phase"]=="reconciliation_required" and not q["start_authorized"]


def test_stopped_or_running_after_uncertain_does_not_authorize_start_or_retry():
    s=g.service_step(g.service_initial(),service(1,1000,operation_uncertain=True))
    for n,state in ((2,1),(3,4)):
        e=service(n,n*1000,state_code=state);s=g.service_step(s,e);q=g.service_status(s,e)
        assert q["operation_uncertain"] and not q["start_authorized"] and not q["automatic_retry_allowed"]


def test_service_status_exact_sample_and_corrupt_state_denied():
    e=service(1,1000);s=g.service_step(g.service_initial(),e)
    with pytest.raises(ValueError):g.service_status(s,service(2,2000))
    with pytest.raises(ValueError):g.service_step({**s,"progress_hint":500000},service(2,2000))


class Fn:
    def __init__(self,f):self.f=f
    def __call__(self,*args):return self.f(*args)


def test_native_scm_actual_query_code_via_fake_dll_no_control_rights(monkeypatch):
    calls=[]
    def manager(machine,database,access):calls.append(("manager",machine,database,access));return 11
    def service_open(handle,name,access):calls.append(("service",handle,name,access));return 22
    def query(handle,level,out,size,needed):
        calls.append(("query",handle,level));v=out._obj
        v.state=3;v.checkpoint=0;v.wait_hint=0;v.win32_exit=0;v.service_exit=0;v.pid=123
        return 1
    def close(handle):calls.append(("close",handle));return 1
    dll=SimpleNamespace(OpenSCManagerW=Fn(manager),OpenServiceW=Fn(service_open),QueryServiceStatusEx=Fn(query),CloseServiceHandle=Fn(close))
    monkeypatch.setattr(g,"os",SimpleNamespace(name="nt"))
    monkeypatch.setattr(g.ctypes,"WinDLL",lambda *_a,**_k:dll,raising=False)
    e=g.NativeScm().read(EPOCH,1,1000,WALL+1000,True)
    assert e.state_code==3 and e.checkpoint==e.wait_hint_ms==0 and e.native_query_exact
    assert calls==[("manager",None,None,1),("service",11,"WslService",4),("query",22,0),("close",22),("close",11)]
    assert not hasattr(dll,"ControlService") and not hasattr(dll,"StartServiceW")


def context(n,t,**kw):
    d=dict(incident_fingerprint=INC,host_fingerprint=HOST,native_boot_fingerprint=BOOT,host_epoch=EPOCH,
           sequence=n,monotonic_ms=t,wall_ms=WALL+t,fence_fingerprint=FENCE,fence_generation=7,proof_mono_ms=t,native_host_attested=True,
           independent_preboot_power_path=True,exact_boot_task_bounded_retry=True,durable_fence_attested=True,attach_closed=True,
           admission_closed=True,egress_closed=True,old_outputs_revoked=True,old_owners_retired=True,no_foreign_consumer=True,
           prior_active_urgent_clear=True,active_visit=False,urgent=False,verified_onhook=True,verified_dark=True)
    return g.RestartContext(**{**d,**kw})


def approval(n,t,**kw):
    d=dict(incident_fingerprint=INC,host_fingerprint=HOST,native_boot_fingerprint=BOOT,host_epoch=EPOCH,sequence=n,
           fence_fingerprint=FENCE,fence_generation=7,explicit_user_approval=True,user_approval_receipt_sha256="e"*64,
           nonce="2"*32,issued_mono_ms=t,expires_mono_ms=t+5000)
    return g.sign_restart_approval(g.RestartApproval(**{**d,**kw}),KEY)


def reserve():
    s,r=g.reserve_restart(g.restart_initial(),context(1,1000),EN,approval(1,1000),KEY)
    assert r and g.restart_state_valid(s)
    return s,r


@pytest.mark.parametrize("changes",[
 {"native_host_attested":False},{"independent_preboot_power_path":False},{"exact_boot_task_bounded_retry":False},
 {"durable_fence_attested":False},{"attach_closed":False},{"admission_closed":False},{"egress_closed":False},
 {"old_outputs_revoked":False},{"old_owners_retired":False},{"no_foreign_consumer":False},{"prior_active_urgent_clear":False},
 {"active_visit":None},{"active_visit":True},{"urgent":None},{"urgent":True},{"verified_onhook":False},{"verified_dark":False},
 {"fence_fingerprint":"f"*64},{"proof_mono_ms":1},{"native_boot_fingerprint":"f"*64}
])
def test_host_restart_requires_separate_current_proof(changes):
    s,r=g.reserve_restart(g.restart_initial(),context(1,7000,**changes),EN,approval(1,7000),KEY)
    assert not r and not s["records"]


@pytest.mark.parametrize("changes",[{"explicit_user_approval":False},{"incident_fingerprint":"f"*64},
                                      {"host_fingerprint":"f"*64},{"native_boot_fingerprint":"f"*64},{"sequence":2}])
def test_user_approval_exact_and_incident_bound(changes):
    s,r=g.reserve_restart(g.restart_initial(),context(1,1000),EN,approval(1,1000,**changes),KEY)
    assert r is None


def test_host_restart_no_approved_authority_default_denied():
    s,r=g.reserve_restart(g.restart_initial(),context(1,1000),g.RestartEnrollment(),approval(1,1000),KEY)
    assert not r and s==g.restart_initial()


def test_reserve_then_no_success_without_durable_final_preflight():
    s,r=reserve()
    wrong=g.finish_restart(s,r,context(2,2000),"simulated_dispatched")
    assert wrong==s
    s,ok=g.authorize_restart(s,r,context(2,2000),EN,approval(2,2000),KEY)
    assert ok
    assert g.authorize_restart(s,r,context(3,3000),EN,approval(3,3000),KEY)==(s,False)
    s=g.finish_restart(s,r,context(2,2000),"uncertain")
    assert s["records"][0]["phase"]=="uncertain"


def test_reboot_same_incident_and_lost_reply_never_replenishes_across_os_boot():
    s,r=reserve();s,ok=g.authorize_restart(s,r,context(2,2000),EN,approval(2,2000),KEY);assert ok
    s=g.finish_restart(s,r,context(2,2000),"uncertain")
    new=context(1,3000,host_epoch="3"*32,native_boot_fingerprint="f"*64)
    s=g.observe_restart(s,new);q=g.restart_status(s,new)
    assert q["budget_spent"] and q["new_boot_observed"] and not q["postboot_verified"]
    assert q["phase"]=="new_boot_observed" and not q["repeat_allowed"]
    signed=approval(1,3000,host_epoch="3"*32,native_boot_fingerprint="f"*64,nonce="4"*32,user_approval_receipt_sha256="f"*64)
    assert g.reserve_restart(s,new,EN,signed,KEY)==(s,None)
    # Duplicate/same-sample or stale positive booleans cannot validate postboot.
    duplicate=replace(new,postboot_owner_verified=True,postboot_health_verified=True)
    assert g.observe_restart(s,duplicate)==s and not g.restart_status(s,duplicate)["postboot_verified"]
    stale=replace(duplicate,sequence=2,monotonic_ms=10000,wall_ms=WALL+10000,proof_mono_ms=3000)
    assert g.observe_restart(s,stale)==s
    good=replace(new,sequence=2,monotonic_ms=5000,wall_ms=WALL+5000,proof_mono_ms=5000,postboot_owner_verified=True,postboot_health_verified=True)
    s=g.observe_restart(s,good)
    assert not g.restart_status(s,good)["postboot_verified"]
    good2=replace(good,sequence=3,monotonic_ms=7000,wall_ms=WALL+7000,proof_mono_ms=7000)
    s=g.observe_restart(s,good2)
    assert g.restart_status(s,good2)["postboot_verified"]
    another=replace(new,native_boot_fingerprint="1"*64,host_epoch="4"*32)
    assert not g.restart_status(s,another)["postboot_verified"]
    s=g.observe_restart(s,another)
    assert s["records"][0]["phase"]=="uncertain" and len(s["records"])==1


def test_crash_after_reservation_same_native_boot_no_restart_replay():
    s,r=reserve()
    new=context(1,2000,host_epoch="3"*32)
    s=g.observe_restart(s,new)
    assert s["records"][0]["phase"]=="uncertain"
    assert g.restart_status(s,new)["budget_spent"]
    assert not g.reserve_restart(s,new,EN,approval(1,2000,host_epoch="3"*32),KEY)[1]


def test_cross_incident_same_user_approval_or_nonce_never_reused():
    s,r=reserve();other=context(2,2000,incident_fingerprint="f"*64)
    assert not g.reserve_restart(s,other,EN,approval(2,2000,incident_fingerprint="f"*64),KEY)[1]
    assert not g.reserve_restart(s,other,EN,approval(2,2000,incident_fingerprint="f"*64,nonce="4"*32),KEY)[1]


def test_actual_local_atomic_demo_restart_budget_persists(tmp_path):
    tmp_path.chmod(0o700);g.demo(tmp_path)
    s=store.read_json(tmp_path/g.RESTART_JOURNAL);status=store.read_json(tmp_path/g.RESTART_STATUS)
    assert g.restart_state_valid(s) and len(s["records"])==1
    assert status["mode"]=="simulate" and status["budget_spent"] and not status["repeat_allowed"]
    assert status["phase"]=="new_boot_observed" and not status["postboot_verified"]
    assert "approval_sha256" not in json.dumps(status)


def test_old_observer_epoch_and_stale_postboot_proof_never_validate():
    s,r=reserve();s=g.finish_restart(s,r,context(1,1000),"uncertain")
    new=context(1,2000,host_epoch="3"*32,native_boot_fingerprint="f"*64)
    s=g.observe_restart(s,new)
    first=replace(new,sequence=2,monotonic_ms=4000,wall_ms=WALL+4000,proof_mono_ms=4000,postboot_owner_verified=True,postboot_health_verified=True)
    s=g.observe_restart(s,first)
    assert not g.restart_status(s,first)["postboot_verified"]
    old=replace(first,host_epoch=EPOCH,sequence=99,monotonic_ms=6000,wall_ms=WALL+6000,proof_mono_ms=6000)
    assert g.observe_restart(s,old)==s
    second=replace(first,sequence=3,monotonic_ms=6000,wall_ms=WALL+6000,proof_mono_ms=6000)
    s=g.observe_restart(s,second);assert g.restart_status(s,second)["postboot_verified"]
    stale=replace(second,sequence=4,monotonic_ms=12000,wall_ms=WALL+12000)
    assert not g.restart_status(s,stale)["postboot_verified"] and g.observe_restart(s,stale)==s


def test_host_restart_same_stamp_modified_context_cannot_claim_dispatch_or_postboot():
    s,r=reserve();e=context(2,2000)
    s,ok=g.authorize_restart(s,r,e,EN,approval(2,2000),KEY);assert ok
    assert g.finish_restart(s,r,replace(e,urgent=True),"simulated_dispatched")==s
    s=g.finish_restart(s,r,e,"uncertain")
    first=context(1,3000,host_epoch="3"*32,native_boot_fingerprint="f"*64,postboot_owner_verified=True,postboot_health_verified=True)
    s=g.observe_restart(s,first)
    second=replace(first,sequence=2,monotonic_ms=5000,wall_ms=WALL+5000,proof_mono_ms=5000)
    s=g.observe_restart(s,second);assert g.restart_status(s,second)["postboot_verified"]
    assert not g.restart_status(s,replace(second,urgent=True))["postboot_verified"]
