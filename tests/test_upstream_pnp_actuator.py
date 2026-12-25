"""Actual shared lease + exact actuator + durable journal, synthetic backend only."""
import copy
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import pytest
from deploy.clinical import upstream_pnp_actuator as a

# Actual independently maintained shared guardian source, not a local fake signer.
from deploy.clinical import host_orchestration as ho
KEY=b"k"*32;EPOCH="a"*32;OWNER="b"*64;FENCE="c"*64
RAW=r"USB\VID_0000&PID_0002\SYNTHETIC_1"
ROOT="PCIROOT(0)#PCI(1A00)#USBROOT(0)";HUB=ROOT+"#USB(9)"

@pytest.fixture
def e():
    roles=tuple(a.RoleSpec(role,vid,a.sha(("synthetic_"+role).encode()),HUB+f"#USB({i+2})")
        for i,(role,vid) in enumerate(zip(a.REQUIRED,("1a2b:0001","1a2b:0002","1a2b:0003"))))+(a.RoleSpec("rfid","1a2b:0004",None,None),)
    return a.Enrollment(a.sha(RAW.encode()),"1"*64,"2"*64,"3"*64,ROOT,HUB,
        "Port_#0009.Hub_#0004",9,roles,"4"*64,a.sha(KEY),True,True,"5"*64,"6"*64)

class Clock:
    def __init__(self):self.t=100000;self.w=1_900_000_000_000
    def mono(self):return self.t
    def wall(self):return self.w
    def step(self,ms):self.t+=ms;self.w+=ms
    def sleep(self,s):self.step(int(1000*s))

def pre(e):
    return {"count":1,"old_hub_present_count":0,"target_bus_count":1,"target_owned_or_shared_count":0,
        "roles":[{"role":r,"bus_count":0,"attached_count":0,"shared_count":0,"present_count":0} for r in a.ROLES],
        "target":{"id":RAW,"instance_hash":e.target_hash,"parent_hash":e.parent_hash,"container_hash":e.container_hash,
        "class":"USB","status":"Error","problem":43,"problem_status":0,"address":9,"port":e.location_info,
        "parent_count":1,"parent_problem":0,"parent_path_exact":True,"parent_children_known":True,
        "target_is_parent_child":True,"other_same_port_count":0,"present_child_count":0,"target_children_known":True}}

def restored(e):
    return {"count":0,"old_hub_present_count":1,"target_bus_count":0,"target_owned_or_shared_count":0,
        "old_hub_scope_ok":True,"old_hub_exact_present_children":True,
        "roles":[{"role":r,"bus_count":1,"attached_count":0,"present_count":3,"original_present_count":1,
        "original_hash_exact":True,"original_path_exact":True,"original_parent_exact":True,"original_problem_ok":True,
        "exact_direct_child":True} for r in a.REQUIRED]+[{"role":"rfid","bus_count":0,"attached_count":0,"shared_count":0,"present_count":0}]}

def lease(e,c,**changes):
    base=dict(action=a.ACTION,target_fingerprint=e.fingerprint(),host_epoch=EPOCH,incident_id=1,generation=1,owner_key=OWNER,
      nonce="a"*32,issued_mono_ms=c.mono(),expires_mono_ms=c.mono()+5000,observed_seq=1,fence_fingerprint=FENCE,
      maintenance_held=True,durable_ack=True,attach_closed=True,admission_closed=True,egress_closed=True,old_outputs_revoked=True,
      cleanup_complete=False,inflight_drained=True,no_foreign_consumer=True,active_visit=None,urgent=None,
      verified_onhook=False,verified_dark=False,onhook_mono_ms=None,dark_mono_ms=None,physical_isolation_attested=True,
      attach_dispatch_exclusive=True,fence_readback=True,output_behavior_qualified=True,guest_cleanup_known=False,
      prior_active_urgent_clear=True,resolved_protected_epoch=None,resolved_protected_seq=0)
    base.update(changes)
    return ho.HostRecoveryLease(**base)

class Mock:
    def __init__(self,e,c,j):self.e=e;self.c=c;self.j=j;self.calls=0;self.obs=0;self.case=None;self.change=None;self.last=None
    def observe(self,e):
        self.obs+=1
        if self.case=="duplicate" and self.last is not None and not self.calls:return self.last
        start=self.c.mono();self.c.step(20)
        f=restored(e) if self.calls and self.case not in ("no_restore","timeout") else pre(e)
        if self.change:self.change(f,self.obs)
        self.last=a.Observation(start,self.c.mono(),f)
        return self.last
    def restart(self,e,o,permit):
        assert self.j.assert_dispatching(permit.lease), "durable claim must precede command"
        assert permit.consume(self,e,self.c.mono())
        assert not permit.consume(self,e,self.c.mono())
        self.calls+=1
        if self.case=="crash":raise RuntimeError("synthetic crash")
        if self.case=="timeout":return a.CommandResult(True,None)
        return a.CommandResult(True,7 if self.case=="nonzero_but_enum" else 0)

