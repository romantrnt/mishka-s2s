"""Portable exact host-orchestration producer→viewer tests; synthetic only."""
import copy
from dataclasses import replace
import json
from pathlib import Path
import pytest
from deploy.clinical import host_orchestration as H, healer_layered_status as V, host_orchestration_runner as runner

W=1_700_000_000_000;M=1_000_000;E='b'*32
FACTS={'windows':'alive','usbipd':'reachable','wsl_listed':'running','wsl_shell':'responsive','guest':'fresh','core':'owned','api':'ready','observer':'fresh','power':'verified','visit':'clear','boot_task':'running','observer_task':'running','boot_retry_policy':'bounded_3x1m'}


def sample(n=1,offset=0,*,fields=None,native='present',guest_roles='bound',ages=None,branch=None,maintenance=False):
    now=M+offset;d={**FACTS,**(fields or {})};ages=ages or {}
    facts={k:H.Fact(x,now-ages.get(k,0)) for k,x in d.items()}
    def role(r):
        nv=native[r] if isinstance(native,dict) else native;gv=guest_roles[r] if isinstance(guest_roles,dict) else guest_roles
        return H.RoleObservation(r,H.Fact(nv,now-ages.get('native_'+r,0)),H.Fact(gv,now-ages.get('guest_'+r,0)))
    return H.HostEvidence(E,n,now,W+offset,roles=tuple(role(r) for r in H.ROLES),branch=branch,remote_maintenance=maintenance,**facts)


def actual(e,state=None,mode='observe'):
    s,plan=H.step(H.initial() if state is None else state,e);assert plan is None
    q=H.status(s,e,mode=mode);assert V.validate_snapshot(q)
    return s,q


def view(q,delta=0,source='observed'):
    old=copy.deepcopy(q);r=V.project_status(q,wall_ms=q['sampled_wall_ms']+delta,monotonic_ms=q['sampled_monotonic_ms']+delta,source=source)
    assert old==q and r['physical_acceptance'] is False and r['maintenance_authority'] is False
    assert E not in json.dumps(r) and 'host_epoch' not in r and 'sampled_wall_ms' not in r
    return r


def test_contract_exact_source_constants():
    for k in ('ROLES','CHAIN','ACTIONS','FAULTS','PHASES','REASONS','OUTCOMES','LAYER_VALUES','TTL'):assert getattr(V,k)==getattr(H,k)


@pytest.mark.parametrize('visit',['clear','active','urgent','unknown'])
def test_ordinary_software_readiness_does_not_authorize_maintenance(visit):
    state,q=actual(sample(fields={'visit':visit}));first=view(q)
    assert not first['ready'] and first['status']=='SOFTWARE HEALTH OBSERVED / AWAITING INDEPENDENT SAMPLE'
    _,q=actual(sample(2,3000,fields={'visit':visit}),state);r=view(q)
    assert r['ready'] and not r['recovered'] and r['status']=='OBSERVED SOFTWARE READY'
    assert r['protected']=={'clear':'no_current_clearance','active':'active_visit','urgent':'urgent_visit','unknown':'no_current_clearance'}[visit]
    assert V.alert_transition(None,r) is None
    assert not view(q,source='unverified')['ready']
    state,_=actual(sample(),mode='simulate');_,sim=actual(sample(2,3000),state,mode='simulate');assert not view(sim)['ready'] and V.alert_transition(None,view(sim)) is None


