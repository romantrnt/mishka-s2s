"""Read-only supervisor receipt viewer. All state/time and files synthetic."""
import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path
import pytest
from scripts import healer_status as H


W=1_700_000_000_000
M=12345678


def receipt(**patch):
    return {'v':1,'supervisor_epoch':'a'*32,'sequence':8,'sampled_wall_ms':W,'sampled_monotonic_ms':M,
            'mode':'observe','phase':'healthy','reason':'healthy',
            'checks':{'task':'running','wsl':'running','process':'owned','api':'ready','safety':'protected',
                      'roles':dict.fromkeys(H.ROLE_KEYS,'ready')},'incident':None,'recent':[],**patch}


def observe(d,w=W+100,m=M+100):
    return H.project_status(d,wall_ms=w,monotonic_ms=m)


def incident():
    return {'ordinal':7,'started_wall_ms':W-5000,'attempts':1,'last_action':'pnp_restart_exact_role','last_role':'hid','last_outcome':'simulated_ok'}


def row(seq=7):
    return {'sequence':seq,'wall_ms':W-100,'monotonic_ms':M-100,'phase':'verifying','reason':'awaiting_verification','action':'pnp_restart_exact_role','role':'hid','outcome':'simulated_ok'}


def test_fresh_actual_healthy_observation_only_ready_not_acceptance():
    d=receipt();x=observe(d)
    assert x['ready'] is True and x['status']=='READY (verified observation)' and x['physical_acceptance'] is False
    assert x['observer_only'] and x['sample_age_s']==.1
    assert 'supervisor_epoch' not in x and 'a'*32 not in H.format_status(x)
    assert 'host-side observation' in H.format_status(x)
    d['checks']['roles']['rfid']='not_required';assert observe(d)['ready']
    d['checks']['roles']['rfid']='unknown';assert not observe(d)['ready']


@pytest.mark.parametrize('path,value', [('task','ready'),('task','disabled'),('task','mismatch'),('wsl','stopped'),('process','foreign_or_unproven'),('api','degraded'),('api','unreachable'),('hid','failed'),('lighting','unknown'),('audio','failed'),('capture','unknown'),('playback','failed'),('rfid','unknown')])
def test_healthy_headline_does_not_override_real_checks(path,value):
    d=receipt();target=d['checks']['roles'] if path in H.ROLE_KEYS else d['checks'];target[path]=value
    assert observe(d)['ready'] is (path=='task' and value=='ready')


@pytest.mark.parametrize('mode,phase,reason,word',[('simulate','healthy','healthy','SIMULATED'),('observe','planned','plan_available','not executed'),('observe','verifying','awaiting_verification','verifying'),('observe','waiting','backoff','waiting'),('observe','blocked','remote_maintenance','REMOTE MAINTENANCE'),('observe','blocked','protected_owner','PROTECTED'),('observe','blocked','lease_missing','blocked'),('observe','suspect','insufficient_samples','ATTENTION'),('observe','escalated','attempt_budget','escalated')])
def test_attempt_or_simulation_is_not_ready(mode,phase,reason,word):
    d=receipt(mode=mode,phase=phase,reason=reason,incident=incident(),recent=[row()])
    x=observe(d);assert not x['ready'] and word in x['status'] and x['incident']['last_role']=='hid'
    assert x['incident']['last_outcome']=='simulated_ok' and x['recent_count']==1
    assert 'No operation is sent' in H.format_status(x)
    if reason!='remote_maintenance':assert 'REMOTE MAINTENANCE' not in x['status']


def test_inaccessible_api_explicit_even_with_policy_suspect():
    d=receipt(phase='suspect',reason='api_unreachable');d['checks']['api']='unreachable'
    assert observe(d)['status'].startswith('INACCESSIBLE') and not observe(d)['ready']


@pytest.mark.parametrize('w,m,reason',[(W+90_001,M+90_001,'stale_status_receipt'),(W-1,M+10,'clock_domain_unverified'),(W+100,M-1,'clock_domain_unverified'),(W+100,M+60_000,'clock_domain_unverified'),(W+20_000,M+100,'clock_domain_unverified')])
def test_stale_archive_and_clock_change_never_ready(w,m,reason):
    x=observe(receipt(),w,m);assert x['status']=='INACCESSIBLE' and not x['ready'] and x['reason']==reason
    assert x['checks'] is None and x['incident'] is None


def test_historical_monotonic_epoch_allowed_but_duplicate_or_future_sequences_denied():
    old=row(3);old['monotonic_ms']=M+9_000_000 # historical process epoch, not latest freshness
    old['wall_ms']=W+600_000 # prior wall clock before rewind
    d=receipt(recent=[old,row(7)])
    assert observe(d)['ready']
    assert not observe(receipt(recent=[row(7),row(7)]))['ready']
    assert not observe(receipt(recent=[row(9)]))['ready']


