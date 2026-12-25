"""Measured-safe replay and synthetic independent host guardian fault matrix.

No actual native executor, WSL call, task registration, hub or USB action.
"""
from dataclasses import replace
from pathlib import Path
import copy
import hashlib
import json
import random
import pytest
from deploy.clinical import host_orchestration as o
from deploy.clinical import host_orchestration_runner as run
from deploy.clinical import healer_supervisor as store

EPOCH="1"*32;TARGET="a"*64;OWNER="b"*64;FENCE="c"*64;WSL="d"*64
KEY=b"s"*32;WALL=1_800_000_000_000;NEW="e"*64
EN=o.Enrollment(TARGET,WSL,hashlib.sha256(KEY).hexdigest(),True,True)


def fact(v,t):return o.Fact(v,t)
def roles(t,*,present=False,bound=False):
    return tuple(o.RoleObservation(r,fact("present" if present else "missing",t),
        fact("bound" if bound else "unknown",t),1 if present else 0,1 if bound else 0,0,True,
        hashlib.sha256(r.encode()).hexdigest()) for r in o.CHAIN)


def branch(t,*,returned=False,**kw):
    d=dict(observed_mono_ms=t,target_fingerprint=TARGET,exact_enrolled=True,dedicated=True,
           target_matches=0 if returned else 1,target_bus_count=0 if returned else 1,
           problem_code=None if returned else 43,parent_healthy=True,parent_known=True,other_same_port_count=0,
           present_child_count=0,target_owned_or_shared_count=0,original_hub_present=returned,
           expected_role_set=o.CHAIN,original_hub_exact=returned,returned_roles_exact=returned)
    return o.BranchObservation(**{**d,**kw})


def fence(t,**kw):
    d=dict(observed_mono_ms=t,host_epoch=EPOCH,incident_id=1,generation=1,fence_fingerprint=FENCE,owner_key=OWNER,
           attested=True,closed=True,attach_closed=True,admission_closed=True,egress_closed=True,
           old_outputs_revoked=True,prior_active_urgent_clear=True,resolved_protected_epoch=None,resolved_protected_seq=0)
    return o.FenceObservation(**{**d,**kw})


def wsl(t,**kw):
    d=dict(observed_mono_ms=t,distro_fingerprint=WSL,exact_enrolled=True,dedicated=True,registered_count=1,
           running_count=1,exact_registered_target=True,exact_running_target=True,foreign_clients=0,unknown_clients=0,
           boot_owner_exact=True,old_owner_fenced=True)
    return o.WslObservation(**{**d,**kw})


def ev(seq,t,**kw):
    d=dict(host_epoch=EPOCH,sample_seq=seq,monotonic_ms=t,wall_ms=WALL+t,windows=fact("alive",t),usbipd=fact("reachable",t),
           wsl_listed=fact("running",t),wsl_shell=fact("unresponsive",t),guest=fact("timeout",t),core=fact("unknown",t),
           api=fact("timeout",t),observer=fact("missing",t),power=fact("verified",t),visit=fact("unknown",t),
           boot_task=fact("running",t),observer_task=fact("ready",t),boot_retry_policy=fact("bounded_3x1m",t),
           roles=roles(t),branch=branch(t),wsl=wsl(t),fence=fence(t))
    return o.HostEvidence(**{**d,**kw})


def lease(seq,t,**kw):
    d=dict(action="native_upstream_reenumerate",target_fingerprint=TARGET,host_epoch=EPOCH,incident_id=1,
           generation=1,owner_key=OWNER,nonce="2"*32,issued_mono_ms=t,expires_mono_ms=t+5000,observed_seq=seq,
           fence_fingerprint=FENCE,maintenance_held=True,durable_ack=True,attach_closed=True,admission_closed=True,egress_closed=True,
           old_outputs_revoked=True,cleanup_complete=False,inflight_drained=True,no_foreign_consumer=True,
           active_visit=None,urgent=None,verified_onhook=False,verified_dark=False,onhook_mono_ms=None,dark_mono_ms=None,
           physical_isolation_attested=True,attach_dispatch_exclusive=True,fence_readback=True,output_behavior_qualified=True,
           guest_cleanup_known=False,prior_active_urgent_clear=True,resolved_protected_epoch=None,resolved_protected_seq=0)
    return o.HostRecoveryLease(**{**d,**kw})