@pytest.mark.parametrize('fields,native,guest_roles,fault,label',[
    ({'windows':'unavailable'},'unknown','unknown','native_windows_unavailable','NATIVE WINDOWS STATUS UNAVAILABLE'),
    ({'usbipd':'unavailable'},'unknown','unknown','usbipd_unavailable','WINDOWS ALIVE / USBIPD UNAVAILABLE'),
    ({'wsl_listed':'stopped','wsl_shell':'unknown'},'present','unknown','wsl_unavailable','WSL LISTED STOPPED'),
    ({'wsl_shell':'unresponsive','api':'timeout'},'present','unbound','wsl_unresponsive','WSL LISTED RUNNING / SHELL UNRESPONSIVE'),
    ({'guest':'missing'},'present','unknown','guest_missing','GUEST RECEIPT MISSING'),
    ({'guest':'duplicate'},'present','unknown','guest_stale','GUEST RECEIPT DUPLICATE'),
    ({'guest':'previous'},'present','unknown','guest_stale','GUEST RECEIPT PREVIOUS'),
    ({'guest':'stale'},'present','unknown','guest_stale','GUEST RECEIPT STALE'),
    ({'guest':'timeout','core':'unknown','api':'timeout'},'present','unknown','guest_stale','GUEST DIAGNOSTIC TIMEOUT'),
    ({'core':'absent','api':'unreachable'},'present','unknown','core_unavailable','OWNED CLINICAL CORE ABSENT'),
    ({'core':'unproven'},'present','unknown','core_unavailable','CLINICAL CORE OWNERSHIP UNPROVEN'),
    ({'api':'timeout'},'present','bound','api_unreachable','API TIMEOUT'),
    ({'api':'auth_failed'},'present','bound','api_auth_failed','API AUTHENTICATION FAILED'),
    ({'api':'degraded'},'present','bound','api_degraded','API DEGRADED'),
    ({'observer':'missing','observer_task':'ready'},'present','bound','observer_stale','OBSERVER TASK READY / NO CURRENT WATCHDOG RECEIPT'),
    ({'observer':'stale','observer_task':'running'},'present','bound','observer_stale','OBSERVER RECEIPT STALE'),
    ({'observer':'previous'},'present','bound','observer_stale','OBSERVER RECEIPT PREVIOUS'),
    ({'boot_task':'disabled'},'present','bound','boot_task_unavailable','CLINICAL BOOT TASK DISABLED'),
    ({'power':'unstable'},'present','bound','power_unproved','POWER CONDITION UNPROVED'),
    ({},dict(hid='missing',lighting='present',audio='present',rfid='unknown'),'unknown','partial_role_loss','PARTIAL NATIVE ROLE LOSS'),
    ({},dict(hid='ambiguous',lighting='present',audio='present',rfid='unknown'),'unknown','ambiguous_identity','NATIVE ROLE IDENTITY AMBIGUOUS'),
    ({},'missing','unknown','all_roles_lost','REQUIRED NATIVE ROLES LOST')])
def test_actual_fault_classes(fields,native,guest_roles,fault,label):
    _,q=actual(sample(fields=fields,native=native,guest_roles=guest_roles));r=view(q)
    assert r['failure_class']==fault and r['status']==label and not r['ready']
    assert 'WATCHDOG LOOP STALE' not in r['status'] # task row alone cannot prove it
    assert V.alert_transition(None,r)['kind'] in ('critical_fault','readiness_unverified')
    assert V.alert_transition(r,r) is None


def test_old_layer_age_not_reinitialized_by_new_status_serialization():
    _,q=actual(sample(ages={'native_hid':29_990,'guest':44_990,'observer':89_990}));r=view(q,delta=11)
    assert r['layers']['native_roles']['hid']=='unknown' and r['layer_age_ms']['native_roles']['hid']==30_001
    assert r['layers']['guest']=='unknown' and r['layers']['observer']=='unknown' and not r['ready']
    assert not r['native_enumeration_current'] and not r['guest_binding_current']
    assert view(q,delta=90_001)['receipt']=='stale'
    x=V.project_status(q,wall_ms=W+10_000,monotonic_ms=M,source='observed');assert x['reason']=='clock_unverified' and not x['ready']