@pytest.mark.parametrize('mutator',[lambda d:d.update(v=True),lambda d:d.update(mode='active'),lambda d:d.update(reason='PRIVATE_URL'),lambda d:d.update(supervisor_epoch='PRIVATE_TOKEN'),lambda d:d.update(untrusted='PRIVATE_ARGS'),lambda d:d.update(sequence=True),lambda d:d.update(recent=[row(i) for i in range(33)]),lambda d:d.update(incident={**incident(),'ordinal':0}),lambda d:d.update(incident={**incident(),'last_role':'PRIVATE_DEVICE'}),lambda d:d['checks'].update(raw='PRIVATE_ID'),lambda d:d['checks']['roles'].update(hid='PRIVATE_PATH'),lambda d:d.update(recent=[{**row(),'outcome':'PRIVATE_STDOUT'}])])
def test_malformed_receipt_fail_closed_never_leaks_raw(mutator):
    d=receipt();mutator(d);x=observe(d);assert not x['ready'] and x['reason']=='invalid_status_receipt'
    assert 'PRIVATE' not in json.dumps(x) and 'PRIVATE' not in H.format_status(x)


def write_receipt(tmp_path,value=None,raw=None):
    folder=tmp_path/'private';folder.mkdir(mode=0o700,exist_ok=True)
    p=folder/H.RECEIPT_NAME;p.write_bytes(raw if raw is not None else json.dumps(value).encode());p.chmod(0o600);return p


def test_read_only_file_and_stable_bytes(tmp_path):
    p=write_receipt(tmp_path,receipt());raw=p.read_bytes();mtime=p.stat().st_mtime_ns
    x=H.read_status(p,wall_ms=W+10,monotonic_ms=M+10)
    assert x['ready'] and p.read_bytes()==raw and p.stat().st_mtime_ns==mtime
    # No private journal is opened or read by the observer, regardless of presence.
    journal=p.parent/'healer-journal.json';journal.write_text('PRIVATE_JOURNAL')
    assert H.read_status(journal,wall_ms=W+10,monotonic_ms=M+10)['status']=='INACCESSIBLE'
    assert 'PRIVATE_JOURNAL' not in H.format_status(x)


@pytest.mark.parametrize('data',[b'{"v":1,"v":1}',b'{"v":NaN}',b'not-json',b'x'*(64*1024+1),b'\xff\xfe'])
def test_malformed_file_bounded_and_no_error_leak(tmp_path,data):
    p=write_receipt(tmp_path,raw=data);x=H.read_status(p,wall_ms=W+10,monotonic_ms=M+10)
    assert not x['ready'] and x['reason']=='receipt_unavailable_or_invalid'


def test_missing_world_readable_and_link_refuse(tmp_path):
    assert not H.read_status(tmp_path/'missing'/H.RECEIPT_NAME)['ready']
    p=write_receipt(tmp_path,receipt());p.chmod(0o644)
    if os.name=='posix':assert not H.read_status(p,wall_ms=W+1,monotonic_ms=M+1)['ready']
    p.chmod(0o600);new=p.parent/'actual.json';p.rename(new);p.symlink_to(new)
    assert not H.read_status(p,wall_ms=W+1,monotonic_ms=M+1)['ready']
    assert new.is_file()


def test_cli_actual_process_never_rewrites_status_or_starts_command(tmp_path):
    d=receipt(sampled_wall_ms=time.time_ns()//1_000_000,sampled_monotonic_ms=time.monotonic_ns()//1_000_000)
    p=write_receipt(tmp_path,d);old=p.read_bytes();program=Path(H.__file__)
    result=subprocess.run([sys.executable,'-B',str(program),'--receipt',str(p),'--json'],capture_output=True,check=False,text=True)
    assert result.returncode==0 and json.loads(result.stdout)['ready'] and p.read_bytes()==old and not result.stderr
    d['mode']='simulate';p=write_receipt(tmp_path,d);result=subprocess.run([sys.executable,'-B',str(program),'--receipt',str(p)],capture_output=True,check=False,text=True)
    assert result.returncode==2 and 'SIMULATED' in result.stdout and 'READY (verified observation)' not in result.stdout


def test_closed_incident_retains_last_role_only_no_fake_execution():
    r=row();r['outcome']='recovered';d=receipt(mode='simulate',phase='healthy',reason='recovered',incident=None,recent=[r])
    x=observe(d);text=H.format_status(x)
    assert not x['ready'] and x['incident'] is None
    assert x['last_recorded_action']=={'action':'pnp_restart_exact_role','role':'hid','outcome':'recovered'}
    assert 'Last recorded action: pnp_restart_exact_role  role hid  recovered' in text and 'SIMULATED' in text


def test_atomic_replace_during_receipt_read_never_reasserts_old_ready(tmp_path,monkeypatch):
    p=write_receipt(tmp_path,receipt());original_read=os.read;once=[False]
    def replaced(fd,n):
        result=original_read(fd,n)
        if not once[0]:
            once[0]=True;q=p.parent/'new';q.write_text(json.dumps(receipt(phase='suspect',reason='role_fault')));q.chmod(0o600);os.replace(q,p)
        return result
    monkeypatch.setattr(os,'read',replaced);x=H.read_status(p,wall_ms=W+10,monotonic_ms=M+10)
    assert once[0] and x['status']=='INACCESSIBLE' and not x['ready']
