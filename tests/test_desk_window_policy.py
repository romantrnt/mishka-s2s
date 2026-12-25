"""Portable native opener policy tests; never call a real browser or stand."""
import json
import threading
from types import SimpleNamespace as N
import pytest
from scripts.desk_web import window_open as m
from scripts.desk_web import broker as b

EXE=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
LOCAL=r"C:\Users\Me\AppData\Local"
PROFILE=LOCAL+r"\MishkaServerDesk\Browser"
URI="file:///C:/Users/Me/AppData/Local/MishkaServerDesk/launch/open-12345678.html"
NOW=1800000100
BIRTH=round((NOW-100+11644473600)*10000000)
OLD="prior-epoch";NEW="new-epoch"
TITLE="Mishka · Engineering"

def argv(profile=PROFILE,uri=URI):
    return [EXE,"--user-data-dir="+profile,"--app="+uri,"--start-fullscreen","--no-first-run"]

def lease(epoch=NEW,**extra):
    return dict(marker=m.MARKER,pid=42,creation=BIRTH,exe=EXE,profile=PROFILE,epoch=epoch,launched=NOW-100,confirmed=True,**extra)

def request(current=None,epoch=NEW,**extra):
    return dict(exe=EXE,profile=PROFILE,epoch=epoch,lease=current,**extra)

class Fake:
    def __init__(self):
        self.ids={42:(BIRTH,EXE)}
        self.argv={42:argv()}
        self.same_token={42:True}
        self.visible={42:[(101,TITLE)]}
        self.calls=[]
        self.refuse=False
        self.hide_after_close=True
    def identity(self,pid):
        return self.ids.get(pid)
    def scope(self,pid,creation,exe,profile):
        return self.ids.get(pid)==(creation,exe) and self.same_token.get(pid) and m.matches_app_arguments(self.argv.get(pid),exe,profile)
    def windows(self,pid,creation,exe,profile):
        assert self.scope(pid,creation,exe,profile), "Never probe a window with unverified live scope"
        self.calls.append(("windows",pid))
        return list(self.visible.get(pid,[]))
    def verify_window(self,h,pid,creation,exe,profile):
        return self.scope(pid,creation,exe,profile) and any(x==h and m.observer_title(t) for x,t in self.visible.get(pid,[]))
    def restore(self,h,pid,creation,exe,profile):
        assert self.verify_window(h,pid,creation,exe,profile)
        self.calls.append(("restore",h));return not self.refuse
    def close(self,h,pid,creation,exe,profile):
        assert self.verify_window(h,pid,creation,exe,profile)
        self.calls.append(("close",h))
        if self.refuse:return False
        if self.hide_after_close:self.visible[pid]=[(x,t) for x,t in self.visible[pid] if x!=h]
        return True
    def wait_closed(self,pid,handles):
        return not any(x in handles for x,_ in self.visible.get(pid,[]))
    def spawn(self,exe,profile,uri):
        self.calls.append(("spawn",))
        self.ids[43]=(BIRTH+100000,exe);self.argv[43]=argv(profile,uri);self.same_token[43]=True
        self.visible[43]=[(102,TITLE)];return 43
    def sleep(self,seconds):pass

def test_scope_and_private_file_arguments():
    assert m.valid_scope(EXE,PROFILE,LOCAL)
    assert not m.valid_scope(EXE,PROFILE,LOCAL+r"\Other")
    assert not m.valid_scope(r"C:\Users\Me\msedge.exe",PROFILE,LOCAL)
    assert m.matches_app_arguments(argv(),EXE,PROFILE)
    for args in (argv(profile=r"C:\normal"),argv(uri="https://example.test/"),[EXE,*argv()[1:],"--type=renderer"],argv()+["--app="+URI],argv()+["--user-data-dir="+PROFILE],argv(uri=URI+"?x=1")):
        assert not m.matches_app_arguments(args,EXE,PROFILE)

def test_title_only_exact_known_monitor_and_browser_suffix():
    assert m.observer_title(TITLE)
    assert m.observer_title(TITLE+" - Microsoft Edge")
    assert not m.observer_title(TITLE+" - unrelated - Microsoft Edge")
    assert not m.observer_title("Other")

