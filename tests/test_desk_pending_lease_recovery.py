"""Actual broker persistence + native opener policy replay; never invoke real WSL/Windows."""
import json
from types import SimpleNamespace as N
import pytest
from scripts.desk_web import broker as B
from scripts.desk_web import window_open as W
from test_desk_window_policy import (EXE,PROFILE,URI,NOW,BIRTH,OLD,NEW,Fake,lease,request,fake_context,argv)

ACK={**lease(OLD),'acknowledged':True}
POISON={**ACK,'confirmed':False}
class Vacant(Fake):
    def __init__(self):
        super().__init__();self.ids={};self.visible={};self.vacant=True;self.vacancy_calls=0
    def recovery_profile_vacant(self,prior,exe,profile):
        self.vacancy_calls+=1
        assert prior.get('acknowledged') is True and exe==EXE and profile==PROFILE
        return self.vacant

def test_exact_legacy_trap_proven_absence_and_immediate_native_recheck():
    api=Vacant()
    assert W.inspect(request(POISON,intent='recover'),api,NOW)=={'action':'launch','recovery':True}
    assert api.vacancy_calls==1 and not api.calls
    out=W.launch(request(uri=URI,recover_lease=POISON,reuse=None,intent='recover'),api,NOW)
    assert out['action']=='launched' and out['lease']['pid']==43 and out['lease']['epoch']==NEW
    assert api.vacancy_calls==2 and api.calls[0]==('spawn',)
    # Profile became occupied between prepare and native launch.
    api=Vacant();assert W.inspect(request(POISON,intent='recover'),api,NOW)['recovery'];api.vacant=False
    assert W.launch(request(uri=URI,recover_lease=POISON,reuse=None),api,NOW)=={'action':'recovery-unverified'}
    assert not api.calls

@pytest.mark.parametrize('poison',[
    {**POISON,'acknowledged':False},{**POISON,'launched':NOW-29},
    {**POISON,'launched':NOW+1},{**POISON,'pid':0,'creation':0},
    {**POISON,'extra':True},{**POISON,'profile':PROFILE+'2'}])
def test_no_prior_auth_or_age_or_exact_scope_no_vacancy_query(poison):
    api=Vacant();assert W.inspect(request(poison,intent='recover'),api,NOW)['action']=='untracked'
    assert api.vacancy_calls==0 and not api.calls

def test_old_pid_reused_or_unknown_or_other_profile_active_blocks():
    api=Vacant();api.ids[42]=(BIRTH+1,EXE)
    assert W.inspect(request(POISON,intent='recover'),api,NOW)['action']=='untracked'
    assert api.vacancy_calls==0 and not api.calls
    api=Vacant();api.vacant=False
    assert W.inspect(request(POISON,intent='recover'),api,NOW)['action']=='untracked'
    assert api.vacancy_calls==1 and not api.calls
    api=Vacant()
    def unknown(_):raise OSError('native identity unavailable')
    api.identity=unknown
    with pytest.raises(OSError):W.inspect(request(POISON,intent='recover'),api,NOW)
    assert not api.calls

def test_broker_actual_reservation_old_confirmation_preserved_after_ambiguous():
    # Fake native API is separate from real file IO; all actual atomic broker
    # receipts are checked by tmp fixture.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)
        # Native current process actual acknowledged old receipt after close.
        pending=dict(marker=W.MARKER,pid=0,creation=0,exe=EXE,profile=PROFILE,epoch=NEW,launched=NOW-50,confirmed=False,
                     pending=dict(attempt='a'*32,prior=ACK))
        B.save_window_lease(path,pending,EXE,PROFILE)
        assert B.load_window_lease(path,EXE,PROFILE)==pending
        assert B.load_window_lease(path,EXE,PROFILE)['pending']['prior']==ACK
        assert W.inspect(request(pending,intent='recover'),Vacant(),NOW)=={'action':'launch','recovery':True}

