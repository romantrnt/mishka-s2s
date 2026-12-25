"""Exact enrolled role recovery planning. No real device or Windows process."""
from dataclasses import asdict, replace
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import pytest

from app.foundation import runtime_env
from app.foundation.usb_host_recovery import HostAttachRecovery
from app.foundation.usb_healer import (
    ACTION, COMMAND, Enrollment, HostObservation, RecoveryLease, RebindReceipt,
    RoleHealer, SyntheticWindowsExecutor, PnPCommandAdapter, MAX_ATTEMPTS,
)
NOW=100_000

def data(role="audio", now=NOW, seq=20, nonce="lease-1"):
    ids={"audio":"f0f0:0101","hid":"f0f0:0102","lighting":"f0f0:0103","rfid":"f0f0:0104"}
    ports={"audio":"7","hid":"8","lighting":"9","rfid":"6"}
    v,p=ids[role].upper().split(":"); port=ports[role]
    enrolled=Enrollment(role,ids[role],fr"USB\VID_{v}&PID_{p}\SYNTHETIC&{port}",
         fr"PCIROOT(2)#PCI(7B00)#USBROOT(2)#USB(8)#USB({port})",f"12-{port}",
         "enrolled-1","clinical-owner",True,True,True,True,"f"*64)
    lease=RecoveryLease(ACTION,role,enrolled.fingerprint(),enrolled.owner_key,4,
         f"incident-{role}",nonce,now-90,now+1000,"boot-1","claim-4","guest-4",
         True,True,now-20,False,False,True,True)
    observation=HostObservation(role,enrolled.instance_id,enrolled.location_path,
         enrolled.bus_id,enrolled.vid_pid,lease.host_epoch,lease.claim_generation,"pnp-4",
         enrolled.owner_key,now-15,seq,3,"attached_guest_missing",1,True,False,True,True,False,True,True,
         "usbipd_stub",fr"USB\VID_80EE&PID_CAFE\SYNTHETIC-STUB&{port}",True,False,
         enrolled.location_path,enrolled.parent_fingerprint,True,1)
    recheck=replace(observation,observed_mono_ms=now-5,sequence=seq+1)
    rebind=RebindReceipt(role,lease.incident_id,lease.owner_key,lease.host_epoch,
         enrolled.fingerprint(),"pnp-5","guest-5",5,now+280,now+295,
         True,True,True,True,False,False,True,True,True)
    return enrolled,lease,observation,recheck,rebind

def test_exact_pnp_command_has_only_pinned_instance_and_never_grants_ready():
    en,lease,obs,again,done=data()
    h=RoleHealer(); fake=SyntheticWindowsExecutor()
    p=h.plan(en,lease,obs,NOW)
    assert p.phase=="eligible_dry_run"
    assert p.argv==(COMMAND,"/restart-device",obs.target_instance_id)
    assert PnPCommandAdapter.restart_argv(en,obs)==p.argv
    assert en.instance_id not in p.argv and "80ee:cafe" not in p.argv
    assert en.instance_id not in json.dumps(p.receipt())
    assert fake.calls==[] and p.receipt()["ready"] is False
    result=h.dispatch_simulated(en,lease,obs,again,NOW,fake)
    assert result.phase=="waiting_reenumeration"
    assert fake.calls==[p.argv] and result.receipt()["ready"] is False
    assert h.status(en.role,NOW)["attempts"]==1
    assert not h.plan(en,lease,obs,NOW).argv
    end=h.complete_rebind(done,NOW+300)
    assert end.reason=="handoff_to_clinical_admission_only" and end.receipt()["ready"] is False
    assert h.status(en.role,NOW+300)["phase"]=="handoff"
    assert h.plan(en,lease,obs,NOW).reason=="retired_incident"

@pytest.mark.parametrize("change",[
    {"instance_id":r"USB\VID_F0F0&PID_0101\*"},
    {"instance_id":r"USB\VID_0000&PID_0002\UNKNOWN"},
    {"instance_id":r"USB\VID_F0F0&PID_0101&MI_00\CHILD"},
    {"instance_id":'USB\\VID_F0F0&PID_0101\\X /reboot'},
    {"vid_pid":"dead:beef"},{"location_path":"USBROOT(2)#USB(8)"},
    {"bus_id":"12-7 /force"},{"dedicated_port":False},{"exclusive_wsl":False},
    {"dedicated_port":1},{"owner_key":""},{"role":"other"},
    {"single_role_device":False},{"parent_hub_attested":False},
    {"parent_fingerprint":""},
])
def test_bad_enrollment_never_plans_command(change):
    en,l,o,again,_=data(); h=RoleHealer(); fake=SyntheticWindowsExecutor()
    result=h.dispatch_simulated(replace(en,**change),l,o,again,NOW,fake)
    assert result.phase=="blocked" and not fake.calls

