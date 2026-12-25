"""Pure and real-file tests of the independent Clinical outer observer.

No live stand, task installation, USB action or clinic data. The optional
loopback HTTP proof runs only in an explicitly isolated network namespace.
"""
from dataclasses import replace
from pathlib import Path
import copy
import hashlib
import io
import json
import os
import random
import sys
import time
from types import SimpleNamespace
import pytest

from deploy.clinical import healer_policy as p, healer_probe as probe, healer_supervisor as sup

EPOCH="1"*32; GUEST="2"*32; KEY=b"s"*32
OWNER="a"*64; TARGET="b"*64; BOOT="c"*64; WALL=1_800_000_000_000
READY={k:"ready" for k in p.DETAIL_ROLES}; READY["rfid"]="not_required"
FAILED={**READY,"lighting":"failed"}


def ev(seq,ms,**kw):
    d=dict(host_epoch=EPOCH,sample_seq=seq,monotonic_ms=ms,wall_ms=WALL+ms,task="running",
           wsl="running",process="owned",api="degraded",roles=FAILED.copy(),sampled_age_ms=0,
           guest_epoch=GUEST,guest_seq=seq,owner_key=OWNER,generation=7,
           role_targets={"lighting":TARGET},boot_target_fingerprint=BOOT,
           dispatcher_idle=True,dispatcher_exhausted=("lighting",),active_visit=False,urgent=False)
    return p.Evidence(**{**d,**kw})


def base():
    s=p.initial()
    for i,ms in enumerate((1000,16000,31000),1):
        s,plan=p.step(s,ev(i,ms))
        assert plan is None
    assert (s["phase"],s["reason"])==("blocked","lease_missing")
    return s


def lease(**kw):
    d=dict(action="pnp_restart_exact_role",role="lighting",target_fingerprint=TARGET,
           owner_key=OWNER,generation=7,incident_id=1,nonce="3"*32,issued_mono_ms=31000,
           expires_mono_ms=36000,host_epoch=EPOCH,maintenance_held=True,verified_onhook=True,
           onhook_mono_ms=31000,active_visit=False,urgent=False,cleanup_complete=True,fault_revoked=True)
    return p.RecoveryLease(**{**d,**kw})


def planned():
    s=base(); l=lease(); s,plan=p.step(s,ev(4,32000,lease=l))
    assert plan and s["incident"]["attempts"]==0 and s["phase"]=="planned"
    return s,plan,l


def reserve():
    s,plan,l=planned(); e=ev(5,33000,lease=l)
    s,r=p.reserve(s,plan,e)
    assert r and s["phase"]=="verifying" and s["incident"]["attempts"]==1
    assert p.validate_journal(s)
    return s,r,e


def test_recovery_requires_two_new_actual_health_observations():
    s,r,e=reserve()
    wrong=p.finish(s,e,{**r,"nonce":"f"*32},"simulated_ok")
    assert wrong==s
    s=p.finish(s,e,r,"simulated_ok")
    assert s["phase"]=="verifying"
    assert p.finish(s,e,r,"simulated_ok")==s
    s,plan=p.step(s,ev(6,63000,api="ready",roles=READY))
    assert plan is None and s["phase"]=="verifying"
    s,plan=p.step(s,ev(7,93000,api="ready",roles=READY))
    assert plan is None and s["phase"]=="healthy" and s["incident"] is None
    assert s["recent"][-1]["outcome"]=="recovered" and len(s["attempt_history"])==1
    assert p.validate_journal(s)


@pytest.mark.parametrize("changes",[
 {"maintenance_held":False},{"verified_onhook":False},{"onhook_mono_ms":1},
 {"active_visit":True},{"urgent":True},{"cleanup_complete":False},{"fault_revoked":False},
 {"target_fingerprint":"e"*64},{"owner_key":"e"*64},{"generation":8},
 {"generation":True},{"incident_id":2},{"incident_id":True},{"host_epoch":"e"*32},
 {"nonce":"not-a-nonce"},{"issued_mono_ms":33000},{"expires_mono_ms":32000},
 {"expires_mono_ms":40000},{"action":"start_existing_boot"},{"role":"audio"},
])
def test_bad_lease_never_plans(changes):
    s,plan=p.step(base(),ev(4,32000,lease=lease(**changes)))
    assert plan is None and s["incident"]["attempts"]==0