def test_actual_served_title_recovers_pending_same_epoch_without_opening_another_window():
    # The owned native lease must recognize the exact title actually served by
    # the current UI, while retaining every native owner check and exact suffix.
    from pathlib import Path
    from html.parser import HTMLParser
    class PageTitle(HTMLParser):
        def __init__(self): super().__init__();self.in_title=False;self.parts=[]
        def handle_starttag(self,tag,attrs): self.in_title=tag=='title' or self.in_title
        def handle_endtag(self,tag):
            if tag=='title':self.in_title=False
        def handle_data(self,data):
            if self.in_title:self.parts.append(data)
    title=PageTitle();title.feed((Path(__file__).resolve().parents[1]/'scripts/desk_web/index.html').read_text(encoding='utf-8'));actual=''.join(title.parts)
    assert actual=='Mishka Engineering'
    assert m.observer_title(actual) and m.observer_title(actual+" - Microsoft Edge") and m.observer_title(actual+" - Google Chrome")
    assert not m.observer_title(actual+" unrelated") and not m.observer_title(actual+" - unrelated - Microsoft Edge")
    api=Fake();api.visible[42]=[(101,actual)];pending={**lease(),"confirmed":False}
    out=m.inspect(request(pending),api,NOW)
    assert out["action"]=="restored" and out["focused"] and out["lease"]["confirmed"]
    assert api.calls==[("windows",42),("restore",101)]
    unknown=Fake();unknown.same_token[42]=False;unknown.visible[42]=[(101,actual)]
    assert m.inspect(request(pending),unknown,NOW)["action"]=="unverified-scope" and not unknown.calls

def test_same_epoch_restores_exact_window_only_and_does_not_spawn():
    api=Fake()
    out=m.inspect(request(lease()),api,NOW)
    assert out["action"]=="restored" and out["focused"] and out["lease"]["confirmed"]
    assert api.calls==[("windows",42),("restore",101)]

def test_foreground_policy_refusal_is_not_duplicate_launch():
    api=Fake();api.refuse=True
    out=m.inspect(request(lease()),api,NOW)
    assert out["action"]=="restored" and not out["focused"]
    assert all(c[0]!="spawn" for c in api.calls)

def test_new_broker_epoch_closes_only_own_then_reauthorizes():
    api=Fake()
    out=m.inspect(request(lease(OLD)),api,NOW)
    assert out["action"]=="launch" and out["reuse"]["epoch"]==OLD
    assert ("close",101) in api.calls
    final=m.launch(request(epoch=NEW,uri=URI,reuse=out["reuse"]),api,NOW)
    assert final["action"]=="launched" and final["lease"]["epoch"]==NEW
    assert final["lease"]["pid"]==43 and final["lease"]["confirmed"]

def test_stale_epoch_does_not_close_unknown_window_even_in_same_pid():
    api=Fake();api.visible[42].append((103,"Another window"))
    assert m.inspect(request(lease(OLD)),api,NOW)["action"]=="unknown-window"
    assert api.calls==[("windows",42)]

def test_close_refusal_or_pending_blocks_reauthorization():
    api=Fake();api.refuse=True
    assert m.inspect(request(lease(OLD)),api,NOW)["action"]=="close-refused"
    api=Fake();api.hide_after_close=False
    assert m.inspect(request(lease(OLD)),api,NOW)["action"]=="close-pending"

def test_pid_reuse_or_absence_does_not_touch_unrelated_window():
    api=Fake();api.ids[42]=(BIRTH+1,EXE)
    assert m.inspect(request(lease()),api,NOW)["action"]=="launch"
    assert not api.calls
    api=Fake();api.ids={}
    assert m.inspect(request(lease()),api,NOW)["action"]=="launch"
    assert not api.calls