@pytest.mark.parametrize("change",[
    {"exact_match_count":0},{"exact_match_count":2},{"local_attested":False},
    {"foreign_owner":True},{"guest_absent":False},{"old_owner_released":False},
    {"unknown_descriptor":True},{"consecutive":2},{"observed_mono_ms":NOW-3001},
    {"observed_mono_ms":NOW+1},{"state":"detached"},{"state":"interface_missing"},
    {"location_path":"PCIROOT(2)#PCI(7B00)#USBROOT(2)#USB(8)#USB(9)"},
    {"instance_id":r"USB\VID_F0F0&PID_0101\SYNTHETIC&OTHER"},
    {"bus_id":"12-8"},{"host_epoch":"other-boot"},{"claim_generation":"other-claim"},
    {"owner_key":"foreign-owner"},{"role":"hid"},
    {"single_role_scope":False},{"parent_location_attested":False},
    {"target_kind":"original"},{"target_pnp_present":False},{"original_pnp_present":True},
    {"target_instance_id":"80ee:cafe"},{"target_instance_id":r"USB\VID_80EE&PID_CAFE\*"},
    {"target_instance_id":r"USB\VID_F0F0&PID_0101\SYNTHETIC&7"},
    {"target_claim_matches":False},{"target_match_count":2},
    {"target_parent_fingerprint":"e"*64},{"target_location_path":"PCIROOT(2)#PCI(7B00)#USBROOT(2)#USB(8)#USB(9)"},
])
def test_bad_host_observation_blocks(change):
    en,l,o,again,_=data(); fake=SyntheticWindowsExecutor(); h=RoleHealer()
    res=h.dispatch_simulated(en,l,replace(o,**change),again,NOW,fake)
    assert res.phase=="blocked" and not fake.calls

@pytest.mark.parametrize("change",[
    {"active_visit":True},{"urgent":True},{"fault_revoked":False},
    {"verified_onhook":False},{"onhook_mono_ms":NOW-2001},{"cleanup_complete":False},
    {"maintenance_held":False},{"issued_mono_ms":NOW-8001},{"expires_mono_ms":NOW-1},
    {"expires_mono_ms":NOW+9000},{"issued_mono_ms":NOW+1},{"generation":0},
    {"target_fingerprint":"wrong"},{"host_epoch":"old"},{"claim_generation":"old"},
    {"owner_key":"other"},{"role":"lighting"},{"nonce":""},{"action":"restart_all"},
    {"active_visit":0},{"verified_onhook":"yes"},
])
def test_bad_lease_blocks(change):
    en,l,o,again,_=data(); h=RoleHealer(); fake=SyntheticWindowsExecutor()
    assert h.dispatch_simulated(en,replace(l,**change),o,again,NOW,fake).phase=="blocked"
    assert not fake.calls

@pytest.mark.parametrize("change",[
    {"sequence":20},{"pnp_generation":"pnp-5"},{"foreign_owner":True},
    {"observed_mono_ms":NOW-16},{"guest_absent":False},{"unknown_descriptor":True},
    {"target_instance_id":r"USB\VID_80EE&PID_CAFE\SYNTHETIC-STUB&OTHER"},
])
def test_second_immediate_receipt_rejects_replaced_target(change):
    en,l,o,again,_=data(); fake=SyntheticWindowsExecutor(); h=RoleHealer()
    assert h.dispatch_simulated(en,l,o,replace(again,**change),NOW,fake).phase=="blocked"
    assert not fake.calls

def test_untrusted_executor_is_not_invoked():
    en,l,o,again,_=data()
    class NotReal:
        def restart(self,*args,**kwargs): pytest.fail("untrusted executor called")
    assert RoleHealer().dispatch_simulated(en,l,o,again,NOW,NotReal()).reason=="real_execution_disabled"