@pytest.mark.parametrize("changes",[
 {"active_visit":True},{"urgent":True},{"active_visit":None},{"urgent":None},
 {"remote_maintenance":True},{"dispatcher_idle":False},{"dispatcher_exhausted":()},
 {"role_targets":{}},{"owner_key":"c"*64},{"generation":8},{"generation":None},
 {"sampled_age_ms":5001},{"sampled_age_ms":None},{"guest_epoch":None,"guest_seq":None},
 {"wsl":"stopped"},{"task":"mismatch"},{"task":"ready"},{"process":"foreign_or_unproven"},
 {"api":"unreachable"},{"api":"auth_failed"},{"guest_seq":3},
])
def test_bad_current_evidence_never_plans(changes):
    s,plan=p.step(base(),ev(4,32000,lease=lease(),**changes))
    assert plan is None and s["incident"]["attempts"]==0


@pytest.mark.parametrize("changes",[
 {"active_visit":True},{"urgent":True},{"remote_maintenance":True},{"owner_key":"e"*64},
 {"generation":8},{"role_targets":{"lighting":"d"*64}},{"guest_seq":4},
 {"sampled_age_ms":6000},{"dispatcher_idle":False},{"api":"unreachable"},
 {"task":"mismatch"},{"wsl":"stopped"},{"lease":None},
])
def test_second_observation_is_real_new_and_same_scope(changes):
    s,plan,l=planned()
    e=replace(ev(5,33000,lease=l),**changes)
    after,r=p.reserve(s,plan,e)
    assert r is None and after["incident"]["attempts"]==0


def test_hung_and_absent_need_actual_interlock_even_after_many_retries():
    for process,api,task in (("owned","unreachable","running"),("absent","unknown","ready")):
        s=p.initial()
        for i in range(1,101):
            e=ev(i,1000+i*30000,process=process,api=api,task=task,owner_key=None if process=="absent" else OWNER,
                 absence_attested=False,active_visit=None,urgent=None)
            s,plan=p.step(s,e)
            assert plan is None and s["incident"]["attempts"]==0
        assert s["phase"]=="escalated"


def test_clean_absent_boot_plan_only_with_explicit_independent_proof():
    s=p.initial()
    for i,ms in enumerate((1000,16000,31000),1):
        e=ev(i,ms,task="ready",process="absent",api="unknown",absence_attested=True)
        s,plan=p.step(s,e)
    assert plan is None
    l=lease(action="start_existing_boot",role=None,target_fingerprint=BOOT)
    e=ev(4,32000,task="ready",process="absent",api="unknown",absence_attested=True,lease=l)
    s,plan=p.step(s,e)
    assert plan["action"]=="start_existing_boot"
    s,r=p.reserve(s,plan,replace(e,sample_seq=5,guest_seq=5,monotonic_ms=33000,wall_ms=WALL+33000))
    assert r and r["role"] is None


def test_reboot_pending_never_reexecutes_and_can_be_reconciled():
    s,r,e=reserve()
    new=ev(1,1500,host_epoch="4"*32,guest_epoch="5"*32)
    s,plan=p.step(s,new)
    assert s["phase"]=="unknown" and s["reason"]=="clock_changed"
    assert s["incident"]["reconcile"] and s["incident"]["attempts"]==1
    s,plan=p.step(s,replace(new,sample_seq=2,guest_seq=2,monotonic_ms=31500,wall_ms=WALL+31500))
    assert not plan and s["reason"]=="reconciliation_required"
    for i,t in ((3,61500),(4,91500)):
        s,plan=p.step(s,replace(new,sample_seq=i,guest_seq=i,monotonic_ms=t,wall_ms=WALL+t,api="ready",roles=READY))
    assert s["phase"]=="healthy" and s["recent"][-1]["outcome"]=="reconciled"