def test_actual_broker_pending_then_retry_then_actual_positive_receipt(tmp_path,monkeypatch):
    s,_=fake_context(tmp_path,monkeypatch)
    clock=[NOW];monkeypatch.setattr(B.time,'time',lambda:clock[0])
    B.save_window_lease(tmp_path,ACK,EXE,PROFILE)
    api=Fake()
    def helper(req):
        if req['action']=='prepare':return W.inspect(req,api,clock[0])
        pending=B.load_window_lease(tmp_path,EXE,PROFILE)
        assert pending['pid']==0 and pending['creation']==0 and not pending['confirmed']
        assert pending['pending']['prior']==ACK and pending['epoch']==NEW
        # The exact prior process exited, as in incident. Ambiguous no receipt.
        api.ids={};api.visible={}
        return {'action':'launched','lease':None}
    monkeypatch.setattr(B,'run_window_helper',helper)
    assert B.launch_windows(s)=={'action':'launched','lease':None}
    p=B.load_window_lease(tmp_path,EXE,PROFILE)
    assert p['pending']['prior']['confirmed'] is True and p['pending']['prior']['acknowledged'] is True
    assert p['pending']['prior']==ACK
    clock[0]+=31
    api=Vacant()
    def recovered(req):
        if req['action']=='prepare':return W.inspect(req,api,clock[0])
        assert req['recover_lease']==p and req['reuse'] is None
        current=B.load_window_lease(tmp_path,EXE,PROFILE)
        assert current['pending']['prior']==ACK and current['pending']['attempt']!=p['pending']['attempt']
        return W.launch(req,api,clock[0])
    monkeypatch.setattr(B,'run_window_helper',recovered)
    out=B.launch_windows(s)
    got=B.load_window_lease(tmp_path,EXE,PROFILE)
    assert got==out['lease'] and got['confirmed'] and got['epoch']==NEW and got['pid']==43
    assert api.vacancy_calls==2

def test_native_tracked_but_unconfirmed_keeps_prior_until_actual_follow_or_title(tmp_path,monkeypatch):
    s,_=fake_context(tmp_path,monkeypatch)
    clock=[NOW];monkeypatch.setattr(B.time,'time',lambda:clock[0])
    B.save_window_lease(tmp_path,POISON,EXE,PROFILE)
    api=Vacant()
    def helper(req):
        if req['action']=='prepare':return W.inspect(req,api,clock[0])
        # Exact identity obtained but no confirmed title/real follow.
        return {'action':'launched','lease':{**lease(NEW),'pid':43,'creation':BIRTH+9,'confirmed':False}}
    monkeypatch.setattr(B,'run_window_helper',helper)
    assert B.launch_windows(s)['action']=='launched'
    current=B.load_window_lease(tmp_path,EXE,PROFILE);assert current['pid']==43
    assert current['pending']['prior']==POISON and W.valid_lease(current,EXE,PROFILE)
    clock[0]+=31;api.ids[43]=(BIRTH+9,EXE);api.argv[43]=argv();api.same_token[43]=True;api.visible[43]=[]
    assert W.inspect(request(current,intent='automatic'),api,clock[0])['action']=='unknown-window'
    api.ids={};assert W.inspect(request(current,intent='recover'),api,clock[0])['recovery']
    # Native previous and current tracked PIDs both need positive absence.
    api.ids[43]=(BIRTH+10,EXE);assert W.inspect(request(current,intent='recover'),api,clock[0])['action']=='untracked'
    api.ids[43]=(BIRTH+9,EXE);api.visible[43]=[(105,'Mishka Engineering')]
    confirmed=W.inspect(request(current,intent='automatic'),api,clock[0])['lease']
    assert confirmed['confirmed'] and 'pending' not in confirmed and confirmed['pid']==43