def test_attempt_budget_cooldown_replay_and_unknown_outcome():
    en,l,o,again,_=data()
    h=RoleHealer();fake=SyntheticWindowsExecutor("definite_failure")
    assert h.dispatch_simulated(en,l,o,again,NOW,fake).phase=="cooldown"
    en,l2,o2,r2,_=data(now=NOW+29_999,seq=22,nonce="lease-2")
    assert h.plan(en,l2,o2,NOW+29_999).phase=="cooldown"
    en,l2,o2,r2,_=data(now=NOW+30_000,seq=22,nonce="lease-1")
    assert h.plan(en,l2,o2,NOW+30_000).reason=="replayed_lease_or_observation"
    l2=replace(l2,nonce="lease-2")
    assert h.dispatch_simulated(en,l2,o2,r2,NOW+30_000,fake).phase=="cooldown"
    assert h.status(en.role,NOW+30_000)["attempts"]==MAX_ATTEMPTS==2
    en,l3,o3,r3,_=data(now=NOW+90_000,seq=24,nonce="lease-3")
    assert h.plan(en,l3,o3,NOW+90_000).reason=="budget_exhausted"
    assert len(fake.calls)==2
    h=RoleHealer();fake=SyntheticWindowsExecutor("unknown")
    en,l,o,again,_=data()
    assert h.dispatch_simulated(en,l,o,again,NOW,fake).phase=="quarantine"
    assert h.plan(en,l,o,NOW).reason=="pending_result_unproven"
    assert len(fake.calls)==1

def test_unresolved_role_and_changed_incident_cannot_open_another_owner_or_reset_budget():
    h=RoleHealer();en,l,o,again,_=data(); fake=SyntheticWindowsExecutor("definite_failure")
    h.dispatch_simulated(en,l,o,again,NOW,fake)
    en2,l2,o2,r2,_=data("hid")
    assert h.plan(en2,l2,o2,NOW).reason=="dispatcher_busy"
    en,l,o,again,_=data(now=NOW+30_000,seq=22,nonce="second")
    assert h.plan(en,replace(l,incident_id="new"),o,NOW+30_000).reason=="unresolved_incident_changed"
    en,l,o,again,_=data("rfid")
    assert RoleHealer().plan(en,l,o,NOW).reason=="optional_reader_engineering_only"

@pytest.mark.parametrize("change",[
    {"incident_id":"different"},{"owner_key":"different"},{"host_epoch":"different"},
    {"target_fingerprint":"different"},{"host_pnp_generation":"pnp-4"},
    {"new_guest_generation":"guest-4"},{"new_owner_generation":4},
    {"observed_mono_ms":NOW-3000},{"onhook_mono_ms":NOW-2000},
    {"exact_host_identity":False},{"verified_guest_endpoint":False},
    {"all_required_ready":False},{"verified_onhook":False},{"active_visit":True},
    {"urgent":True},{"old_owner_released":False},{"fresh_dark_host_write":False},
    {"dark_writer_verified_current":False},
])
def test_rebind_requires_all_new_owned_guest_dark_and_onhook_evidence(change):
    en,l,o,again,done=data(); h=RoleHealer()
    h.dispatch_simulated(en,l,o,again,NOW,SyntheticWindowsExecutor())
    assert h.complete_rebind(replace(done,**change),NOW+300).phase=="blocked"
    assert h.status(en.role,NOW+300)["phase"]=="waiting_reenumeration"

def test_reenumeration_timeout_quarantines_never_restarts_but_actual_rebind_can_handoff():
    en,l,o,again,done=data(); h=RoleHealer(); fake=SyntheticWindowsExecutor()
    h.dispatch_simulated(en,l,o,again,NOW,fake)
    assert h.check_wait(en.role,NOW+30_000)["phase"]=="quarantine"
    done=replace(done,observed_mono_ms=NOW+31_000,onhook_mono_ms=NOW+31_000)
    assert h.complete_rebind(done,NOW+31_000).reason=="handoff_to_clinical_admission_only"
    assert len(fake.calls)==1 and h.status(en.role,NOW+31_000)["ready"] is False