def witness(seq,t,**kw):return o.sign_host_lease(lease(seq,t,**kw),KEY)


def base(**kw):
    s=o.initial()
    for i,t in enumerate((1000,16000,31000),1):
        s,p=o.step(s,ev(i,t,**kw),EN)
        assert p is None
    return s


def plan():
    s=base();s,p=o.step(s,ev(4,32000),EN,witness(4,32000),KEY)
    assert p is not None
    return s,p


def reserved():
    s,p=plan();s,r=o.reserve(s,p,ev(5,33000),EN,witness(5,33000),KEY)
    assert r and o.valid_state(s) and s["incident"]["final_authorized_seq"] is None
    return s,r


def native_done():
    s,r=reserved();e=ev(6,34000)
    s,ok=o.final_preflight(s,r,e,EN,witness(6,34000),KEY)
    assert ok and o.valid_state(s)
    s=o.finish(s,r,e,"simulated_native_ok")
    assert s["incident"]["native_enumeration"]=="pending" and o.valid_state(s)
    for n,t in ((7,36000),(8,41000)):
        e=ev(n,t,roles=roles(t,present=True),branch=branch(t,returned=True))
        s,p=o.step(s,e,EN);assert p is None
    assert s["incident"]["native_enumeration"]=="observed"
    return s,e


def test_all_lost_code43_is_diagnosis_without_real_authority():
    s=base()
    for i,t in ((4,32000),(5,62000),(6,92000)):
        s,p=o.step(s,ev(i,t),o.Enrollment())
        assert not p and s["phase"]=="blocked" and s["reason"]=="authority_unenrolled"
    assert o.classify(ev(1,1000))=="all_roles_lost_code43"
    assert not s["incident"]["attempts"]


@pytest.mark.parametrize("changes",[
 {"maintenance_held":False},{"durable_ack":False},{"attach_closed":False},{"admission_closed":False},
 {"egress_closed":False},{"old_outputs_revoked":False},{"inflight_drained":False},{"no_foreign_consumer":False},
 {"attach_dispatch_exclusive":False},{"fence_readback":False},{"physical_isolation_attested":False},
 {"output_behavior_qualified":False},{"prior_active_urgent_clear":False},{"active_visit":True},{"urgent":True},
 {"guest_cleanup_known":True,"cleanup_complete":False},{"owner_key":"f"*64},{"target_fingerprint":"f"*64},
 {"incident_id":2},{"generation":2},{"host_epoch":"f"*32},{"observed_seq":3},{"fence_fingerprint":"f"*64},
])
def test_bad_native_permission_never_plans(changes):
    s=o.initial()
    for i,t in enumerate((1000,16000,31000),1):s,_=o.step(s,ev(i,t),EN)
    s,p=o.step(s,ev(4,32000),EN,witness(4,32000,**changes),KEY)
    assert p is None and not s["incident"]["attempts"]


@pytest.mark.parametrize("changes",[
 {"guest_cleanup_known":False,"cleanup_complete":True},
 {"verified_onhook":False,"onhook_mono_ms":32000},{"verified_dark":False,"dark_mono_ms":32000},
 {"verified_onhook":True,"onhook_mono_ms":None},{"verified_dark":True,"dark_mono_ms":None},
 {"expires_mono_ms":38001},{"resolved_protected_epoch":None,"resolved_protected_seq":2}])
def test_inconsistent_guardian_proof_not_signable(changes):
    with pytest.raises(ValueError):witness(4,32000,**changes)


@pytest.mark.parametrize("changes",[
 {"target_matches":2},{"target_bus_count":0},{"dedicated":False},{"exact_enrolled":False},
 {"problem_code":42},{"parent_healthy":False},{"parent_known":False},{"other_same_port_count":1},
 {"present_child_count":1},{"target_owned_or_shared_count":1},{"original_hub_present":True},
 {"expected_role_set":("hid","audio")},{"target_fingerprint":"f"*64},
])
def test_native_exact_branch_proof_fail_closed(changes):
    s=base();s,p=o.step(s,ev(4,32000,branch=branch(32000,**changes)),EN,witness(4,32000),KEY)
    assert p is None and not s["incident"]["attempts"]