def test_live_process_wrong_args_or_token_never_probes_window():
    api=Fake();api.argv[42]=argv(profile=r"C:\Other")
    assert m.inspect(request(lease()),api,NOW)["action"]=="unverified-scope"
    assert not api.calls
    api=Fake();api.same_token[42]=False
    assert m.inspect(request(lease()),api,NOW)["action"]=="unverified-scope"
    assert not api.calls

def test_inaccessible_identity_is_not_treated_as_dead_process():
    api=Fake()
    def denied(pid):raise OSError("denied")
    api.identity=denied
    with pytest.raises(OSError):m.inspect(request(lease()),api,NOW)
    assert not api.calls

def test_live_scope_changed_between_prepare_and_launch_refuses_new_window():
    api=Fake();api.argv[42]=argv(uri="https://example.test")
    assert m.launch(request(uri=URI,reuse=lease(OLD)),api,NOW)["action"]=="unverified-scope"
    assert not api.calls
    api=Fake()
    assert m.launch(request(uri=URI,reuse=lease(OLD)),api,NOW)["action"]=="unknown-window"
    assert api.calls==[("windows",42)]

def test_unknown_launch_marker_and_initial_title_pending():
    api=Fake()
    p={**lease(),"pid":0,"creation":0,"confirmed":False}
    assert m.inspect(request(p),api,NOW)["action"]=="untracked"
    assert not api.calls
    api.visible[42]=[]
    p={**lease(),"launched":NOW-1,"confirmed":False}
    assert m.inspect(request(p),api,NOW)["action"]=="pending"
    p["launched"]=NOW-20
    assert m.inspect(request(p),api,NOW)["action"]=="unknown-window"

def test_confirmed_closed_window_can_reopen():
    api=Fake();api.visible[42]=[]
    assert m.inspect(request(lease()),api,NOW)["action"]=="launch"

def test_adoption_is_one_specific_prelease_exact_scope_without_focus():
    api=Fake()
    req=request(pid=42,creation=BIRTH,hwnd=101,setup_before=NOW-110,setup_after=NOW-90)
    out=m.adopt(req,api,NOW)
    assert out["action"]=="adopted" and out["lease"]["epoch"]=="prelease-adopted"
    assert out["lease"]["confirmed"] and out["lease"]["pid"]==42
    assert not any(c[0] in ('restore','close','spawn') for c in api.calls)
    for changes in (dict(hwnd=999),dict(creation=BIRTH+1),dict(setup_before=NOW-2000),dict(setup_before=NOW-50,setup_after=NOW-40)):
        assert m.adopt({**req,**changes},Fake(),NOW)["action"]=="rejected"
    api.same_token[42]=False
    assert m.adopt(req,api,NOW)["action"]=="rejected"

def fake_context(tmp_path,monkeypatch):
    root=tmp_path;dest=root/'launch';profile=root/'Browser'
    monkeypatch.setattr(b,"window_context",lambda:(root,dest,profile,EXE,PROFILE))
    monkeypatch.setattr(b.subprocess,"check_output",lambda *a,**k:PROFILE.rsplit("\\",1)[0]+r"\launch\open-12345678.html")
    class Timer:
        daemon=True
        def __init__(self,*a):pass
        def start(self):pass
    monkeypatch.setattr(b.threading,"Timer",Timer)
    return N(window_lock=threading.Lock(),window_epoch=NEW,server_port=18136,grant=lambda:"test-only"),profile

def test_broker_cannot_blindly_launch_a_prelease_profile(tmp_path,monkeypatch):
    srv,profile=fake_context(tmp_path,monkeypatch)
    profile.mkdir();(profile/'Local State').write_text('{}')
    monkeypatch.setattr(b,'run_window_helper',lambda req:pytest.fail("untracked profile invoked helper"))
    assert b.launch_windows(srv)=={'action':'untracked'}