@pytest.mark.asyncio
async def test_existing_dispatcher_attention_gates_plan_and_preserves_no_actions(monkeypatch):
    now=[0.0]
    hw=HostAttachRecovery(lambda:now[0])
    en,_,_,_,_=data()
    usb=SimpleNamespace(roles={"audio":en.vid_pid},approved={en.vid_pid},
                        status={"audio":"missing_or_unapproved"})
    calls=[]
    def host_query(**kw):
        calls.append(kw); return {"already_attached":[en.vid_pid]}
    monkeypatch.setenv("WSL_DISTRO_NAME","test")
    monkeypatch.setattr(runtime_env,"attach_wsl_usb",host_query)
    for n,t in enumerate((0,5,15),1):
        now[0]=t; hw.observe(usb,["audio"]); await hw.task
        en,l,o,r,_=data(now=int(t*1000)+100)
        now[0]=(int(t*1000)+100)/1000
        if n<3:
            assert "attention" not in hw.snapshot()
            assert hw.plan_role_recovery(hw._epoch,en,l,o).reason=="dispatcher_scope_unproven"
        else:
            assert hw.snapshot()["attention"]["audio"]=={
                "reason":"host_attached_guest_missing","required":True,"consecutive":3,"age_s":15}
            assert hw.plan_role_recovery(hw._epoch+1,en,l,o).reason=="dispatcher_scope_unproven"
            assert hw.plan_role_recovery(hw._epoch,en,l,o).phase=="eligible_dry_run"
            fake=SyntheticWindowsExecutor()
            assert hw.simulate_role_recovery(hw._epoch,en,l,o,r,fake).phase=="waiting_reenumeration"
            assert len(fake.calls)==1
    assert len(calls)==3
    epoch=hw._epoch; usb.status["audio"]="present"; hw.observe(usb,[])
    assert hw.snapshot()=={"state":"idle","roles":{},"attempt":0,"retry_in_s":0}
    assert hw.plan_role_recovery(epoch,en,l,o).reason=="dispatcher_scope_unproven"

@pytest.mark.asyncio
async def test_attention_does_not_accumulate_different_outcomes_or_leak_host_string(monkeypatch):
    now=[0.0]; hw=HostAttachRecovery(lambda:now[0]); en,_,_,_,_=data()
    usb=SimpleNamespace(roles={"audio":en.vid_pid},approved={en.vid_pid},
                        status={"audio":"missing_or_unapproved"})
    outcome=iter(["already_attached","missing","already_attached","already_attached","host_unknown","host_unknown","host_unknown"])
    monkeypatch.setenv("WSL_DISTRO_NAME","test")
    def host_query(**kw):
        return {next(outcome):[en.vid_pid],"error":"PRIVATE-STRING"}
    monkeypatch.setattr(runtime_env,"attach_wsl_usb",host_query)
    for t in (0,5,15,35,65,95,125):
        now[0]=t; hw.observe(usb,["audio"]); await hw.task
        assert "PRIVATE-STRING" not in json.dumps(hw.snapshot())
        if t<125: assert "attention" not in hw.snapshot()
    assert hw.snapshot()["attention"]["audio"]=={
        "reason":"host_status_unavailable","required":True,"consecutive":3,"age_s":60}

def test_cli_default_and_fixture_are_safe_and_output_no_raw_ids(tmp_path):
    entry=Path(__file__).resolve().parents[1]/"deploy/clinical/usb_healer.py"
    args=[sys.executable,"-B",str(entry)]
    default=json.loads(subprocess.check_output(args))
    assert default["reason"]=="enrollment_unavailable" and not default["live_execution"]
    en,l,o,r,done=data()
    obj={"synthetic":True,"enrollment":asdict(en),"lease":asdict(l),"observed":asdict(o),
         "rechecked":asdict(r),"rebind":asdict(done),"now_mono_ms":NOW,
         "rebind_now_mono_ms":NOW+300}
    p=tmp_path/"fixture.json"; p.write_text(json.dumps(obj))
    dry=subprocess.check_output(args+["--fixture",str(p)],text=True)
    assert json.loads(dry)["commands_executed"]==0 and en.instance_id not in dry
    sim=subprocess.check_output(args+["--fixture",str(p),"--simulate"],text=True)
    obj2=json.loads(sim)
    assert obj2["commands_executed"]==1 and not obj2["synthetic_result"]["live_execution"]
    assert obj2["synthetic_rebind"]["reason"]=="handoff_to_clinical_admission_only"
    assert en.instance_id not in sim and o.target_instance_id not in sim and lease_private_not_in(sim,l)
    obj["synthetic"]=False;p.write_text(json.dumps(obj))
    denied=subprocess.run(args+["--fixture",str(p),"--simulate"],capture_output=True,text=True)
    assert denied.returncode==2 and json.loads(denied.stdout)["error"]=="simulation_requires_synthetic_fixture"

def lease_private_not_in(output,l):
    return not any(x in output for x in (l.owner_key,l.nonce,l.target_fingerprint,l.claim_generation))