def test_timeout_never_core_death_or_false_ready():
    _,q=actual(sample(fields={'wsl_shell':'unresponsive','guest':'timeout','core':'owned','api':'timeout','visit':'clear'}));r=view(q)
    assert r['layers']['core']=='unknown' and r['layers']['api']=='timeout' and r['layers']['visit']=='unknown'
    assert not r['ready'] and r['protected']=='no_current_clearance'


def test_explicit_maintenance_is_not_fault_or_green():
    _,q=actual(sample(maintenance=True));r=view(q)
    assert r['remote_maintenance'] and r['protected']=='fenced' and not r['ready'] and r['status'].startswith('REMOTE MAINTENANCE')


def test_actual_runtime_only_restoration_is_not_rebind_proof():
    s,q=actual(sample(fields={'api':'timeout'}))
    first=view(q);s,q=actual(sample(2,20_000),s);r=view(q);assert not r['ready']
    s,q=actual(sample(3,25_000),s);r=view(q)
    assert s['phase']=='recovered' and q['recovery_completion']['kind']=='observed_runtime_only'
    assert r['ready'] and not r['recovered'] and r['verification']['hook']=='unverified' and r['verification']['dark']=='unverified'
    assert V.alert_transition(first,r)['kind']=='software_ready_observed'
    stale=view(q,31_000);assert not stale['ready'] and V.alert_transition(r,stale)['kind']=='readiness_lost'


def test_native_enumeration_is_not_attach_or_guest():
    # Synthetic distinct facts, not an actual incident. No WSL shell probe.
    b=H.BranchObservation(M,None,True,True,1,1,43,True,True,0,0,0,False,tuple(H.CHAIN))
    fields={'wsl_shell':'unknown','guest':'unknown','core':'unknown','api':'timeout','observer':'missing','observer_task':'ready','visit':'unknown','power':'unknown'}
    pre=sample(fields=fields,native='missing',guest_roles='unknown',branch=b)
    state,q=actual(pre);r=view(q);assert r['failure_class']=='all_roles_lost_code43' and not r['ready']
    e=sample(2,15_000,fields=fields,native=dict(hid='present',lighting='present',audio='present',rfid='missing'),guest_roles=dict.fromkeys(H.ROLES,'unknown'))
    state,q=actual(e,state);r=view(q)
    assert r['native_enumeration_current'] and not r['guest_binding_current'] and not r['ready']
    assert r['layers']['wsl_listed']=='running' and r['layers']['wsl_shell']=='unknown' and r['layers']['api']=='timeout'
    assert r['verification']['guest_rebind']=='unverified' and r['verification']['hook']=='unverified' and r['verification']['dark']=='unverified' and r['verification']['admission']=='unknown'
    assert 'USBIP ATTACHED' not in V.render_text(r).upper()


def test_malformed_snapshot_and_raw_fields_fail_closed():
    _,q=actual(sample());bad=copy.deepcopy(q);bad['layers']['windows']='PRIVATE raw command';r=view(bad)
    assert not r['ready'] and 'PRIVATE' not in json.dumps(r)
    bad=copy.deepcopy(q);bad['layer_age_ms']['guest']=True;assert not view(bad)['ready']
    bad=copy.deepcopy(q);bad['private']='owner';assert not view(bad)['ready']
    bad=copy.deepcopy(q);bad['recovery_completion']={'kind':'raw','wall_ms':W,'sequence':1};assert not view(bad)['ready']


def test_fresh_old_observer_task_ready_is_not_24h_monitor_ready():
    s,q=actual(sample(fields={'observer_task':'ready'}));s,q=actual(sample(2,3000,fields={'observer_task':'ready'}),s);r=view(q)
    assert r['layers']['observer']=='fresh' and r['layers']['observer_task']=='ready' and not r['ready']
    assert r['status']=='SOFTWARE HEALTH OBSERVED / WATCHDOG NOT VERIFIED RUNNING'