def setup(tmp,e):
    c=Clock();j=a.Journal(tmp,e,lambda p,d:True);j.provision_new(EPOCH);b=Mock(e,c,j)
    act=a.Actuator(e,j,b,KEY,ho.verify_host_lease,mono=c.mono,wall=c.wall,sleep=c.sleep)
    return c,j,b,act

def attempt(e,c,act,initial=None,refresh=None):
    l=initial or lease(e,c)
    env=ho.sign_host_lease(l,KEY)
    def renew():
        v=replace(l,issued_mono_ms=c.mono(),expires_mono_ms=c.mono()+5000,observed_seq=l.observed_seq+1)
        if refresh:v=refresh(v)
        return ho.sign_host_lease(v,KEY)
    return act.attempt_once(env,renew)

def ledger(j):
    db=sqlite3.connect(j.path);q=db.execute("SELECT highwater,pending FROM meta").fetchone()
    rows=db.execute("SELECT incident,disposition,exit_code FROM attempts ORDER BY incident").fetchall();db.close()
    return q,rows

def test_actual_shared_guardian_unknown_only_quarantine_positive(e,tmp_path):
    c,j,b,act=setup(tmp_path,e);out=attempt(e,c,act)
    assert e.valid() and out["native_enumeration_restored"] and out["attempted"]
    assert out["ready"] is False and out["guest_attested"] is False and out["automatic_attach"] is False
    assert b.calls==1 and ledger(j)==((1,None),[(1,"enumerated",0)])
    assert RAW not in json.dumps(out) and e.target_hash not in json.dumps(out)

def test_actual_clean_known_qualified_guard_positive(e,tmp_path):
    c,j,b,act=setup(tmp_path,e);l=lease(e,c,active_visit=False,urgent=False,guest_cleanup_known=True,cleanup_complete=True,
        verified_onhook=True,verified_dark=True,onhook_mono_ms=c.mono(),dark_mono_ms=c.mono())
    assert attempt(e,c,act,l)["native_enumeration_restored"]

@pytest.mark.parametrize("change",[
 {"active_visit":True},{"urgent":True},{"maintenance_held":False},{"durable_ack":False},
 {"attach_closed":False},{"admission_closed":False},{"egress_closed":False},{"old_outputs_revoked":False},
 {"inflight_drained":False},{"no_foreign_consumer":False},{"physical_isolation_attested":False},
 {"attach_dispatch_exclusive":False},{"fence_readback":False},{"output_behavior_qualified":False},
 {"prior_active_urgent_clear":False},{"guest_cleanup_known":True,"cleanup_complete":False}])
def test_guardian_negatives_no_native_read_or_action(e,tmp_path,change):
    c,j,b,act=setup(tmp_path,e);out=attempt(e,c,act,lease(e,c,**change))
    assert not out["attempted"] and b.obs==0 and b.calls==0 and ledger(j)==((0,None),[])

def test_disabled_synthetic_candidate_never_actuates(tmp_path,e):
    # Portable equivalent of an unenrolled native installation. No site topology is shipped.
    e=replace(e,authority_key_sha256=None,adapter_enabled=False,independent_isolation_enrolled=False,
              usbipd_executable_sha256=None,pnputil_executable_sha256=None)
    assert e.valid() and not e.adapter_enabled and e.authority_key_sha256 is None
    c,j,b,act=setup(tmp_path,e)
    assert not attempt(e,c,act)["attempted"] and b.obs==0

@pytest.mark.parametrize("field,value",[
 ("instance_hash","f"*64),("parent_hash","f"*64),("container_hash","f"*64),("problem",42),("problem_status",1),
 ("address",8),("port","Port_#0008.Hub_#0004"),("parent_problem",43),("parent_path_exact",False),
 ("parent_children_known",False),("target_is_parent_child",False),("other_same_port_count",1),
 ("present_child_count",1),("target_children_known",False),("id",r"USB\VID_0000&PID_0002\OTHER")])
def test_exact_native_target_negative(e,tmp_path,field,value):
    c,j,b,act=setup(tmp_path,e)
    b.change=lambda f,n:f.get("target",{}).update({field:value})
    assert not attempt(e,c,act)["attempted"] and b.calls==0 and ledger(j)==((0,None),[])

@pytest.mark.parametrize("field,value",[("count",2),("old_hub_present_count",1),("target_bus_count",2),("target_owned_or_shared_count",1)])
def test_wrong_whole_native_branch(e,tmp_path,field,value):
    c,j,b,act=setup(tmp_path,e);b.change=lambda f,n:f.update({field:value})
    assert not attempt(e,c,act)["attempted"] and b.calls==0

@pytest.mark.parametrize("field",["present_count","attached_count","shared_count","bus_count"])
def test_any_live_approved_role_denies(e,tmp_path,field):
    c,j,b,act=setup(tmp_path,e);b.change=lambda f,n:f["roles"][0].update({field:1})
    assert not attempt(e,c,act)["attempted"] and b.calls==0

def test_duplicate_native_observation_denied(e,tmp_path):
    c,j,b,act=setup(tmp_path,e);b.case="duplicate"
    assert not attempt(e,c,act)["attempted"] and b.calls==0 and ledger(j)==((0,None),[])