@pytest.mark.parametrize("rolechange",[
 {"bus_count":1},{"attached_count":1},{"shared_count":1},{"exact_enrolled":False},
 {"native":o.Fact("missing",1000)},{"native":o.Fact("ambiguous",32000)},
])
def test_all_three_actual_native_roles_absent_no_claim_required(rolechange):
    r=list(roles(32000));r[0]=replace(r[0],**rolechange)
    s,p=o.step(base(),ev(4,32000,roles=tuple(r)),EN,witness(4,32000),KEY)
    assert p is None


@pytest.mark.parametrize("change",["stale_fence","missing_fence","open_fence","power_unknown","usbip_unavailable","remote_maintenance","known_urgent","unqualified"])
def test_no_action_if_any_independent_proof_missing(change):
    d={}
    if change=="stale_fence":d["fence"]=fence(1)
    if change=="missing_fence":d["fence"]=None
    if change=="open_fence":d["fence"]=fence(32000,closed=False)
    if change=="power_unknown":d["power"]=fact("unknown",32000)
    if change=="usbip_unavailable":d["usbipd"]=fact("unavailable",32000)
    if change=="remote_maintenance":d["remote_maintenance"]=True
    if change=="known_urgent":d["visit"]=fact("urgent",32000)
    en=replace(EN,quarantine_qualified=False) if change=="unqualified" else EN
    s,p=o.step(base(),ev(4,32000,**d),en,witness(4,32000),KEY)
    assert p is None


def test_previous_active_unknown_latch_requires_exact_durable_resolution():
    s=o.initial()
    s,_=o.step(s,ev(1,1000,visit=fact("active",1000)),EN)
    assert s["protected_epoch"]==EPOCH and s["protected_seq"]==1
    for i,t in ((2,16000),(3,31000)):s,_=o.step(s,ev(i,t),EN)
    s,p=o.step(s,ev(4,32000),EN,witness(4,32000),KEY)
    assert p is None and s["reason"]=="protected_owner"
    f=fence(33000,resolved_protected_epoch=EPOCH,resolved_protected_seq=1)
    s,p=o.step(s,ev(5,33000,fence=f),EN,witness(5,33000,resolved_protected_epoch=EPOCH,resolved_protected_seq=1),KEY)
    assert p and p["action"]=="native_upstream_reenumerate"
    assert s["protected_seq"]==1


def test_final_requires_exact_reservation_and_no_intervening_poll():
    s,r=reserved()
    later,p=o.step(s,ev(6,34000,visit=fact("urgent",34000)),EN)
    assert not p and later["protected_seq"]==6
    wrong=o.finish(later,r,ev(6,34000,visit=fact("urgent",34000)),"simulated_native_ok")
    assert wrong==later and wrong["incident"]["pending"]==r
    after,ok=o.final_preflight(later,r,ev(7,35000),EN,witness(7,35000),KEY)
    assert not ok
    assert after["incident"]["final_authorized_seq"] is None


def test_native_enumeration_only_never_guest_admission():
    s,e=native_done()
    q=o.status(s,e,"simulate")
    assert q["verification"]["native_enumeration"]=="observed"
    assert q["verification"]["guest_rebind"]==q["verification"]["hook"]==q["verification"]["dark"]=="unverified"
    assert q["verification"]["admission"]=="closed" and q["verification"]["runtime"]=="not_ready"
    assert q["failure_class"]=="wsl_unresponsive" and q["mode"]=="simulate"
    assert q["layers"]["guest_roles"]["hid"]=="unknown"
    assert TARGET not in json.dumps(q) and FENCE not in json.dumps(q)
    with pytest.raises(ValueError):o.status(s,replace(e,monotonic_ms=e.monotonic_ms+1))


def test_actual_native_enum_proof_ages_independently():
    s,e=native_done()
    n=46001
    newer=ev(9,n,roles=e.roles,branch=e.branch)
    s,_=o.step(s,newer,EN)
    q=o.status(s,newer)
    assert q["verification"]["native_enumeration"]=="unverified"
    assert q["layer_age_ms"]["branch"]==5001