def test_actual_frontend_cli_simulated_native_return_is_no_rebind(tmp_path):
    path=tmp_path/'synthetic';path.mkdir(mode=0o700);runner.demo(path)
    q=json.loads((path/runner.STATUS).read_bytes());r=view(q)
    assert q['mode']=='simulate' and r['source']=='simulation' and not r['ready'] and not r['recovered']
    # The fixture producer performed a native-only simulated recovery, guarded
    # by its synthetic fence. That is not guest rebind or physical clearance.
    assert r['native_enumeration_current'] and not r['guest_binding_current']
    assert r['verification']['native_enumeration']=='observed' and r['verification']['guest_rebind']=='unverified'
    assert r['verification']['hook']=='unverified' and r['verification']['dark']=='unverified' and r['verification']['admission']=='closed'
    assert r['layers']['wsl_shell']=='unresponsive' and r['layers']['api']=='timeout'
    aged=view(q,5001);assert aged['verification']['native_enumeration']=='unverified' and aged['verification']['admission']=='unknown'
    assert V.alert_transition(None,r) is None


def test_actual_simulated_runner_handoff_and_recovered_provenance(tmp_path):
    import hashlib
    path=tmp_path/'isolated';path.mkdir(mode=0o700)
    runner.demo(path)  # real actual source; synthetic executor only
    epoch='1'*32;target='a'*64;owner='b'*64;fence='c'*64;new='e'*64;key=b's'*32;base=1_800_000_000_000
    en=H.Enrollment(target,'d'*64,hashlib.sha256(key).hexdigest(),True,True)
    def evidence(seq,ms,*,opened=False):
        roles=tuple(H.RoleObservation(r,H.Fact('present',ms),H.Fact('bound',ms-4999 if not opened else ms),1,1,1,True,hashlib.sha256(r.encode()).hexdigest()) for r in H.CHAIN)
        f=H.FenceObservation(ms,epoch,1,1,fence,new if opened else owner,True,not opened,not opened,not opened,not opened,True,True,None,0)
        rb=None if opened else H.RebindObservation(ms,epoch,1,fence,1,new,2,True,True,True,True,True,True,True,True,True)
        op=H.OpenObservation(ms,epoch,1,fence,1,new,2,True,True,True,True) if opened else None
        facts={k:H.Fact(v,ms) for k,v in FACTS.items()}
        return H.HostEvidence(epoch,seq,ms,base+ms,roles=roles,fence=f,rebind=rb,opened=op,**facts)
    def read():
        q=json.loads((path/runner.STATUS).read_bytes());r=view(q);assert q['mode']=='simulate' and not r['ready'] and not r['recovered'];return q,r
    with runner.Journal(path,'simulate') as journal:
        r=runner.Runner(journal,en,key)
        e=evidence(9,43_000);assert r.observe(e) is None
        q,x=read();assert q['phase']=='handoff' and x['verification']['guest_rebind']=='observed' and x['verification']['hook']=='on_hook' and x['verification']['dark']=='host_baseline_written' and x['verification']['admission']=='handoff_only'
        expired=view(q,2);assert expired['verification']['guest_rebind']=='unverified' and expired['verification']['hook']=='unverified' and expired['verification']['dark']=='unverified' and expired['verification']['admission']=='unknown'
        assert r.observe(evidence(10,46_000,opened=True)) is None
        q,x=read();assert q['phase']=='handoff' and x['verification']['admission']=='observed_open' and not x['ready']
        assert r.observe(evidence(11,49_000,opened=True)) is None
        q,x=read();assert q['phase']=='recovered' and q['recovery_completion']['kind']=='verified_handoff_open'
        assert x['recovery_completion']['kind']=='verified_handoff_open' and x['source']=='simulation' and V.alert_transition(None,x) is None



def test_invalid_simulated_receipt_cannot_emit_observed_alert():
    _,q=actual(sample(),mode='simulate');broken={**q,'unexpected':'invalid'};r=view(broken)
    assert r['source']=='simulation' and not r['ready'] and V.alert_transition(None,r) is None