def test_missing_duplicate_replayed_receipts_never_counts_health():
    s=p.initial()
    a=ev(1,1000,api="ready",roles=READY)
    s,_=p.step(s,a)
    assert s["phase"]=="suspect"
    assert p.step(s,a)==(s,None)
    b=replace(a,sample_seq=2,monotonic_ms=31000,wall_ms=WALL+31000)
    s,_=p.step(s,b)
    assert s["reason"]=="probe_stale" and s["healthy_count"]==0
    for i,t in ((3,61000),(4,91000)):
        s,plan=p.step(s,replace(b,sample_seq=i,monotonic_ms=t,wall_ms=WALL+t))
        assert not plan
    assert s["phase"]=="escalated"
    q=p.status(s,b)
    assert q["checks"]["api"]=="unknown" and all(x=="unknown" for x in q["checks"]["roles"].values())


def test_authentication_and_replay_nonce_and_owner_bound():
    s=base();l=lease();w=p.signed_lease(l,KEY)
    assert p.authenticated_lease(w,KEY)==l
    assert p.authenticated_lease(w,b"q"*32) is None
    altered=copy.deepcopy(w);altered["lease"]["urgent"]=True
    assert p.authenticated_lease(altered,KEY) is None
    assert p.dispatcher_plan(s,ev(4,32000),altered,KEY)[1] is None
    s,plan=p.dispatcher_plan(s,ev(4,32000),w,KEY)
    s,r=p.dispatcher_reserve(s,plan,ev(5,33000),w,KEY)
    assert r
    s=p.finish(s,ev(5,33000),r,"simulated_failed")
    for i,t in ((6,63000),(7,93000)):
        s,pl=p.step(s,ev(i,t,lease=l))
        assert pl is None


def test_backoff_budget_and_observed_time_not_civil_jump():
    s,r,e=reserve();s=p.finish(s,e,r,"simulated_failed")
    assert s["incident"]["due_mono_ms"]==63000
    s,plan=p.step(s,ev(6,43000))
    assert s["reason"]=="backoff" and not plan
    s,plan=p.step(s,ev(7,73000,wall_ms=WALL+86_400_000))
    assert s["reason"]=="clock_changed" and s["incident"]["due_mono_ms"]==673000 and not plan
    assert s["incident"]["attempts"]==1 and len(s["attempt_history"])==1


def test_all_attempts_are_bounded_through_flapping_and_day_window():
    # 6 separate healthy recoveries cannot replenish the global retry window.
    s=p.initial(); seq=0;ms=1000
    for ordinal in range(1,8):
        for t in (ms,ms+15000,ms+30000):
            seq+=1;s,plan=p.step(s,ev(seq,t));assert not plan
        ms+=31000;seq+=1
        l=lease(incident_id=ordinal,nonce=f"{ordinal+10:032x}",issued_mono_ms=ms,
                expires_mono_ms=ms+5000,onhook_mono_ms=ms)
        s,plan=p.step(s,ev(seq,ms,lease=l))
        if ordinal==7:
            assert not plan and s["reason"]=="attempt_budget"
            break
        assert plan
        seq+=1;ms+=1000;e=ev(seq,ms,lease=l);s,r=p.reserve(s,plan,e);assert r
        s=p.finish(s,e,r,"simulated_ok")
        for _ in range(2):
            ms+=30000;seq+=1;s,other=p.step(s,ev(seq,ms,api="ready",roles=READY));assert not other
        assert s["phase"]=="healthy"; ms+=30000
    assert len(s["attempt_history"])==p.MAX_WINDOW_ATTEMPTS


def test_privacy_and_bounded_ring():
    s=p.initial()
    for i in range(1,200):
        e=ev(i,1000+i*30000,remote_maintenance=bool(i%2))
        s,plan=p.step(s,e);assert not plan
    receipt=p.status(s,e)
    raw=json.dumps(receipt)
    assert OWNER not in raw and TARGET not in raw and "lease" not in receipt and "owner_key" not in raw
    assert len(receipt["recent"])==32 and p.validate_journal(s)
    assert all(a["sequence"]<b["sequence"] for a,b in zip(receipt["recent"],receipt["recent"][1:]))