def test_broker_reserves_uncertainty_before_native_spawn_and_never_blindly_retries(tmp_path,monkeypatch):
    srv,_=fake_context(tmp_path,monkeypatch)
    def helper(req):
        if req['action']=='prepare':
            if req['lease'] is None:return {'action':'launch'}
            return m.inspect(req,Fake(),NOW)
        assert req['action']=='launch'
        pending=b.load_window_lease(tmp_path,EXE,PROFILE)
        assert pending['pid']==pending['creation']==0 and not pending['confirmed']
        raise OSError("timeout")
    monkeypatch.setattr(b,'run_window_helper',helper)
    with pytest.raises(OSError):b.launch_windows(srv)
    assert b.launch_windows(srv)['action']=='untracked'

def test_broker_reuses_receipt_without_minting_new_ticket(tmp_path,monkeypatch):
    srv,_=fake_context(tmp_path,monkeypatch)
    b.save_window_lease(tmp_path,lease(),EXE,PROFILE)
    monkeypatch.setattr(b,'run_window_helper',lambda req:m.inspect(req,Fake(),NOW))
    srv.grant=lambda:pytest.fail("restoring same broker must not mint a ticket")
    assert b.launch_windows(srv)['action']=='restored'
    assert b.load_window_lease(tmp_path,EXE,PROFILE)['confirmed']

def test_lease_fails_closed_on_corrupt_or_other_profile(tmp_path):
    p=tmp_path/'window-lease.json'
    p.write_text('broken')
    with pytest.raises(ValueError):b.load_window_lease(tmp_path,EXE,PROFILE)
    with pytest.raises(RuntimeError):b.save_window_lease(tmp_path,{**lease(),"profile":"other"},EXE,PROFILE)
    b.save_window_lease(tmp_path,lease(),EXE,PROFILE)
    assert b.load_window_lease(tmp_path,EXE,PROFILE)==lease()

def test_explicit_adoption_refuses_overwrite_or_live_broker(tmp_path,monkeypatch):
    import socket
    srv,_=fake_context(tmp_path,monkeypatch)
    addr='\0mishka-test-adopt-'+str(id(tmp_path))
    monkeypatch.setattr(b,'control_address',lambda:addr)
    monkeypatch.setattr(b,'run_window_helper',lambda req:m.adopt(req,Fake(),NOW))
    # Existing broker guard blocks the operation before any native call.
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as control:
        control.bind(addr)
        with pytest.raises(OSError):b.adopt_windows_window(42,BIRTH,101,NOW-110,NOW-90)
    assert b.adopt_windows_window(42,BIRTH,101,NOW-110,NOW-90)
    with pytest.raises(RuntimeError):b.adopt_windows_window(42,BIRTH,101,NOW-110,NOW-90)

def test_read_only_probe_is_one_verified_visible_known_window():
    req=request(pid=42,creation=BIRTH,setup_before=NOW-110,setup_after=NOW-90)
    api=Fake()
    assert m.probe_adoption(req,api,NOW)=={'action':'identified','hwnd':101}
    assert api.calls==[('windows',42)]
    api.visible[42].append((102,TITLE))
    assert m.probe_adoption(req,api,NOW)=={'action':'rejected'}
    api=Fake();api.same_token[42]=False
    assert m.probe_adoption(req,api,NOW)=={'action':'rejected'} and not api.calls
    api=Fake()
    assert m.probe_adoption({**req,'pid':999},api,NOW)=={'action':'rejected'} and not api.calls

def test_installation_proof_only_adopts_then_persists_exact_verified_pid(tmp_path,monkeypatch):
    req=request()
    file=tmp_path/'prelease-proof.json'
    proof=dict(pid=42,creation=BIRTH,setup_before=NOW-110,setup_after=NOW-90)
    file.write_text(json.dumps(proof))
    api=Fake()
    monkeypatch.setattr(b,'run_window_helper',lambda r: (m.probe_adoption if r['action']=='probe-adoption' else m.adopt)(r,api,NOW))
    adopted=b.prelease_proof(tmp_path,{k:req[k] for k in ('exe','profile','epoch')})
    assert adopted['epoch']=='prelease-adopted' and b.load_window_lease(tmp_path,EXE,PROFILE)==adopted
    assert not file.exists()
    assert not any(c[0] in ('restore','close','spawn') for c in api.calls)

