"""Portable native SCM and restart ledger producer→safe display, synthetic only."""
from dataclasses import replace
import json
from deploy.clinical import host_service_restart_guard as G, healer_service_status as V

W=1_700_000_000_000;M=1_000_000;E='b'*32


def scm(n,offset,code=3,cp=0,hint=0,uncertain=False,exact=True,epoch=E):
    return G.ServiceObservation(epoch,n,M+offset,W+offset,code if exact else None,cp if exact else None,hint if exact else None,0 if exact else None,0 if exact else None,exact,uncertain)


def step(e,state=None):
    s=G.service_step(G.service_initial() if state is None else state,e);return s,G.service_status(s,e)


def show(s,delta=0,source='observed'):
    r=V.project_service_status(s,wall_ms=s['sampled_wall_ms']+delta,monotonic_ms=s['sampled_monotonic_ms']+delta,source=source)
    assert not r['ready'] and not r['restarted'] and not r['automatic_retry_allowed'] and not r['force_allowed'] and not r['start_authorized']
    assert E not in json.dumps(r) and 'sampled_wall_ms' not in r and 'sampled_monotonic_ms' not in r
    return r


def test_exact_no_progress_signal_then_stall_never_restarts():
    s,q=step(scm(1,0));v=show(q);assert v['state']=='stop_pending' and v['phase']=='no_progress_signal' and v['pending_elapsed_ms']==0
    assert v['checkpoint']==v['wait_hint_ms']==0
    # No later actual query: no extrapolated pending duration / stall claim.
    aged=show(q,6000);assert aged['pending_elapsed_ms']==0 and aged['phase']=='no_progress_signal'
    s,q=step(scm(2,5000),s);v=show(q);assert v['phase']=='stalled' and 'NO PROGRESS WITHIN BOUND' in v['status']
    assert 'No completed restart' in V.render_service_status(v)
    assert show(q,31_000)['state']=='unknown' and show(q,31_000)['last_observed_state']=='stop_pending'


def test_actual_checkpoint_progress_cannot_extend_absolute_bound():
    s=None
    for n,offset in enumerate(range(0,45_001,5000),1):s,q=step(scm(n,offset,cp=n,hint=10_000),s)
    r=show(q);assert r['pending_elapsed_ms']==45_000 and r['phase']=='stalled' and 'ABSOLUTE BOUND REACHED' in r['status']


def test_running_after_uncertain_stop_not_reconciliation_or_restart():
    s,q=step(scm(1,0,uncertain=True));s,q=step(scm(2,1000,code=4),s);r=show(q)
    assert r['state']=='running' and r['phase']=='reconciliation_required' and r['operation_uncertain']
    assert 'NOT PROOF OF RESTART' in r['status'] and 'UNRECONCILED' in r['status']
    s,q=step(scm(3,2000,code=1),s);r=show(q);assert r['state']=='stopped' and 'NO START AUTHORITY' in r['status']


def test_unknown_query_and_unverified_clock_safe():
    s,q=step(scm(1,0,exact=False));assert show(q)['state']=='unknown'
    bad={**q,'force_allowed':True};assert show(bad)['receipt']=='unproven'
    r=V.project_service_status(q,wall_ms=q['sampled_wall_ms']+10_000,monotonic_ms=q['sampled_monotonic_ms'],source='observed');assert r['receipt']=='unproven'
    assert show(q,source='unverified')['status'].startswith('UNVERIFIED')


def restart_view(q,delta=0,source='observed'):
    r=V.project_restart_status(q,wall_ms=q['sampled_wall_ms']+delta,monotonic_ms=q['sampled_monotonic_ms']+delta,source=source)
    assert not r['ready'] and not r['repeat_allowed'] and not r['actual_restart_executor'] and not r['recovery_authorized'] and not r['physical_acceptance']
    assert 'host_epoch' not in r and 'sampled_wall_ms' not in r
    return r