def test_actual_journal_and_lock_before_synthetic_execute(tmp_path):
    tmp_path.chmod(0o700)
    with sup.Ledger(tmp_path) as ledger:
        s=sup.Supervisor(ledger,"simulate",issuer_key=KEY)
        for i,ms in enumerate((1000,16000,31000),1): s.observe(ev(i,ms))
        w=p.signed_lease(lease(),KEY);plan=s.observe(ev(4,32000),w)
        original=sup.SimulatedExecutor.execute
        try:
            def assert_disk(self,reservation):
                actual=sup.read_json(tmp_path/sup.JOURNAL)
                assert actual["state"]["incident"]["pending"]==reservation
                assert actual["state"]["incident"]["attempts"]==1
                return original(self,reservation)
            sup.SimulatedExecutor.execute=assert_disk
            executor=sup.SimulatedExecutor(["simulated_ok"])
            assert s.simulate(plan,ev(5,33000),w,executor)=="simulated_ok"
            assert executor.reservations==[("pnp_restart_exact_role","lighting")]
        finally: sup.SimulatedExecutor.execute=original
        with pytest.raises(OSError):
            with sup.Ledger(tmp_path): pass
    with sup.Ledger(tmp_path) as ledger:
        with pytest.raises(ValueError,match="ledger_mode_mismatch"): sup.Supervisor(ledger)
        s=sup.Supervisor(ledger,"simulate",issuer_key=KEY)
        assert s.state["incident"]["attempts"]==1


def test_observe_mode_cannot_act_even_with_injected_valid_witness(tmp_path):
    tmp_path.chmod(0o700)
    with sup.Ledger(tmp_path) as ledger:
        s=sup.Supervisor(ledger)
        for i,ms in enumerate((1000,16000,31000,32000),1):
            assert s.observe(ev(i,ms,lease=lease()),p.signed_lease(lease(),KEY)) is None
        with pytest.raises(ValueError,match="real_execution_unavailable"):
            s.simulate({},ev(5,33000),None,sup.SimulatedExecutor(["simulated_ok"]))
        assert s.state["incident"]["attempts"]==0
        assert sup.read_json(tmp_path/sup.STATUS)["mode"]=="observe"


def test_real_ledger_corruption_is_not_a_blank_attempt_budget(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path/sup.JOURNAL).write_text('{"v":1,"v":1}');(tmp_path/sup.JOURNAL).chmod(0o600)
    with sup.Ledger(tmp_path) as ledger:
        with pytest.raises(ValueError):sup.Supervisor(ledger)


def test_private_receipt_paths_reject_links_public_and_missing_journal(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path/"real").mkdir(mode=0o700);(tmp_path/"link").symlink_to(tmp_path/"real")
    with pytest.raises(ValueError):sup.private_dir(tmp_path/"link")
    (tmp_path/"public").mkdir(mode=0o755)
    (tmp_path/"public").chmod(0o755)  # Test the actual mode even under umask 077.
    with pytest.raises(ValueError):sup.private_dir(tmp_path/"public")
    sup.write_json(tmp_path,sup.STATUS,{"v":1})
    with sup.Ledger(tmp_path) as ledger:
        with pytest.raises(ValueError,match="ledger_missing"):sup.Supervisor(ledger)
    (tmp_path/sup.GUEST).symlink_to(tmp_path/sup.STATUS)
    with pytest.raises(ValueError):sup.read_json(tmp_path/sup.GUEST)


XML='''<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<Principals><Principal><UserId>synthetic-user</UserId><LogonType>S4U</LogonType></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy></Settings>
<Actions><Exec><Command>C:\\Windows\\System32\\wsl.exe</Command><Arguments>-d Ubuntu-24.04 -u server -- /home/server/mishka-clinical/.venv/bin/python -B /home/server/mishka-clinical/deploy/clinical/boot.py run</Arguments></Exec></Actions></Task>'''
CSV=b'"HostName","TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result"\n"synthetic","\\MISHKA-Clinical-Boot","N/A","Running","S4U","2026","0"\n'