def test_installation_proof_cannot_adopt_noninteractive_or_multiple_windows(tmp_path,monkeypatch):
    file=tmp_path/'prelease-proof.json'
    file.write_text(json.dumps(dict(pid=42,creation=BIRTH,setup_before=NOW-110,setup_after=NOW-90)))
    api=Fake();api.visible[42]=[]
    monkeypatch.setattr(b,'run_window_helper',lambda r: m.probe_adoption(r,api,NOW))
    req={k:request()[k] for k in ('exe','profile','epoch')}
    assert b.prelease_proof(tmp_path,req) is None
    assert file.exists() and not (tmp_path/'window-lease.json').exists()
    api.visible[42]=[(101,TITLE),(102,TITLE)]
    assert b.prelease_proof(tmp_path,req) is None

def test_forged_installation_proof_extra_fields_are_rejected_without_native_query(tmp_path,monkeypatch):
    file=tmp_path/'prelease-proof.json'
    file.write_text(json.dumps(dict(pid=42,creation=BIRTH,setup_before=NOW-110,setup_after=NOW-90,hwnd=101)))
    monkeypatch.setattr(b,'run_window_helper',lambda req:pytest.fail("unexpected native query"))
    with pytest.raises(RuntimeError):b.prelease_proof(tmp_path,{k:request()[k] for k in ('exe','profile','epoch')})

def test_real_normalized_bare_argv0_requires_verified_native_image_birth_and_sid():
    """WSL interop's observed Edge argv[0] is the literal 'msedge.exe'."""
    win=object.__new__(m.Windows)
    win.self_sid=b'verified-owner'
    win.identity_handle=lambda h:(BIRTH,EXE)
    win.token_sid=lambda h:b'verified-owner'
    native_args=argv()
    native_args[0]='msedge.exe'
    win.argv_for_handle=lambda h:native_args
    assert win.scope_handle(1,BIRTH,EXE,PROFILE)
    native_args[0]='MSEDGE.EXE'
    assert win.scope_handle(1,BIRTH,EXE,PROFILE)
    for wrong in ('chrome.exe','msedge','./msedge.exe',r'.\msedge.exe',r'Elsewhere\msedge.exe',r'C:\Other\msedge.exe','msedge.exe:extra'):
        native_args[0]=wrong
        assert not win.scope_handle(1,BIRTH,EXE,PROFILE)
    native_args[0]='msedge.exe'
    assert not win.scope_handle(1,BIRTH+1,EXE,PROFILE)
    win.identity_handle=lambda h:(BIRTH,r'C:\Other\msedge.exe')
    assert not win.scope_handle(1,BIRTH,EXE,PROFILE)
    win.identity_handle=lambda h:(BIRTH,EXE)
    win.token_sid=lambda h:b'different-owner'
    assert not win.scope_handle(1,BIRTH,EXE,PROFILE)

def test_bare_alias_is_not_accepted_without_native_proof_or_for_other_browser():
    edge=argv();edge[0]='msedge.exe'
    assert not m.matches_app_arguments(edge,EXE,PROFILE)
    assert m.matches_app_arguments(edge,EXE,PROFILE,verified_image=True)
    chrome_exe=r'C:\Program Files\Google\Chrome\Application\chrome.exe'
    chrome=[chrome_exe,'--user-data-dir='+PROFILE,'--app='+URI]
    assert m.matches_app_arguments(chrome,chrome_exe,PROFILE)
    chrome[0]='chrome.exe'
    assert m.matches_app_arguments(chrome,chrome_exe,PROFILE,verified_image=True)
    assert not m.matches_app_arguments(chrome,EXE,PROFILE,verified_image=True)
    chrome[0]='msedge.exe'
    assert not m.matches_app_arguments(chrome,chrome_exe,PROFILE,verified_image=True)
    edge[1]='--user-data-dir=C:\\Other'
    assert not m.matches_app_arguments(edge,EXE,PROFILE,verified_image=True)
    edge[1]='--user-data-dir='+PROFILE
    edge[2]='--app=https://example.test/'
    assert not m.matches_app_arguments(edge,EXE,PROFILE,verified_image=True)