def test_known_pre_spawn_denial_restores_exact_old_bytes_not_synthesized_confirmed(tmp_path,monkeypatch):
    s,_=fake_context(tmp_path,monkeypatch);monkeypatch.setattr(B.time,'time',lambda:NOW)
    B.save_window_lease(tmp_path,POISON,EXE,PROFILE)
    raw=(tmp_path/'window-lease.json').read_bytes()
    api=Vacant()
    def helper(req):
        if req['action']=='prepare':return W.inspect(req,api,NOW)
        api.vacant=False
        return W.launch(req,api,NOW)
    monkeypatch.setattr(B,'run_window_helper',helper)
    assert B.launch_windows(s)['action']=='recovery-unverified'
    assert (tmp_path/'window-lease.json').read_bytes()==raw and not api.calls

def fact(leaf,args,*,session=1,same=True,birth=10):
    image=EXE if leaf=='msedge.exe' else r'C:\Windows\py.exe' if leaf=='py.exe' else r'C:\Python\python.exe'
    return dict(session=session,same_sid=same,image=image,created=birth,args=args)

def snap(rows,facts,raw='{"profile":"fixture"}'):
    return W.snapshot_vacant(rows,facts,10,1,PROFILE,raw,r'C:\Windows')

def test_bounded_snapshot_census_never_accepts_incomplete_or_profile_helper_or_orphan():
    root={10:('python.exe',9),9:('py.exe',8),20:('msedge.exe',1),21:('msedge.exe',20),30:('python.exe',1)}
    raw=json.dumps({'profile':PROFILE,'exe':EXE,'epoch':NEW,'action':'prepare'})
    facts={9:fact('py.exe',[r'C:\Windows\py.exe','-3','-I','-u','-',raw]),
           20:fact('msedge.exe',[EXE,'--user-data-dir=C:\\Other']),
           21:fact('msedge.exe',[EXE,'--type=renderer'],birth=11),
           30:fact('python.exe',['python.exe','-m','unrelated'],session=0)}
    assert snap(root,facts,raw)
    for pid,value in [
        (20,fact('msedge.exe',argv())),(20,fact('msedge.exe',[EXE,'--user-data-dir',PROFILE])),
        (20,fact('msedge.exe',[EXE,'--app='+URI])),(21,fact('msedge.exe',[EXE,'--type=renderer','--user-data-dir='+PROFILE])),
        (20,None),(21,fact('msedge.exe',None)),(9,fact('py.exe',['py.exe','-','{bad'])),
        (30,fact('python.exe',['python.exe','-',''+raw],session=0)),(20,fact('msedge.exe',[EXE],same=False)),
        (21,fact('msedge.exe',[EXE,'--type=renderer'],birth=1)),
    ]:
        assert not snap(root,{**facts,pid:value},raw)
    assert not snap({**root,21:('msedge.exe',999)},facts,raw)
    assert not snap({**root,40:('python3.13.exe',1)},facts,raw)
    assert not snap(root,{**facts,9:fact('py.exe',['py.exe','-',''+raw+' '])},raw)
    assert snap(root,{**facts,30:fact('python.exe',None,session=0,same=False)},raw)

def test_two_real_method_snapshot_samples_and_session_fences_without_windows():
    # Exercise exact production orchestration on portable explicit native facts.
    a=object.__new__(W.Windows);a.self_sid=b'owner';a.k=N(GetCurrentProcessId=lambda:10);a.session_id=lambda _:1
    a.interactive_session=lambda:True;a.identity=lambda pid:None;a.sleep=lambda _:None
    calls=[]
    a.process_snapshot=lambda: (calls.append('snapshot') or {10:('python.exe',1)})
    a.recovery_process_fact=lambda *_:pytest.fail('no foreign candidate')
    assert a.recovery_profile_vacant(ACK,EXE,PROFILE) and calls==['snapshot','snapshot']
    calls.clear();a.process_snapshot=lambda:(calls.append('snapshot') or ({10:('python.exe',1)} if len(calls)==1 else None))
    assert not a.recovery_profile_vacant(ACK,EXE,PROFILE) and calls==['snapshot','snapshot']
    a.interactive_session=lambda:False;assert not a.recovery_profile_vacant(ACK,EXE,PROFILE)