def rebind_sample(seq,t):
    r=o.RebindObservation(t,EPOCH,1,FENCE,1,NEW,2,True,True,True,True,True,True,True,True,True)
    return ev(seq,t,roles=roles(t,present=True,bound=True),branch=branch(t,returned=True),
              guest=fact("fresh",t),core=fact("owned",t),wsl_shell=fact("responsive",t),api=fact("degraded",t),
              rebind=r)


def open_sample(seq,t):
    opened=o.OpenObservation(t,EPOCH,1,FENCE,1,NEW,2,True,True,True,True)
    f=fence(t,owner_key=NEW,closed=False,attach_closed=False,admission_closed=False,egress_closed=False)
    return ev(seq,t,roles=roles(t,present=True,bound=True),branch=branch(t,returned=True),
        guest=fact("fresh",t),core=fact("owned",t),wsl_shell=fact("responsive",t),api=fact("ready",t),
        observer=fact("fresh",t),observer_task=fact("running",t),fence=f,opened=opened)


def test_native_to_exact_guest_handoff_to_new_independent_permit_then_two_health():
    s,_=native_done();e=rebind_sample(9,44000)
    s,p=o.step(s,e,EN);assert p is None and s["phase"]=="handoff"
    q=o.status(s,e,"simulate")
    assert q["verification"]["guest_rebind"]=="observed" and q["verification"]["admission"]=="handoff_only"
    assert q["verification"]["runtime"]=="not_ready"
    next_e=open_sample(10,47000)
    s,p=o.step(s,next_e,EN);assert p is None and s["phase"]=="handoff"
    assert o.status(s,next_e,"simulate")["verification"]["admission"]=="observed_open"
    next_e=open_sample(11,50000)
    s,p=o.step(s,next_e,EN);assert p is None and s["phase"]=="recovered" and s["incident"] is None
    q=o.status(s,next_e,"simulate")
    assert q["recovery_completion"]["kind"]=="verified_handoff_open"
    assert q["verification"]["guest_rebind"]=="unverified" # historical outcome, not stale current proof
    assert o.valid_state(s)


@pytest.mark.parametrize("field",["attested","changed_host_generation","changed_guest_generation","old_owner_released",
                                   "all_required_guest_bound","verified_onhook","fresh_dark_host_write","current_dark_writer","handoff_only"])
def test_failed_rebind_cannot_handoff(field):
    s,_=native_done();e=rebind_sample(9,44000);e=replace(e,rebind=replace(e.rebind,**{field:False}))
    s,p=o.step(s,e,EN);assert not p and s["incident"]["rebind"] is None
    assert o.status(s,e)["verification"]["guest_rebind"]=="unverified"


def test_guest_proof_does_not_open_without_independent_fence_and_owner():
    s,_=native_done();e=rebind_sample(9,44000);s,_=o.step(s,e,EN)
    o1=open_sample(10,47000)
    o1=replace(o1,fence=fence(47000)) # still closed old fence
    s,p=o.step(s,o1,EN);assert not p and s["incident"] and s["phase"]=="handoff"
    assert o.status(s,o1)["verification"]["admission"]!="observed_open"


def wsl_e(seq,t,**kw):
    d=dict(roles=roles(t,present=True),branch=branch(t,returned=True),visit=fact("clear",t))
    return ev(seq,t,**{**d,**kw})


def wsl_lease(seq,t,**kw):
    d=dict(action="terminate_exact_wsl",target_fingerprint=WSL,guest_cleanup_known=True,cleanup_complete=True,
           active_visit=False,urgent=False,verified_onhook=True,verified_dark=True,onhook_mono_ms=t,dark_mono_ms=t)
    return witness(seq,t,**{**d,**kw})


def wsl_base():
    s=o.initial()
    for seq,t in ((1,1000),(2,16000),(3,31000)):s,_=o.step(s,wsl_e(seq,t),EN)
    return s


@pytest.mark.parametrize("fields",[{"unknown_clients":1},{"foreign_clients":1},{"running_count":2},{"registered_count":2},
                                   {"dedicated":False},{"exact_enrolled":False},{"boot_owner_exact":False},
                                   {"old_owner_fenced":False},{"distro_fingerprint":"f"*64}])