@pytest.mark.parametrize("renew",[
 lambda l:replace(l,observed_seq=1),lambda l:replace(l,owner_key="f"*64),
 lambda l:replace(l,urgent=True),lambda l:replace(l,fence_fingerprint="e"*64),
 lambda l:replace(l,resolved_protected_epoch="e"*32,resolved_protected_seq=1)])
def test_renewal_mismatch_after_durable_reserve_consumes_without_command(e,tmp_path,renew):
    c,j,b,act=setup(tmp_path,e)
    out=attempt(e,c,act,refresh=renew)
    assert not out["attempted"] and b.calls==0 and ledger(j)==((1,None),[(1,"cancelled",None)])
    assert not attempt(e,c,act)["attempted"] and b.calls==0

@pytest.mark.parametrize("case",["timeout","crash","no_restore"])
def test_unknown_or_unverified_outcome_pending_no_repeat(e,tmp_path,case):
    c,j,b,act=setup(tmp_path,e);b.case=case
    out=attempt(e,c,act)
    assert out["attempted"] and not out["native_enumeration_restored"] and out["phase"]=="escalated"
    assert ledger(j)[0]==(1,1)
    j2=a.Journal(tmp_path,e,lambda p,d:True);b2=Mock(e,c,j2)
    act2=a.Actuator(e,j2,b2,KEY,ho.verify_host_lease,mono=c.mono,wall=c.wall,sleep=c.sleep)
    c.step(400000)
    l=lease(e,c,incident_id=2,generation=2,nonce="e"*32)
    assert not attempt(e,c,act2,l)["attempted"] and b2.calls==0

def test_known_nonzero_not_truth_of_enumeration(e,tmp_path):
    c,j,b,act=setup(tmp_path,e);b.case="nonzero_but_enum"
    assert attempt(e,c,act)["native_enumeration_restored"] and ledger(j)[1]==[(1,"enumerated",7)]

def test_cooldown_budget_and_clock_jump(e,tmp_path):
    c,j,b,act=setup(tmp_path,e);assert attempt(e,c,act)["native_enumeration_restored"]
    b.calls=0;b.obs=0
    assert not attempt(e,c,act,lease(e,c,incident_id=2,generation=2,nonce="e"*32))["attempted"]
    c.step(a.COOLDOWN_MS);b.calls=0
    assert attempt(e,c,act,lease(e,c,incident_id=2,generation=2,nonce="e"*32))["native_enumeration_restored"]
    c.step(a.COOLDOWN_MS);b.calls=0
    assert not attempt(e,c,act,lease(e,c,incident_id=3,generation=3,nonce="d"*32))["attempted"]
    c.w+=10**7
    assert not attempt(e,c,act,lease(e,c,incident_id=3,generation=3,nonce="d"*32))["attempted"]

def test_corrupt_pending_or_missing_db_no_replay(e,tmp_path):
    c,j,b,act=setup(tmp_path,e)
    con=sqlite3.connect(j.path);con.execute("UPDATE meta SET highwater=1,generation=1,pending=1,mono=1,wall=1");con.commit();con.close()
    assert not attempt(e,c,act)["attempted"] and b.calls==0
    j.path.unlink()
    assert not attempt(e,c,act)["attempted"] and b.calls==0

def test_native_backend_cannot_instantiate_nonwindows(e):
    if os.name!="nt":
        with pytest.raises(ValueError):a.NativeBackend(e)

def test_durable_final_guardian_fields_not_mere_signed_witness(e):
    c=Clock();first=lease(e,c);c.step(100)
    final=replace(first,issued_mono_ms=c.mono(),expires_mono_ms=c.mono()+5000,observed_seq=2)
    d=a.validated_lease(e,ho.sign_host_lease(final,KEY),KEY,ho.verify_host_lease,c.mono())
    p={k:d[k] for k in ("action","target_fingerprint","host_epoch","incident_id","generation","owner_key","nonce","fence_fingerprint")}
    p.update(observed_seq=1,expires_mono_ms=c.mono()+1000)
    state={"epoch":EPOCH,"sample_seq":2,"mono":c.mono(),"protected_epoch":None,"protected_seq":0,
        "incident":{"ordinal":1,"final_authorized_seq":2,"reconcile":False,"pending":p,
          "fence":{"fingerprint":FENCE,"generation":1,"owner_key":OWNER},"last_outcome":"reserved"}}
    assert a.guardian_state_matches(state,d,c.mono())
    for key,value in (("final_authorized_seq",None),("reconcile",True),("ordinal",2),("last_outcome","uncertain")):
        bad=copy.deepcopy(state);bad["incident"][key]=value
        assert not a.guardian_state_matches(bad,d,c.mono())
    bad=copy.deepcopy(state);bad["protected_seq"]=1
    assert not a.guardian_state_matches(bad,d,c.mono())
    bad=copy.deepcopy(state);bad["incident"]["pending"]["nonce"]="0"*32
    assert not a.guardian_state_matches(bad,d,c.mono())