def test_exact_native_task_and_wsl_commands_no_launch():
    raw=XML.encode("utf-16"); sha=hashlib.sha256(raw).hexdigest(); calls=[]
    def run(argv):
        calls.append(argv)
        if argv[-1]=="/xml":return raw
        if argv[-1]=="/v":return CSV
        assert argv[1:]==["--list","--running","--quiet"]
        return ("Ubuntu-24.04\r\n").encode("utf-16-le")
    host=probe.NativeWindows(sha,run=run,system32=Path("/synthetic/system32"))
    assert host.read()==dict(task="running",wsl="running",boot_target_fingerprint=sha)
    assert len(calls)==4 and all(x[1] in ("/query","--list") for x in calls)


@pytest.mark.parametrize("change",[("IgnoreNew","Parallel"),("S4U","InteractiveToken"),("server --","root --"),
 ("mishka-clinical/.venv","ag-mishka/.venv"),("boot.py run","boot.py verify"),
 ("</Actions>","<Exec><Command>other.exe</Command></Exec></Actions>")])
def test_native_task_wrong_scope_denied(change):
    assert probe.task_xml_identity(XML.replace(*change).encode()) is None


def test_task_digest_mismatch_and_changed_between_reads():
    raw=XML.encode();sha=hashlib.sha256(raw).hexdigest();calls=iter((raw,CSV,XML.replace("synthetic-user","other").encode(),b""))
    host=probe.NativeWindows(sha,run=lambda _:next(calls),system32=Path("/synthetic"))
    assert host.read()["task"]=="mismatch"
    assert probe.wsl_state(b"Ubuntu-24.04\n")=="running"
    assert probe.wsl_state(b"Ubuntu-22.04\n")=="stopped"
    assert probe.wsl_state(b"unrecognized diagnostic message")=="unknown"


def health(**kw):
    return {"venue_context":"clinical","hardware_mode":"physical","status":"ready",
            "software_runtime_usable":True,"physical_hardware_ready":True,
            "usb_roles":{"hid":"present","lighting":"present","audio":"present","rfid":"present"},
            "hid":{"status":"active","physical_ready":True,"semantic_input_accepted":True},
            "lighting":{"status":"available"},"audio_input_ready":True,"audio_output_ready":True,
            "identity":{"reader_ready":True},"session":{"active":False,"generation":7},"handset":"down",
            "canonical_state":"idle",**kw}


def test_health_projection_never_claims_idle_or_copies_private_payload():
    h=health(raw_transcript="SENSITIVE-SYNTHETIC-CANARY",private_name="SENSITIVE-SYNTHETIC-CANARY")
    got=probe.project_health(h)
    assert got["api"]=="ready" and all(x=="ready" for x in got["roles"].values())
    assert got["active_visit"] is None and "SENSITIVE" not in json.dumps(got)
    bad=probe.project_health(health(hid={"status":"reader_exception","physical_ready":False},lighting={"status":"unavailable"},
                                  handset="up",audio_input_ready=False))
    assert bad["roles"]["hid"]==bad["roles"]["capture"]==bad["roles"]["lighting"]=="failed"
    assert bad["active_visit"] is True
    assert probe.project_health(health(venue_context="expo")) is None


def test_guest_exact_owner_before_between_after_and_no_ready():
    owner=(123,456,(1,2),(0,3));calls=[]
    boot=SimpleNamespace(profile=lambda:{"STAND_ACCESS_TOKEN":"synthetic-only"},_story_owner_id=lambda:owner)
    def get(path,token):
        calls.append((path,token))
        return "ok",{"live":True} if path=="/live" else health()
    g=probe.guest_probe(boot_module=boot,get=get)
    assert g["process"]=="owned" and g["api"]=="ready"
    assert [x[0] for x in calls]==["/live","/stand/health"]
    assert "synthetic-only" not in json.dumps(g)
    identities=iter((owner,owner,(124,456,(1,2),(0,3))))
    boot._story_owner_id=lambda:next(identities)
    assert probe.guest_probe(boot_module=boot,get=get)["process"]=="foreign_or_unproven"