def test_wsl_listed_only_target_never_sufficient_for_termination(fields):
    s,p=o.step(wsl_base(),wsl_e(4,32000,wsl=wsl(32000,**fields)),EN,wsl_lease(4,32000),KEY)
    assert not p and s["reason"]=="wsl_consumers_unproved"


@pytest.mark.parametrize("fields",[{"active_visit":None},{"urgent":None},{"verified_onhook":False,"onhook_mono_ms":None},
                                   {"verified_dark":False,"dark_mono_ms":None},{"guest_cleanup_known":False,"cleanup_complete":False},
                                   {"onhook_mono_ms":1},{"dark_mono_ms":1}])
def test_wsl_stricter_actual_hook_dark_clean_visit_required(fields):
    s,p=o.step(wsl_base(),wsl_e(4,32000),EN,wsl_lease(4,32000,**fields),KEY)
    assert not p


def test_wsl_one_shot_uncertainty_no_retry_even_when_list_stopped():
    s,p=o.step(wsl_base(),wsl_e(4,32000),EN,wsl_lease(4,32000),KEY)
    assert p["action"]=="terminate_exact_wsl"
    s,r=o.reserve(s,p,wsl_e(5,33000),EN,wsl_lease(5,33000),KEY)
    e=wsl_e(6,34000);s,ok=o.final_preflight(s,r,e,EN,wsl_lease(6,34000),KEY)
    assert ok
    s=o.finish(s,r,e,"simulated_uncertain")
    for seq,t in ((7,64000),(8,94000),(9,124000)):
        e=wsl_e(seq,t,wsl_listed=fact("stopped",t),core=fact("unknown",t),wsl=wsl(t,running_count=0,unknown_clients=2))
        s,p=o.step(s,e,EN);assert not p
    assert s["reason"]=="reconciliation_required" and s["incident"]["attempts"]==["terminate_exact_wsl"]


def test_prelogin_boot_retry_exact_existing_owner_no_duplicate():
    s=o.initial()
    for seq,t in ((1,1000),(2,16000),(3,31000)):
        e=wsl_e(seq,t,wsl_shell=fact("responsive",t),guest=fact("fresh",t),core=fact("absent",t),api=fact("unreachable",t),
                observer=fact("missing",t),observer_task=fact("ready",t))
        s,p=o.step(s,e,EN);assert p is None
    assert s["reason"]=="existing_boot_retry"
    q=o.status(s,e)
    assert q["layers"]["boot_retry_policy"]=="bounded_3x1m"
    assert q["layers"]["observer_task"]=="ready" and q["layers"]["observer"]=="missing"


def test_stale_guest_masks_owned_positives_not_native_timeout():
    e=wsl_e(1,60000,guest=fact("fresh",1000),core=fact("owned",60000),api=fact("timeout",60000),
            roles=roles(60000,present=True,bound=True),wsl_shell=fact("unknown",60000))
    s,_=o.step(o.initial(),e)
    q=o.status(s,e)
    assert q["layers"]["guest"]=="stale" and q["layers"]["core"]=="unknown"
    assert q["layers"]["api"]=="timeout" and all(x=="unknown" for x in q["layers"]["guest_roles"].values())
    assert q["failure_class"]=="guest_stale"


def test_healthy_active_visit_operational_but_protected_and_maintenance_distinct():
    def e(seq,t,maint=False):
        return ev(seq,t,roles=roles(t,present=True,bound=True),branch=branch(t,returned=True),wsl_shell=fact("responsive",t),
            guest=fact("fresh",t),core=fact("owned",t),api=fact("ready",t),observer=fact("fresh",t),
            visit=fact("active",t),remote_maintenance=maint)
    s=o.initial()
    for i,t in ((1,1000),(2,31000)):s,p=o.step(s,e(i,t));assert not p
    q=o.status(s,e(2,31000))
    assert q["phase"]=="healthy" and q["layers"]["visit"]=="active"
    x=e(3,61000,True);s,p=o.step(s,x);assert not p
    q=o.status(s,x)
    assert q["remote_maintenance"] is True and q["phase"]=="blocked"