def test_same_reused_exact_pid_does_not_launder_real_prior_ack():
    api=Fake()
    pending={**lease(NEW),'confirmed':False,'pending':{'attempt':'b'*32,'prior':ACK}}
    assert W.valid_lease(pending,EXE,PROFILE) and W.acknowledged_identity(pending)
    api.visible[42]=[(123,'localized unknown title')]
    out=W.inspect(request(pending,intent='recover',allow_unconfirmed_unknown=True),api,NOW)
    assert out['action']=='unknown-window' and all(c[0]!='close' for c in api.calls)
    api.visible[42]=[(123,'Mishka Engineering')]
    confirmed=W.inspect(request(pending,intent='automatic'),api,NOW)['lease']
    assert confirmed['confirmed'] and confirmed['acknowledged'] and 'pending' not in confirmed

def test_duplicate_lease_fields_invalid_without_native_query(tmp_path):
    p=tmp_path/'window-lease.json'
    body=json.dumps(ACK,separators=(',',':'))
    p.write_text(body[:-1]+',"confirmed":false}')
    with pytest.raises(ValueError):B.load_window_lease(tmp_path,EXE,PROFILE)

def test_actual_native_toolhelp_method_requires_complete_end_not_error_or_duplicate():
    import ctypes as c
    class Row(c.Structure):
        _fields_=[('dwSize',c.c_uint32),('th32ProcessID',c.c_uint32),('th32ParentProcessID',c.c_uint32),('szExeFile',c.c_wchar*40)]
    def replay(rows,end=18,handle=123):
        a=object.__new__(W.Windows);last=[0];seen=[];pos=[0]
        a.c=N(sizeof=c.sizeof,byref=c.byref,c_void_p=c.c_void_p,set_last_error=lambda x:last.__setitem__(0,x),get_last_error=lambda:last[0])
        a.process_entry=Row
        def put(ptr):
            if pos[0]>=len(rows):last[0]=end;return False
            row=ptr._obj;pid,ppid,leaf=rows[pos[0]];pos[0]+=1
            row.th32ProcessID=pid;row.th32ParentProcessID=ppid;row.szExeFile=leaf;return True
        a.k=N(CreateToolhelp32Snapshot=lambda flags,pid:handle,Process32FirstW=lambda h,p:put(p),Process32NextW=lambda h,p:put(p),CloseHandle=lambda h:seen.append(h))
        return a.process_snapshot(),seen
    rows=[(10,9,'python.exe'),(9,8,'py.exe'),(20,1,'msedge.exe')]
    actual,closed=replay(rows);assert actual=={pid:(leaf,ppid) for pid,ppid,leaf in rows} and closed==[123]
    assert replay(rows,end=5)==(None,[123])
    assert replay(rows+[rows[-1]])==(None,[123])
    assert replay([],end=18)==(None,[123])
    assert replay(rows,handle=c.c_void_p(-1).value)==(None,[])

def test_actual_native_helper_mutex_wait_refusal_no_release_of_unowned_handle():
    a=object.__new__(W.Windows);calls=[]
    a.k=N(CreateMutexW=lambda *x:123,WaitForSingleObject=lambda *_:258,CloseHandle=lambda h:calls.append(('close',h)),ReleaseMutex=lambda h:calls.append(('release',h)))
    assert a.acquire_helper() is None and calls==[('close',123)]
    for code in (0,0x80):
        a.k.WaitForSingleObject=lambda *_:code
        h=a.acquire_helper();assert h==123;a.release_helper(h)
    assert calls[-4:]==[('release',123),('close',123),('release',123),('close',123)]
