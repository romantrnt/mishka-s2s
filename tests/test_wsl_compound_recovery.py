"""Synthetic exact guardian + readback + real local journal. No native action."""
from dataclasses import replace,asdict
import copy,hashlib,sqlite3,threading,subprocess,types,time
import pytest
from deploy.clinical import host_orchestration as o,host_service_restart_guard as g,wsl_compound_recovery as c
H=lambda x:x*64
EPOCH='1'*32;KEY=b'k'*32;WALL=1800000000000;TARGET=H('a');OWNER=H('b');FENCE=H('c');OLD=H('d');NEW=H('e')
OUT=o.Enrollment(H('f'),TARGET,c.sha(KEY),True,True)
EN=c.Enrollment(H('1'),TARGET,H('2'),H('3'),H('4'),H('5'),H('6'),H('7'),H('8'),c.sha(KEY),True)

def f(v,t):return o.Fact(v,t)
def ev(seq,t,running=True,**kw):
    roles=tuple(o.RoleObservation(r,f('present',t),f('unknown',t),1,0,0,True,c.sha(r.encode())) for r in o.CHAIN)
    w=o.WslObservation(t,TARGET,True,True,1,int(running),True,running,0,0,True,True)
    fence=o.FenceObservation(t,EPOCH,1,1,FENCE,OWNER,True,True,True,True,True,True,True,None,0)
    d=dict(host_epoch=EPOCH,sample_seq=seq,monotonic_ms=t,wall_ms=WALL+t,windows=f('alive',t),usbipd=f('reachable',t),wsl_listed=f('running' if running else 'stopped',t),wsl_shell=f('unresponsive' if running else 'unknown',t),guest=f('timeout',t),api=f('timeout',t),power=f('verified',t),visit=f('clear',t),boot_task=f('running',t),observer=f('fresh',t),roles=roles,wsl=w,fence=fence)
    return o.HostEvidence(**dict(d,**kw))
def lease(e,**kw):
    d=dict(action='terminate_exact_wsl',target_fingerprint=TARGET,host_epoch=EPOCH,incident_id=1,generation=1,owner_key=OWNER,nonce='2'*32,issued_mono_ms=e.monotonic_ms,expires_mono_ms=e.monotonic_ms+5000,observed_seq=e.sample_seq,fence_fingerprint=FENCE,maintenance_held=True,durable_ack=True,attach_closed=True,admission_closed=True,egress_closed=True,old_outputs_revoked=True,cleanup_complete=True,inflight_drained=True,no_foreign_consumer=True,active_visit=False,urgent=False,verified_onhook=True,verified_dark=True,onhook_mono_ms=e.monotonic_ms,dark_mono_ms=e.monotonic_ms,physical_isolation_attested=True,attach_dispatch_exclusive=True,fence_readback=True,output_behavior_qualified=True,guest_cleanup_known=True,prior_active_urgent_clear=True,resolved_protected_epoch=None,resolved_protected_seq=0)
    return o.sign_host_lease(o.HostRecoveryLease(**dict(d,**kw)),KEY)
def ctx(e,state=4,*,old_retired=False,stamp=OLD,restart=True,cp=0,hint=0,**kw):
    obs=g.ServiceObservation(EPOCH,e.sample_seq,e.monotonic_ms,e.wall_ms,state,cp,hint,0,0,True)
    native=c.NativeProof(EN.owner_sid_sha256,EN.registration_sha256,1,EN.wsl_executable_sha256,EN.service_config_sha256,EN.service_acl_sha256,EN.service_image_sha256,EN.service_account_sha256,obs,True,state==4,0,stamp if state==4 else None,EN.service_account_sha256 if state==4 else None,old_retired)
    d=dict(native=native,host_fingerprint=EN.host_fingerprint,native_boot_fingerprint=H('9'),incident_fingerprint=H('0'),all_users_dedicated=True,exact_claims_zero=True,no_unknown_clients=True,boot_start_quiescent=True,old_owners_retired=True,independent_fence_attested=True,service_restart_required=restart)
    return c.Context(**dict(d,**kw))