def test_actual_crossboot_simulated_ledger_does_not_repeat_or_claim_ready(tmp_path):
    p=tmp_path/'simulation';p.mkdir(mode=0o700);G.demo(p)
    q=json.loads((p/G.RESTART_STATUS).read_bytes());r=restart_view(q)
    assert r['source']=='simulation' and r['budget_spent'] and r['new_boot_observed'] and not r['postboot_verified']
    assert 'ORIGIN AND POSTBOOT READINESS UNPROVEN' in r['status']
    stale=restart_view(q,30_001);assert stale['receipt']=='stale' and stale['budget_spent'] is None and stale['last_budget_spent'] is True
    assert restart_view({**q,'repeat_allowed':True})['receipt']=='unproven'


def test_own_simulated_reboot_proof_still_historical_on_another_boot(tmp_path):
    p=tmp_path/'simulation';p.mkdir(mode=0o700);G.demo(p)
    state=json.loads((p/G.RESTART_JOURNAL).read_bytes());record=state['records'][0]
    # Use simulator-created synthetic ledger identity only; no real target.
    def ctx(boot,seq=2):
        t=5000+seq*1000
        return G.RestartContext(incident_fingerprint=record['incident_fingerprint'],host_fingerprint=record['host_fingerprint'],native_boot_fingerprint=boot,
            host_epoch='3'*32,sequence=seq,monotonic_ms=t,wall_ms=1_800_000_000_000+t,fence_fingerprint=record['fence_fingerprint'],fence_generation=record['fence_generation'],proof_mono_ms=t,
            native_host_attested=True,independent_preboot_power_path=True,exact_boot_task_bounded_retry=True,durable_fence_attested=True,attach_closed=True,admission_closed=True,egress_closed=True,
            old_outputs_revoked=True,old_owners_retired=True,no_foreign_consumer=True,prior_active_urgent_clear=True,active_visit=False,urgent=False,verified_onhook=True,verified_dark=True,
            postboot_owner_verified=True,postboot_health_verified=True)
    e=ctx(record['new_boot_fingerprint']);state=G.observe_restart(state,e);q=G.restart_status(state,e,'simulate');r=restart_view(q)
    assert r['phase']=='new_boot_observed' and not r['postboot_verified']
    # Replaying the same actual receipt cannot satisfy the second proof.
    same=G.observe_restart(state,e);assert same==state
    e=ctx(record['new_boot_fingerprint'],4);state=G.observe_restart(state,e);q=G.restart_status(state,e,'simulate');r=restart_view(q)
    assert r['phase']=='verified_postboot' and r['postboot_verified'] and r['source']=='simulation' and 'CURRENT POSTBOOT' in r['status']
    assert not restart_view(q,1)['postboot_verified'] # exact-source-sample positive proof only without age
    stale=replace(e,proof_mono_ms=e.monotonic_ms-5001);old=restart_view(G.restart_status(state,stale,'simulate'));assert not old['postboot_verified'] and 'CURRENT POSTBOOT UNVERIFIED' in old['status']
    another=ctx('9'*64,5);state=G.observe_restart(state,another);q=G.restart_status(state,another,'simulate');r=restart_view(q)
    assert r['budget_spent'] and r['phase']=='uncertain' and r['new_boot_observed'] and not r['postboot_verified'] and 'PRIOR BOOT MILESTONE' in r['status']
    assert not r['repeat_allowed']


def test_service_alert_dedup_never_turns_stall_into_restart():
    s,q=step(scm(1,0));first=show(q);assert V.recovery_transition_alert(None,first) is None
    s,q=step(scm(2,5000),s);stalled=show(q)
    assert V.recovery_transition_alert(first,stalled)=={'kind':'scm_stop_not_confirmed','severity':'critical'}
    assert V.recovery_transition_alert(stalled,stalled) is None
    stale=show(q,30_001);assert V.recovery_transition_alert(stalled,stale)=={'kind':'scm_state_unverified','severity':'warning'}
    s,q=step(scm(3,7000,code=1),s);stopped=show(q)
    assert V.recovery_transition_alert(stalled,stopped)=={'kind':'scm_stopped_observed','severity':'info'}
    assert V.recovery_transition_alert(None,{**stalled,'source':'simulation'}) is None