def test_synthetic_native_reenumeration_is_not_lease_or_shell_evidence():
    s=o.initial()
    for seq,t in ((1,1000),(2,16000),(3,31000)):
        e=ev(seq,t,branch=branch(t),fence=None,wsl_shell=fact("unknown",t),power=fact("unknown",t),
            guest=fact("missing",t))
        s,p=o.step(s,e);assert not p
    assert s["fault"]=="all_roles_lost_code43"
    e=ev(4,61000,roles=roles(61000,present=True),branch=branch(61000,returned=True),fence=None,
         wsl_shell=fact("unknown",61000),guest=fact("missing",61000),core=fact("unknown",61000),api=fact("timeout",61000))
    s,p=o.step(s,e);assert not p and o.classify(e)!="wsl_unresponsive"
    assert o.status(s,e)["verification"]["native_enumeration"]=="unverified"


def test_real_local_wal_preflight_and_simulator_never_real(tmp_path,monkeypatch):
    tmp_path.chmod(0o700)
    original=run.SimulatedExecutor.execute
    def verify_disk(self,r):
        data=store.read_json(tmp_path/run.JOURNAL)["state"]
        assert data["incident"]["pending"]==r and data["incident"]["final_authorized_seq"]==6
        return original(self,r)
    monkeypatch.setattr(run.SimulatedExecutor,"execute",verify_disk)
    with run.Journal(tmp_path,"simulate") as journal:
        j=run.Runner(journal,EN,KEY)
        for i,t in ((1,1000),(2,16000),(3,31000)):j.observe(ev(i,t))
        p=j.observe(ev(4,32000),witness(4,32000))
        exe=run.SimulatedExecutor(["simulated_native_ok"])
        result=j.attempt(p,ev(5,33000),witness(5,33000),ev(6,34000),witness(6,34000),exe)
        assert result=="simulated_native_ok" and exe.actions==["native_upstream_reenumerate"]
        assert store.read_json(tmp_path/run.STATUS)["mode"]=="simulate"
    with run.Journal(tmp_path,"simulate") as journal:
        same=run.Runner(journal,EN,KEY)
        assert same.state["incident"]["attempts"]==["native_upstream_reenumerate"]
    with run.Journal(tmp_path,"observe") as journal:
        with pytest.raises(ValueError):run.Runner(journal)


def test_real_local_simulation_denied_third_urgent_no_executor(tmp_path):
    tmp_path.chmod(0o700)
    with run.Journal(tmp_path,"simulate") as journal:
        j=run.Runner(journal,EN,KEY)
        for i,t in ((1,1000),(2,16000),(3,31000)):j.observe(ev(i,t))
        p=j.observe(ev(4,32000),witness(4,32000));exe=run.SimulatedExecutor(["simulated_native_ok"])
        outcome=j.attempt(p,ev(5,33000),witness(5,33000),ev(6,34000,visit=fact("urgent",34000)),witness(6,34000),exe)
        assert outcome=="blocked_after_reservation" and exe.actions==[]
        assert j.state["incident"]["attempts"]==["native_upstream_reenumerate"] and j.state["incident"]["reconcile"]
        assert j.state["protected_seq"]==6


def test_random_24h_observe_no_authority_no_action_and_bounded_state():
    rng=random.Random(44);s=o.initial()
    for n in range(1,2881):
        t=n*30000;v=rng.choice(("unknown","active","urgent","clear"))
        e=ev(n,t,visit=fact(v,t),fence=None)
        s,p=o.step(s,e)
        assert not p and o.valid_state(s) and len(s["recent"])<=o.MAX_RECENT
        assert s["incident"]["attempts"]==[]


def test_exact_same_stamp_changed_evidence_cannot_fake_success_or_safe_projection():
    s,r=reserved();e=ev(6,34000)
    s,ok=o.final_preflight(s,r,e,EN,witness(6,34000),KEY)
    assert ok
    changed=replace(e,visit=fact("urgent",34000))
    assert o.finish(s,r,changed,"simulated_native_ok")==s
    with pytest.raises(ValueError):o.status(s,changed)
    assert o.finish(s,r,e,"simulated_native_ok")["incident"]["native_enumeration"]=="pending"