def witness(step,res,e,ct):return c.sign_step(c.StepProof(step,c.sha(c.canon(res)),c.sha(c.canon(asdict(ct))),o._evidence_sha(e),e.monotonic_ms,e.monotonic_ms+5000),KEY)
def outer_reservation():
    s=o.initial()
    for i,t in enumerate((1000,16000,31000),1):s,p=o.step(s,ev(i,t),OUT);assert p is None
    a=ev(4,32000);s,p=o.step(s,a,OUT,lease(a),KEY);assert p and p['action']=='terminate_exact_wsl'
    b=ev(5,33000);s,r=o.reserve(s,p,b,OUT,lease(b),KEY);assert r and o.valid_state(s)
    return s,r,b

def start():
    s,r,e=outer_reservation();ct=ctx(e);local,ok=c.prepare(c.initial(),'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert ok and c.valid(local)
    e=ev(6,34000);s,ok=o.final_preflight(s,r,e,OUT,lease(e),KEY);assert ok;ct=ctx(e)
    return local,s,r,e,ct

def consumed():
    local,s,r,e,ct=start();d,p=c.consume(local,'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert p and c.valid(d)
    return d,p,s,r,e,ct

def progress(local,s,r,seq,t,state=4,**kw):
    e=ev(seq,t,False);s,_=o.step(s,e,OUT);ct=ctx(e,state,**kw)
    q=c.observe(local,s,r,e,OUT,lease(e),ct,witness('observe',r,e,ct),EN,KEY);assert c.valid(q)
    return q,s,e,ct

def stop_ready(restart=True):
    local,p,s,r,e,ct=consumed();local=c.command_result(local,p,ct,'accepted');assert local['records'][0]['phase']=='terminate_wait'
    local,s,e,ct=progress(local,s,r,7,36000,restart=restart);assert local['records'][0]['distro_samples']==1
    local,s,e,ct=progress(local,s,r,8,38000,restart=restart)
    assert local['records'][0]['phase']==('stop_ready' if restart else 'distro_terminated_native_only')
    return local,s,r

def stop_pending():
    local,s,r=stop_ready();e=ev(9,39000,False);s,_=o.step(s,e,OUT);ct=ctx(e);local,ok=c.prepare(local,'stop_service',s,r,e,OUT,lease(e),ct,witness('stop_service',r,e,ct),EN,KEY);assert ok
    e=ev(10,40000,False);s,_=o.step(s,e,OUT);ct=ctx(e);local,p=c.consume(local,'stop_service',s,r,e,OUT,lease(e),ct,witness('stop_service',r,e,ct),EN,KEY);assert p
    local=c.command_result(local,p,ct,'accepted');assert c.valid(local) and local['records'][0]['phase']=='stop_pending';return local,s,r

def start_ready():
    local,s,r=stop_pending();local,s,e,ct=progress(local,s,r,11,41000,3,cp=1,hint=5000);assert local['records'][0]['pending']['phase']=='waiting'
    local,s,e,ct=progress(local,s,r,12,43000,1,old_retired=True);assert local['records'][0]['phase']=='start_ready';return local,s,r

def start_pending():
    local,s,r=start_ready();e=ev(13,44000,False);s,_=o.step(s,e,OUT);ct=ctx(e,1,old_retired=True);local,ok=c.prepare(local,'start_service',s,r,e,OUT,lease(e),ct,witness('start_service',r,e,ct),EN,KEY);assert ok
    e=ev(14,45000,False);s,_=o.step(s,e,OUT);ct=ctx(e,1,old_retired=True);local,p=c.consume(local,'start_service',s,r,e,OUT,lease(e),ct,witness('start_service',r,e,ct),EN,KEY);assert p
    return c.command_result(local,p,ct,'accepted'),s,r

def test_exact_full_compound_native_only():
    local,s,r=start_pending();local,s,e,ct=progress(local,s,r,15,46000,2,old_retired=True,cp=1,hint=5000);local,s,e,ct=progress(local,s,r,16,48000,4,old_retired=True,stamp=NEW)
    assert local['records'][0]['phase']=='service_running_native_only' and [x['step'] for x in local['records'][0]['steps']]==list(c.STEPS)
    assert s['incident']['pending']==r and not c.status(local,ct)['clinical_ready'] and not c.status(local,ct)['guest_start_authorized']

def test_terminate_only_no_restart_required():
    local,s,r=stop_ready(False);e=ev(9,39000,False);s,_=o.step(s,e,OUT);ct=ctx(e,restart=False);q,ok=c.prepare(local,'stop_service',s,r,e,OUT,lease(e),ct,witness('stop_service',r,e,ct),EN,KEY);assert not ok and q==local

@pytest.mark.parametrize('bad',[dict(all_users_dedicated=False),dict(exact_claims_zero=False),dict(no_unknown_clients=False),dict(boot_start_quiescent=False),dict(old_owners_retired=False),dict(independent_fence_attested=False),dict(all_users_dedicated=None)])
def test_scope_denies(bad):
    local,s,r,e,ct=start();ct=replace(ct,**bad);q,p=c.consume(local,'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert p is None and q==local

@pytest.mark.parametrize('bad',[dict(active_visit=True),dict(urgent=True),dict(active_visit=None),dict(urgent=None),dict(verified_onhook=False,onhook_mono_ms=None),dict(verified_dark=False,dark_mono_ms=None),dict(attach_closed=False),dict(admission_closed=False),dict(egress_closed=False),dict(old_outputs_revoked=False),dict(no_foreign_consumer=False),dict(guest_cleanup_known=False,cleanup_complete=False),dict(prior_active_urgent_clear=False),dict(owner_key=H('9')),dict(nonce='3'*32),dict(issued_mono_ms=1,expires_mono_ms=5001)])
def test_existing_lease_controls(bad):
    local,s,r,e,ct=start();q,p=c.consume(local,'terminate',s,r,e,OUT,lease(e,**bad),ct,witness('terminate',r,e,ct),EN,KEY);assert p is None and q==local

@pytest.mark.parametrize('bad',[dict(owner_sid_sha256=H('9')),dict(registration_count=2),dict(registration_sha256=H('9')),dict(wsl_executable_sha256=H('9')),dict(service_config_sha256=H('9')),dict(service_acl_sha256=H('9')),dict(service_image_sha256=H('9')),dict(service_account_sha256=H('9')),dict(own_process=False),dict(active_dependents=1),dict(process_stamp=NEW),dict(process_account_sha256=H('9'))])
def test_exact_native_identity_denies(bad):
    local,s,r,e,ct=start();ct=replace(ct,native=replace(ct.native,**bad));q,p=c.consume(local,'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert p is None and q==local

def test_initial_external_stop_pending_no_terminate():
    s,r,e=outer_reservation();ct=ctx(e,3,cp=1,hint=5000);q,ok=c.prepare(c.initial(),'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert not ok and not q['records']

def test_timeout_never_continues_even_late_stopped():
    local,p,s,r,e,ct=consumed();local=c.command_result(local,p,ct,'uncertain');assert local['records'][0]['phase']=='uncertain'
    for n,t,state in ((7,36000,3),(8,41000,1),(9,46000,4)):
        q,s,e,ct=progress(local,s,r,n,t,state,old_retired=True);assert q==local
    q,ok=c.prepare(local,'start_service',s,r,e,OUT,lease(e),ct,witness('start_service',r,e,ct),EN,KEY);assert not ok

def test_external_stop_pending_after_confirmed_terminate_not_owned():
    local,p,s,r,e,ct=consumed();local=c.command_result(local,p,ct,'accepted');local,s,e,ct=progress(local,s,r,7,36000,3,cp=2,hint=5000);assert local['records'][0]['phase']=='uncertain'

def test_crash_after_dispatch_no_replay():
    local,p,s,r,e,ct=consumed();assert local['records'][0]['phase']=='terminate_dispatched'
    q,new=c.consume(local,'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert q==local and new is None
    q,s,e,ct=progress(local,s,r,7,36000,1,old_retired=True);assert q==local

def test_stop_terminal_without_old_process_retired_no_start():
    local,s,r=stop_pending();local,s,e,ct=progress(local,s,r,11,41000,1,old_retired=False);assert local['records'][0]['phase']=='uncertain'

def test_start_old_process_fingerprint_denied():
    local,s,r=start_pending();local,s,e,ct=progress(local,s,r,15,46000,4,old_retired=True,stamp=OLD);assert local['records'][0]['phase']=='uncertain'

def test_native_stop_stall_absolute_and_late_terminal():
    local,s,r=stop_pending();local,s,e,ct=progress(local,s,r,11,41000,3,cp=1,hint=1000);local,s,e,ct=progress(local,s,r,12,42000,3,cp=1,hint=10000);assert local['records'][0]['phase']=='uncertain' and local['records'][0]['outcome']=='stalled'
    q,s,e,ct=progress(local,s,r,13,43000,1,old_retired=True);assert q==local

@pytest.mark.parametrize('operation,pstate,tstate',[('stop_service',3,1),('start_service',2,4)])
def test_pending_absolute_progress_never_extends(operation,pstate,tstate):
    p=g.compound_pending(operation,EPOCH,1000,1)
    for seq,t,cp in [(2,2000,1),(3,10000,2),(4,18000,3),(5,26000,4),(6,34000,5),(7,42000,6)]:
        p=g.compound_pending_step(p,g.ServiceObservation(EPOCH,seq,t,WALL+t,pstate,cp,10000,0,0,True));assert p.phase=='waiting'
    p=g.compound_pending_step(p,g.ServiceObservation(EPOCH,8,46000,WALL+46000,tstate,0,0,0,0,True));assert p.phase=='stalled'


def journal(tmp_path,initial):
    path=tmp_path/'ledger.sqlite3';db=sqlite3.connect(path);db.execute('CREATE TABLE compound_state(slot INTEGER PRIMARY KEY,payload TEXT NOT NULL)');db.execute('INSERT INTO compound_state VALUES(1,?)',(c.canon(initial).decode(),));db.commit();db.close();path.chmod(0o600);tmp_path.chmod(0o700)
    return c.DurableJournal(path,lambda:True,lambda p:True)

def test_dispatch_durable_readback_and_inert(tmp_path):
    local,s,r,e,ct=start();j=journal(tmp_path,local);backend=c.InertBackend(['accepted']);w=witness('terminate',r,e,ct)
    try:
        result=c.dispatch(j,'terminate',s,r,e,OUT,lease(e),ct,w,EN,KEY,backend,lambda:(s,e,lease(e),ct,w));assert result=='accepted' and backend.calls==['terminate'];assert j.load()['records'][0]['phase']=='terminate_wait'
        assert c.dispatch(j,'terminate',s,r,e,OUT,lease(e),ct,w,EN,KEY,backend,lambda:(s,e,lease(e),ct,w)) is None and backend.calls==['terminate']
    finally:j.close()

def test_changed_guard_after_durable_reservation_no_call(tmp_path):
    local,s,r,e,ct=start();j=journal(tmp_path,local);backend=c.InertBackend(['accepted']);w=witness('terminate',r,e,ct)
    try:
        result=c.dispatch(j,'terminate',s,r,e,OUT,lease(e),ct,w,EN,KEY,backend,lambda:(s,e,lease(e,urgent=True),ct,w));assert result=='blocked' and backend.calls==[] and j.load()['records'][0]['phase']=='blocked'
    finally:j.close()

def test_missing_or_untrusted_journal_no_init(tmp_path):
    p=tmp_path/'missing.sqlite3';tmp_path.chmod(0o700)
    with pytest.raises((ValueError,FileNotFoundError)):c.DurableJournal(p,lambda:True,lambda p:True)
    assert not p.exists()
    j=journal(tmp_path,c.initial());path=j.path;j.close()
    with pytest.raises(ValueError):c.DurableJournal(path,lambda:False,lambda p:True)
    with pytest.raises(ValueError):c.DurableJournal(path,lambda:True,lambda p:False)

def test_bad_journal_phase_cannot_skip_stop():
    local,s,r,e,ct=start();q=copy.deepcopy(local);q['records'][0]['phase']='start_ready';assert not c.valid(q)

def test_actual_native_adapter_inert_terminate_timeout_no_force(monkeypatch):
    backend=object.__new__(c.NativeWindows);backend.wsl='C:/Windows/System32/wsl.exe';backend.inflight=None;backend._gate=lambda *a:True
    calls=[]
    class Fake:
        def wait(self,timeout):raise subprocess.TimeoutExpired('wsl',timeout)
    def pop(args,**kw):calls.append(args);return Fake()
    monkeypatch.setattr(c.subprocess,'Popen',pop)
    assert backend._execute_bounded('terminate',None,{'step':'terminate'},lambda:True)=='uncertain';assert backend.inflight is not None and calls==[['C:/Windows/System32/wsl.exe','--terminate','Ubuntu-24.04']]

@pytest.mark.parametrize('step,state,retired',[('stop_service',4,False),('start_service',1,True)])
def test_actual_native_scm_adapter_inert_exact_control(monkeypatch,step,state,retired):
    local,s,r,e,ct=start();ct=ctx(e,state,old_retired=retired);n=ct.native
    backend=object.__new__(c.NativeWindows);backend.en=EN;backend.inflight=None;backend.old_stamp=OLD;backend.old_handle='old';backend.now=lambda:e.monotonic_ms;backend._gate=lambda *a:True;backend.read=lambda *a:n;backend._same_native=lambda a,b:True;backend._open=lambda access:('scm','svc');backend._query=lambda svc:types.SimpleNamespace(state=state,controls=1,pid=123 if state==4 else 0);backend.k=types.SimpleNamespace(WaitForSingleObject=lambda h,t:0 if retired else 258,GetProcessId=lambda h:123);backend.c=types.SimpleNamespace(create_string_buffer=lambda n:bytearray(n));calls=[]
    backend.a=types.SimpleNamespace(ControlService=lambda svc,code,b:calls.append(('stop',svc,code)) or True,StartServiceW=lambda svc,n,args:calls.append(('start',svc,n,args)) or True,CloseServiceHandle=lambda h:None)
    assert backend._execute_bounded(step,ct,{'step':step,'expires_mono_ms':e.monotonic_ms+5000,'old_process_stamp':OLD},lambda:True)=='accepted'
    assert calls==([('stop','svc',1)] if step=='stop_service' else [('start','svc',0,None)])


def test_actual_measured_timeout_and_pending_semantics():
    from pathlib import Path
    import json
    d=json.loads(Path(__file__).with_name('measured_wsl_pending_publicsafe.json').read_text())
    assert d['terminate']['outcome']=='timeout' and d['terminate']['subsequent_distro_running'] is None
    assert d['stop']['command_exit']==0 and d['stop']['all_readback_state_code']==3 and len(d['stop']['stop_readback_offsets_ms'])==10 and d['stop']['stop_readback_offsets_ms'][-1]==42163
    assert d['stop']['no_start'] and d['stop']['no_force']
    # Measured prior terminate had no positive subsequent distro observation;
    # never promote its timeout to a compound continuation. The separate
    # STOP_PENDING checkpoint snapshot is actual, subsequent +5s is synthetic.
    local,p,s,r,e,ct=consumed();local=c.command_result(local,p,ct,'uncertain');assert local['records'][0]['phase']=='uncertain'
    actual=d['separate_native_checkpoint'];q=g.compound_pending('stop_service',EPOCH,1000,1)
    q=g.compound_pending_step(q,g.ServiceObservation(EPOCH,2,2000,WALL+2000,actual['state_code'],actual['checkpoint'],actual['wait_hint_ms'],actual['win32_exit'],actual['service_exit'],True));assert q.phase=='waiting'
    q=g.compound_pending_step(q,g.ServiceObservation(EPOCH,3,7000,WALL+7000,3,0,0,0,0,True));assert q.phase=='stalled'
    assert g.compound_pending_step(q,g.ServiceObservation(EPOCH,4,50000,WALL+50000,1,0,0,0,0,True)).phase=='stalled'


def test_actual_native_scm_adapter_inert_timeout_no_retry(monkeypatch):
    local,s,r,e,ct=start();n=ct.native
    backend=object.__new__(c.NativeWindows);backend.en=EN;backend.inflight=None;backend.old_stamp=OLD;backend.old_handle='old';backend.now=lambda:e.monotonic_ms;backend._gate=lambda *a:True;backend.read=lambda *a:n;backend._same_native=lambda a,b:True;backend._open=lambda access:('scm','svc');backend._query=lambda svc:types.SimpleNamespace(state=4,controls=1,pid=123);backend.k=types.SimpleNamespace(WaitForSingleObject=lambda h,t:258,GetProcessId=lambda h:123);backend.c=types.SimpleNamespace(create_string_buffer=lambda n:bytearray(n));calls=[];release=threading.Event()
    def stopped(svc,code,b):calls.append(code);release.wait(.5);return True
    backend.a=types.SimpleNamespace(ControlService=stopped,StartServiceW=lambda *a:(_ for _ in ()).throw(AssertionError('unexpected start')),CloseServiceHandle=lambda h:None)
    monkeypatch.setattr(c,'SCM_CALL_TIMEOUT',.02)
    try:
        assert backend._execute_bounded('stop_service',ct,{'step':'stop_service','expires_mono_ms':e.monotonic_ms+5000,'old_process_stamp':OLD},lambda:True)=='uncertain'
        assert backend.inflight is not None and calls==[1]
        # Actual _gate would refuse while any exact owned command remains
        # unconfirmed. Verify that predicate without running native calls.
        assert c.NativeWindows._gate(backend,ct,{'old_process_stamp':OLD,'expires_mono_ms':e.monotonic_ms+5000},lambda:True) is False
    finally:release.set();backend.inflight.join(1)


def test_same_outer_reservation_cannot_be_double_counted_by_new_incident_label():
    s,r,e=outer_reservation();ct=ctx(e);local,ok=c.prepare(c.initial(),'terminate',s,r,e,OUT,lease(e),ct,witness('terminate',r,e,ct),EN,KEY);assert ok
    fake=replace(ct,incident_fingerprint=H('9'));q,ok=c.prepare(local,'terminate',s,r,e,OUT,lease(e),fake,witness('terminate',r,e,fake),EN,KEY);assert not ok and q==local
    q=copy.deepcopy(local);dup=copy.deepcopy(q['records'][0]);dup['incident_fingerprint']=H('9');q['records'].append(dup);assert not c.valid(q)


def test_negative_only_expiry_when_guardian_unavailable():
    local,p,s,r,e,ct=consumed();q=c.expire_without_authority(local,ct.host_fingerprint,ct.incident_fingerprint,EPOCH,e.monotonic_ms+45000);assert q['records'][0]['phase']=='uncertain' and q['records'][0]['outcome']=='stalled'
    q=c.expire_without_authority(local,ct.host_fingerprint,ct.incident_fingerprint,'9'*32,1);assert q['records'][0]['phase']=='uncertain'


def test_native_readonly_preflight_timeout_latches_no_command():
    backend=object.__new__(c.NativeWindows);backend.inflight=None;release=threading.Event();backend.read=lambda *a:release.wait(.5)
    try:
        assert backend.read_bounded(EPOCH,1,.01) is None and backend.inflight is not None
        assert backend.read_bounded(EPOCH,2,.01) is None
    finally:release.set();backend.inflight.join(1)


def test_native_public_dispatch_rejects_bare_boolean_guard():
    b=object.__new__(c.NativeWindows);b.en=EN
    b._execute_bounded=lambda *a:(_ for _ in ()).throw(AssertionError("no native call"))
    assert b.execute('terminate',None,{'step':'terminate'},lambda:True)=='blocked'


def test_native_stop_worker_denies_changed_pid_same_service_name():
    local,s,r,e,ct=start();n=ct.native
    backend=object.__new__(c.NativeWindows);backend.en=EN;backend.inflight=None;backend.old_stamp=OLD;backend.old_handle='old';backend.now=lambda:e.monotonic_ms;backend._gate=lambda *a:True;backend.read=lambda *a:n;backend._same_native=lambda a,b:True;backend._open=lambda access:('scm','svc');backend._query=lambda svc:types.SimpleNamespace(state=4,controls=1,pid=124);backend.k=types.SimpleNamespace(WaitForSingleObject=lambda h,t:258,GetProcessId=lambda h:123);backend.c=types.SimpleNamespace(create_string_buffer=lambda n:bytearray(n));backend.a=types.SimpleNamespace(ControlService=lambda *a:(_ for _ in ()).throw(AssertionError('wrong PID stop')),CloseServiceHandle=lambda h:None)
    assert backend._execute_bounded('stop_service',ct,{'step':'stop_service','expires_mono_ms':e.monotonic_ms+5000,'old_process_stamp':OLD},lambda:True)=='blocked'