def test_guest_unreachable_and_auth_failure_are_not_restart_permission():
    boot=SimpleNamespace(profile=lambda:{"STAND_ACCESS_TOKEN":"synthetic"},_story_owner_id=lambda:(123,456,(1,2),(0,3)))
    for verdict in ("auth_failed","unreachable"):
        got=probe.guest_probe(boot_module=boot,get=lambda *_:(verdict,None))
        assert got["api"]==verdict and got["process"]=="owned"
        assert got["active_visit"] is None and all(x=="unknown" for x in got["roles"].values())


def test_guest_missing_current_pid_no_listener_only_diagnostic(tmp_path):
    fake=tmp_path/"proc";(fake/"self/net").mkdir(parents=True)
    for t in ("tcp","tcp6"): (fake/"self/net"/t).write_text("sl local_address rem_address\n")
    boot=SimpleNamespace(ROOT=tmp_path,exclusive=lambda:None)
    assert probe.process_absent(boot,fake)
    (fake/"self/net/tcp").write_text("sl local_address rem_address\n0: 00000000:4669 r 0A 0 0 0 0 0 1\n")
    assert not probe.process_absent(boot,fake)


def fixture_guest(seq=1,epoch=GUEST,wall=WALL):
    return probe.make_guest_receipt(dict(process="owned",api="ready",roles=READY,owner_key=OWNER,generation=7,active_visit=None),
                                   epoch,seq,wall,10)


def test_host_freshness_stops_unknown_and_removes_authority():
    h=dict(task="running",wsl="running",boot_target_fingerprint=BOOT)
    e=sup.host_evidence(h,fixture_guest(),EPOCH,1,wall_ms=WALL+500,monotonic_ms=1000)
    assert e.sampled_age_ms==500 and e.owner_key==OWNER and e.lease is None and not e.absence_attested
    e=sup.host_evidence(h,fixture_guest(),EPOCH,2,wall_ms=WALL+46000,monotonic_ms=2000)
    assert e.sampled_age_ms is None and e.owner_key is None and e.process=="unknown"


def test_actual_ingest_bounded_and_no_lease(tmp_path,monkeypatch):
    tmp_path.chmod(0o700);monkeypatch.setattr(probe,"clock_wall",lambda:WALL+1000)
    frames=[fixture_guest(1),fixture_guest(1),{**fixture_guest(2),"lease":"bad"},fixture_guest(3)]
    stream=io.BytesIO(b"".join((json.dumps(x)+"\n").encode() for x in frames))
    sup.ingest_guest(tmp_path,stream)
    assert sup.read_json(tmp_path/sup.GUEST)["sequence"]==3
    with pytest.raises(ValueError):sup.ingest_guest(tmp_path,io.BytesIO(b"x"*(sup.MAX_JSON+2)))


def test_24h_simulated_healthy_and_faulty_poll_invariants():
    rng=random.Random(53); s=p.initial()
    for i in range(1,2881):
        ms=i*30000
        fault=rng.choice(("good","bad","lost","maintenance","protected"))
        e=ev(i,ms,api="ready" if fault=="good" else "degraded",roles=READY if fault=="good" else FAILED,
             sampled_age_ms=None if fault=="lost" else 0,remote_maintenance=fault=="maintenance",active_visit=fault=="protected")
        s,plan=p.step(s,e)
        assert plan is None and p.validate_journal(s)
        assert len(s["recent"])<=p.RECENT_LIMIT
        assert s["incident"] is None or s["incident"]["attempts"]==0
        if fault in ("lost","maintenance","protected"):assert s["phase"]!="healthy"


def test_actual_host_once_uses_safe_result_and_no_real_subprocess(tmp_path,monkeypatch):
    state=tmp_path/"state"; guest=tmp_path/"guest";state.mkdir(mode=0o700);guest.mkdir(mode=0o700)
    monkeypatch.setattr(probe,"clock_wall",lambda:WALL+500)
    sup.write_json(guest,sup.GUEST,fixture_guest())
    native=SimpleNamespace(read=lambda:dict(task="running",wsl="running",boot_target_fingerprint=BOOT))
    sup.host_watch(state,guest,BOOT,once=True,host=native)
    status=sup.read_json(state/sup.STATUS)
    assert status["mode"]=="observe" and status["phase"]=="suspect"
    assert status["checks"]["api"]=="ready" and "owner_key" not in json.dumps(status)
