"""Isolated display ordering and recovery. No Windows task, native desktop or hardware."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import http.client,json,socket,secrets,threading,time
from types import SimpleNamespace as N
import pytest
from scripts.desk_web import broker as B,window_open as W
from scripts.stand_desk import Source
from deploy.clinical.desk_windows import WatchChild
from test_desk_window_policy import Fake,lease,request,NOW,TITLE,OLD,NEW,EXE,PROFILE


def test_authenticated_own_endpoint_and_broker_serving_before_browser():
    runtime={'mode':'down','scope':'ours'};requests=[]
    class API(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            requests.append((self.path,self.headers.get('x-stand-token')))
            if self.path!='/stand/telemetry' or self.headers.get('x-stand-token')!='fixture-token':self.send_error(401);return
            if runtime['mode']=='down':self.send_error(503);return
            d=dict(schema=1,checkout_scope=runtime['scope'],sampled_unix=time.time()-(20 if runtime['mode']=='stale' else 0),boot='warming',runtime='degraded',**{k:{} for k in ('pipeline','capture','hid','writer','usb')});raw=json.dumps(d).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    api=ThreadingHTTPServer(('127.0.0.1',0),API);t=threading.Thread(target=api.serve_forever,daemon=True);t.start()
    source=Source(api.server_port,'fixture-token',scope='ours')
    def read():
        d,err=source.read();return dict(data=d,error=err,snapshot_age_s=0,data_age_s=time.time()-d['sampled_unix'] if d else None)
    desk=B.Desk(N(read=read),0)
    # Bound/listening socket without serving handler is not readiness.
    desk_thread=threading.Thread(target=desk.serve_forever,daemon=True)
    try:
        assert not B.endpoint_ready(desk)
        desk_thread.start();assert not B.endpoint_ready(desk)
        runtime['mode']='warming';runtime['scope']='foreign';assert not B.endpoint_ready(desk)
        runtime['scope']='ours';runtime['mode']='stale';assert not B.endpoint_ready(desk)
        runtime['mode']='warming';assert B.endpoint_ready(desk)
        assert all(path=='/stand/telemetry' and token=='fixture-token' for path,token in requests)
        # Never calls the full Clinical /ready route. Preflight must not fake
        # any actual browser document/follow or live-frame delivery.
        assert desk.receipt.status()['page_gets']==desk.receipt.status()['snapshot_gets']==desk.receipt.status()['live_frames']==0
        h=http.client.HTTPConnection('127.0.0.1',desk.server_port,timeout=2);h.request('GET','/launch-readiness');res=h.getresponse();assert res.status==401;res.read();h.close()
        h=http.client.HTTPConnection('127.0.0.1',desk.server_port,timeout=2);h.request('GET','/launch-readiness',headers={'Cookie':'desk_session='+desk.key,'Sec-Fetch-Site':'cross-site'});res=h.getresponse();assert res.status==403;res.read();h.close()
    finally:
        if desk_thread.is_alive():desk.shutdown();desk_thread.join(3)
        desk.server_close();api.shutdown();api.server_close();t.join(3)


def receipt(*,follow=0,page=0,age=-1,hidden=False,bootstrap=False):
    return dict(page_gets=page,snapshot_follow_gets=follow,snapshot_age_s=age,snapshot_client_state_seen=follow>0 or bootstrap,snapshot_client_hidden=hidden,snapshot_client_bootstrap=bootstrap)


def test_policy_no_early_launch_bounded_recovery_and_fresh_browser_heartbeat():
    p=B.DisplayRecovery();zero=receipt()
    assert p.choose(0,zero,False) is None and p.due==2
    assert p.choose(1,zero,True) is None
    assert p.choose(2,zero,True)=='automatic';p.attempted(2,zero,'launched')
    assert p.choose(21,zero,True) is None and p.choose(22,zero,True)=='recover'
    p.attempted(22,zero,'launched')
    # Browser bootstrap alone, old counts, or missing new authenticated page
    # cannot prove a successful navigation. Follow while offline does prove JS.
    assert not p.browser_alive(receipt(page=1,bootstrap=True,age=0))
    ok=receipt(page=1,follow=1,age=.2)
    assert p.browser_alive(ok) and p.choose(23,ok,False) is None # useful diagnostic offline/slow feed
    assert p.choose(24,receipt(page=1,follow=1,age=2,hidden=True),True) is None
    assert p.choose(60,receipt(page=1,follow=1,age=40,hidden=True),True) is None # no focus steal while explicitly hidden
    assert p.choose(60,receipt(page=1,follow=1,age=40),True)=='recover'
    p.attempted(60,receipt(page=1,follow=1,age=40),'launched')
    assert not p.browser_alive(receipt(page=1,follow=1,age=0))
    assert p.browser_alive(receipt(page=2,follow=2,age=0))


def test_explicit_intent_respects_freshness_and_backoff():
    p=B.DisplayRecovery();zero=receipt()
    assert p.choose(0,zero,False,True) is None
    assert not p.needs_probe(1,zero,True)
    assert p.choose(2,zero,True,True)=='explicit'


def test_automatic_control_same_scope_never_calls_explicit_focus():
    if not hasattr(socket,'SO_PASSCRED'):pytest.skip('WSL kernel credentials')
    addr='\0mishka-auto-test-'+secrets.token_hex(16)
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as control:
        control.bind(addr);control.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1);control.settimeout(3)
        calls=[];t=threading.Thread(target=B.control_once,args=(control,B.Receipt(),lambda:calls.append('explicit')),kwargs={'ensure':lambda:calls.append('automatic') or True});t.start()
        assert B.request_action('ensure',B.ROOT_SCOPE,addr);t.join(3);assert calls==['automatic']


class NativeFake(Fake):
    def __init__(self):super().__init__();self.bootstrap_absent=True
    def close_local(self,h,pid,creation,exe,profile):
        if not self.scope(pid,creation,exe,profile) or len(self.visible[pid])!=1 or not W.recoverable_title(self.visible[pid][0][1]):return False
        self.calls.append(('exact-close',h));self.visible[pid]=[];return True
    def close_unconfirmed_local(self,h,pid,creation,exe,profile):
        if not self.bootstrap_absent or not self.scope(pid,creation,exe,profile) or len(self.visible[pid])!=1:return False
        self.calls.append(('expired-own-close',h));self.visible[pid]=[];return True


def test_automatic_existing_page_no_focus_and_known_error_exact_close():
    a=NativeFake();out=W.inspect(request(lease(),intent='automatic'),a,NOW)
    assert out['action']=='present' and not any(x[0] in ('restore','close','exact-close','spawn') for x in a.calls)
    a=NativeFake();a.visible[42]=[(101,'127.0.0.1 - Microsoft Edge')]
    out=W.inspect(request(lease(),intent='recover'),a,NOW);assert out['action']=='launch' and ('exact-close',101) in a.calls
    assert not any(x[0] in ('restore','spawn') for x in a.calls)


def test_single_unconfirmed_unknown_window_only_zero_deliveries_expired_bootstrap():
    stale={**lease(OLD),'confirmed':False}
    for confirmed,allow,multiple,absent,scope,age in [(True,True,False,True,True,100),(False,False,False,True,True,100),(False,True,True,True,True,100),(False,True,False,False,True,100),(False,True,False,True,False,100),(False,True,False,True,True,10)]:
        a=NativeFake();a.visible[42]=[(101,'localized unknown')]+([(102,'other')] if multiple else []);a.bootstrap_absent=absent;a.same_token[42]=scope
        decision=W.inspect(request({**stale,'confirmed':confirmed,'launched':NOW-age},intent='recover',allow_unconfirmed_unknown=allow),a,NOW)
        assert decision['action']!='launch' and not any(x[0]=='expired-own-close' for x in a.calls)
    a=NativeFake();a.visible[42]=[(101,'localized unknown')]
    out=W.inspect(request(stale,intent='recover',allow_unconfirmed_unknown=True),a,NOW)
    assert out['action']=='launch' and ('expired-own-close',101) in a.calls and not any(x[0] in ('restore','spawn') for x in a.calls)
    # Previously confirmed or foreign unknown remains rejected even with recovery intent.
    a=NativeFake();a.visible[42]=[(101,'foreign')];assert W.inspect(request(lease(OLD),intent='recover',allow_unconfirmed_unknown=True),a,NOW)['action']=='unknown-window'


def test_watch_one_owned_hidden_child_exit_retry_and_boot_absent():
    w=WatchChild();children=[];probes=[]
    class Child:
        status=None
        def poll(self):return self.status
    class Probe(Child):
        def result(self,status):
            assert status==0
            return dict(v=1,broker='singleton_absent',browser='unknown',follow_age_s=None,live_age_s=None)
    def spawn():children.append(Child());return children[-1]
    def probe():probes.append(Probe());return probes[-1]
    def tick(r,t):return w.tick(r,t,spawn,probe)
    assert not tick(None,0) and not children and not probes
    assert not tick(True,1) and len(probes)==1 and not children
    probes[0].status=0
    assert tick(True,2) and len(children)==1
    assert not tick(True,7) and len(children)==1 and len(probes)==2
    probes[1].status=0
    assert not tick(True,8) and len(children)==1 # live wrapper + vacancy cannot retry
    children[0].status=1
    assert not tick(True,11) and len(probes)==3
    probes[2].status=0
    assert not tick(True,12) and tick(True,13) and len(children)==2
    assert not tick(False,14) and len(children)==2 and len(probes)==3
    children[1].status=0
    assert not tick(False,15) and len(children)==2 and len(probes)==3


def test_exact_native_transport_same_broker_epoch_no_data():
    with B.Desk(N(read=lambda:pytest.fail('unauthenticated transport must not read feed')),0) as desk:
        t=threading.Thread(target=desk.serve_forever,daemon=True);t.start()
        try:
            assert W.transport_ready(desk.window_epoch,desk.server_port)
            assert not W.transport_ready('0'*32 if desk.window_epoch!='0'*32 else '1'*32,desk.server_port)
            assert not W.transport_ready('not-epoch',desk.server_port)
            assert desk.receipt.status()['page_gets']==desk.receipt.status()['snapshot_gets']==0
        finally:desk.shutdown();t.join(3)


def test_cross_session_or_noninteractive_never_infer_empty_or_spawn():
    a=NativeFake();a.session_scope=lambda pid:False
    out=W.inspect(request(lease(),intent='automatic'),a,NOW);assert out['action']=='unverified-session' and not a.calls
    a=NativeFake();a.interactive_session=lambda:False
    out=W.launch(request(lease(),uri='file:///C:/Users/Me/AppData/Local/MishkaServerDesk/launch/open-12345678.html'),a,NOW)
    assert out['action']=='unverified-session' and not a.calls


def test_native_console_session_and_input_desktop_must_be_same(monkeypatch):
    # Synthetic Win32 readback through exact class policy, no native call.
    a=object.__new__(W.Windows);state={'own':1,'active':1,'target':1,'desktop':'Default','input':'Default','station':'WinSta0'};closed=[]
    a.session_id=lambda pid:state['own'] if pid==1 else state['target']
    a.k=N(GetCurrentProcessId=lambda:1,WTSGetActiveConsoleSessionId=lambda:state['active'],GetCurrentThreadId=lambda:9)
    a.u=N(GetProcessWindowStation=lambda:10,GetThreadDesktop=lambda t:11,OpenInputDesktop=lambda *v:12,CloseDesktop=lambda x:closed.append(x))
    a.object_name=lambda h:{10:state['station'],11:state['desktop'],12:state['input']}[h]
    assert a.session_scope(42) and closed==[12]
    state['target']=2;assert not a.session_scope(42)
    state['target']=1;state['own']=0;assert not a.session_scope(42)
    state['own']=1;state['input']='Winlogon';assert not a.session_scope(42)
    state['input']='Default';state['station']='Other';assert not a.session_scope(42)


def test_prior_acknowledged_unknown_denied_and_actual_follow_marks_only_current_lease(tmp_path,monkeypatch):
    old={**lease(OLD),'confirmed':False,'acknowledged':True};a=NativeFake();a.visible[42]=[(101,'unknown page')]
    assert W.inspect(request(old,intent='recover',allow_unconfirmed_unknown=True),a,NOW)['action']=='unknown-window' and not any(x[0]=='expired-own-close' for x in a.calls)
    profile=tmp_path/'Browser';dest=tmp_path/'launch';monkeypatch.setattr(B,'window_context',lambda:(tmp_path,dest,profile,EXE,PROFILE))
    class Receipt:
        def status(self):return receipt(page=1,follow=1,age=.1)
    srv=N(receipt=Receipt(),window_lock=threading.Lock(),window_epoch=NEW)
    unconfirmed={**lease(),'confirmed':False};B.save_window_lease(tmp_path,unconfirmed,EXE,PROFILE)
    a=NativeFake();monkeypatch.setattr(B,'run_window_helper',lambda req:W.inspect(req,a,NOW))
    assert B.persist_browser_ack(srv);assert B.load_window_lease(tmp_path,EXE,PROFILE)=={**unconfirmed,'acknowledged':True,'confirmed':True}
    assert a.calls==[('windows',42)] # read-only title proof, no focus/close/spawn
    B.save_window_lease(tmp_path,{**unconfirmed,'epoch':OLD},EXE,PROFILE)
    assert not B.persist_browser_ack(srv) and 'acknowledged' not in B.load_window_lease(tmp_path,EXE,PROFILE)


def test_pre_spawn_native_transport_denial_does_not_poison_reservation(tmp_path,monkeypatch):
    profile=tmp_path/'Browser';dest=tmp_path/'launch';monkeypatch.setattr(B,'window_context',lambda:(tmp_path,dest,profile,EXE,PROFILE))
    monkeypatch.setattr(B.subprocess,'check_output',lambda *a,**k:PROFILE.rsplit('\\',1)[0]+r'\launch\open-12345678.html')
    class Timer:
        daemon=True
        def __init__(self,*a):pass
        def start(self):pass
    monkeypatch.setattr(B.threading,'Timer',Timer)
    srv=N(window_lock=threading.Lock(),window_epoch=NEW,server_port=18136,grant=lambda:'fixture-ticket')
    def helper(req):
        if req['action']=='prepare':return {'action':'launch'}
        pending=B.load_window_lease(tmp_path,EXE,PROFILE);assert pending['pid']==0 and not pending['confirmed']
        return {'action':'transport-unavailable'}
    monkeypatch.setattr(B,'run_window_helper',helper)
    assert B.launch_windows(srv)['action']=='transport-unavailable' and B.load_window_lease(tmp_path,EXE,PROFILE) is None
    assert B.launch_windows(srv)['action']=='transport-unavailable' and B.load_window_lease(tmp_path,EXE,PROFILE) is None
