"""Actual subprocess/socket replay; no WSL, Windows task, stand or browser action."""
import io
import json
import secrets
import socket
import subprocess
import tempfile
import sys
import threading
import time
from pathlib import Path

import pytest

from deploy.clinical import desk_windows as W
from scripts.desk_web import broker as B


def sample(broker='singleton_absent',browser='unknown',follow=None,live=None):
    return dict(v=1,broker=broker,browser=browser,follow_age_s=follow,live_age_s=live)


class Child:
    status=None
    def poll(self):return self.status
    def terminate(self):pytest.fail('must never terminate the unresolved wrapper')
    def kill(self):pytest.fail('must never kill the unresolved wrapper')


class Probe(Child):
    report=None
    def result(self,status):return self.report if status==0 else None


class Replay:
    def __init__(self):
        self.w=W.WatchChild();self.children=[];self.probes=[]
    def spawn(self):
        c=Child();self.children.append(c);return c
    def probe(self):
        p=Probe();self.probes.append(p);return p
    def tick(self,t,boot=True,stamp='boot-1'):
        return self.w.tick(boot,t,self.spawn,self.probe,stamp)
    def result(self,report,t,boot=True,stamp='boot-1'):
        p=self.probes[-1];p.report=report;p.status=0
        return self.tick(t,boot,stamp)
    def begin(self):
        assert not self.tick(0) and len(self.probes)==1
        assert self.result(sample(),1) and len(self.children)==1
    def view(self,t):return self.w.snapshot(t)


def test_no_exit_warming_broker_not_a_stall_browser_and_live_independent():
    r=Replay();r.begin()
    assert r.view(1)['wrapper']=='starting_unconfirmed'
    assert not r.tick(6)
    assert not r.result(sample('own_responding','no_follow'),7)
    assert r.view(30)['broker']=='unknown' # missed current check-in is not a permanent green
    assert r.view(30)['wrapper']=='stalled_unresolved'
    assert not r.tick(31)
    assert not r.result(sample('own_responding','no_follow'),32)
    assert r.view(32)['wrapper']=='present_with_scope_response'
    assert r.view(32)['browser']=='no_follow_observed'
    assert r.view(32)['telemetry']=='no_recent_live_delivery_at_checkin'
    assert not r.tick(42)
    assert not r.result(sample('own_responding','visible',.2,None),43)
    assert r.view(43)['browser']=='following_visible'
    assert r.view(43)['telemetry']=='no_recent_live_delivery_at_checkin'
    assert not r.tick(53)
    assert not r.result(sample('own_responding','hidden',.1,.1),54)
    assert r.view(54)['browser']=='following_hidden'
    assert r.view(54)['telemetry']=='recent_live_delivery_at_checkin'
    assert len(r.children)==1


def test_hung_launch_and_probe_bounded_no_retry_until_exit_and_fresh_absence():
    r=Replay();r.begin();assert not r.tick(6)
    # Both wrappers are hung. Count remains bounded across real Boot changes.
    for t,boot,stamp in [(20,True,'boot-1'),(28,False,None),(40,None,None),(150,True,'boot-2'),(500,True,'boot-2')]:
        assert not r.tick(t,boot,stamp)
    view=r.view(500)
    assert view['wrapper']=='stalled_unresolved' and view['probe']=='stalled'
    assert view['broker']==view['browser']==view['telemetry']=='unknown'
    assert len(r.children)==1 and len(r.probes)==2
    # Delayed result cannot certify a new Boot epoch or current vacancy.
    assert not r.result(sample(),501,stamp='boot-2')
    assert len(r.probes)==3
    assert not r.result(sample(),502,stamp='boot-2') and len(r.children)==1
    assert r.view(502)['broker']=='singleton_absent'
    assert r.view(502)['wrapper']=='stalled_unresolved'
    # Actual wrapper exits while following status is in flight.
    assert not r.tick(507,stamp='boot-2')
    r.children[0].status=1
    assert not r.result(sample(),508,stamp='boot-2')
    assert r.view(508)['broker']=='unknown' and len(r.probes)==5
    assert not r.result(sample('occupied_or_unresponsive'),509,stamp='boot-2')
    assert not r.tick(514,stamp='boot-2')
    assert len(r.children)==1
    assert r.result(sample(),515,stamp='boot-2') and len(r.children)==2


def test_existing_scope_checkin_without_own_wrapper_never_spawns():
    r=Replay()
    assert not r.tick(0)
    assert not r.result(sample('own_responding','no_follow'),1)
    for t in (11,22,33):
        assert not r.tick(t)
        assert not r.result(sample('own_responding','visible',.1,.2),t+1)
    assert not r.children
    # Boot stopped/unknown invalidates prior status and prevents any new WSL call.
    count=len(r.probes)
    assert not r.tick(40,False,None) and not r.tick(60,None,None)
    assert len(r.probes)==count and r.view(60)['broker']=='unknown'


def test_probe_budget_and_schema_denial_no_false_absence():
    r=Replay();assert not r.tick(0)
    assert not r.result(sample(),12) and not r.children
    assert r.view(12)['probe']=='unavailable'
    assert not r.tick(17)
    assert not r.result({**sample(),'raw':'secret'},18) and not r.children
    assert not W.watch_sample(sample('own_responding','visible'))
    assert not W.watch_sample(sample('singleton_absent','visible',0))
    assert not W.watch_sample(sample('own_responding','visible',float('nan')))
    assert not W.watch_sample({**sample(),'v':True})
    assert not W.watch_sample(sample('own_responding','visible',-.2))
    assert W.watch_sample(sample('own_responding','visible',.2,.3))


@pytest.mark.skipif(not hasattr(socket,'SO_PASSCRED'),reason='Linux credentials')
def test_real_kernel_scope_vacancy_busy_foreign_and_actual_zero_delivery():
    name='\0mishka-watch-replay-'+secrets.token_hex(16)
    assert B.watch_status(name,timeout=.05)==sample()
    calls=[];receipt=B.Receipt();stop=threading.Event()
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as control:
        control.bind(name);control.settimeout(.05);control.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        # Real bound nonresponsive address must not count as absent.
        assert B.watch_status(name,timeout=.05)==sample('occupied_or_unresponsive')
        scope='2'*32
        def serve():
            while not stop.is_set():
                try:B.control_once(control,receipt,lambda:calls.append('open'),scope=scope,ensure=lambda:calls.append('ensure'))
                except (TimeoutError,OSError):pass
        t=threading.Thread(target=serve);t.start()
        try:
            assert B.watch_status(name,scope=B.ROOT_SCOPE,timeout=.2)==sample('occupied_or_unresponsive')
            assert B.watch_status(name,scope=scope,timeout=.2)==sample('own_responding','no_follow')
            receipt.delivered('/',{})
            receipt.delivered('/snapshot',{},'follow','visible')
            receipt.live_delivered()
            got=B.watch_status(name,scope=scope,timeout=.2)
            assert got['broker']=='own_responding' and got['browser']=='visible'
            assert 0<=got['follow_age_s']<2 and 0<=got['live_age_s']<2
            assert not calls
        finally:stop.set();t.join(2)
    assert B.watch_status(name,timeout=.05)==sample()


def test_watch_status_cli_read_only_no_launcher(monkeypatch,capsys):
    def forbidden(*a,**k):pytest.fail('must not launch, ensure or retire')
    monkeypatch.setattr(B,'primary_or_signal',forbidden)
    monkeypatch.setattr(B,'request_action',forbidden)
    monkeypatch.setattr(B,'launch_windows',forbidden)
    monkeypatch.setattr(B,'watch_status',lambda:sample('own_responding','no_follow'))
    assert B.main(['--watch-status'])==0
    assert json.loads(capsys.readouterr().out)==sample('own_responding','no_follow')


def test_actual_hung_subprocess_and_late_probe_wait_without_kill(tmp_path):
    # Actual OS child holds a real Popen handle awaiting a local release file.
    # This proves the poll(None) branch without running WSL or a Windows action.
    release=tmp_path/'release';children=[];probes=[]
    code='import pathlib,time,sys\np=pathlib.Path(sys.argv[1])\nwhile not p.exists():time.sleep(.02)\n'
    def spawn():
        p=subprocess.Popen([sys.executable,'-I','-c',code,str(release)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        children.append(p);return p
    def probe():
        p=Probe();p.status=0;p.report=sample();probes.append(p);return p
    w=W.WatchChild()
    try:
        assert not w.tick(True,0,spawn,probe,stamp='a')
        assert w.tick(True,1,spawn,probe,stamp='a')
        assert children[0].poll() is None
        for t in (6,7,12,13,100,101):
            assert not w.tick(True,t,spawn,probe,stamp='a')
        assert w.snapshot(101)['wrapper']=='stalled_unresolved'
        assert len(children)==1 and children[0].poll() is None
    finally:
        release.write_text('fixture release');children[0].wait(timeout=3)
    assert not w.tick(True,102,spawn,probe,stamp='b')
    assert w.snapshot(102)['broker']=='unknown'


def test_actual_stalled_probe_handle_late_stdout_cannot_authorize_launch(tmp_path):
    release=tmp_path/'probe-release';probes=[]
    code='import pathlib,time,sys\np=pathlib.Path(sys.argv[1])\nwhile not p.exists():time.sleep(.02)\nprint(sys.argv[2])\n'
    def probe():
        p=object.__new__(W.WatchProbe);p.output=tempfile.TemporaryFile(mode='w+b')
        p.child=subprocess.Popen([sys.executable,'-I','-c',code,str(release),json.dumps(sample())],stdout=p.output,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
        probes.append(p);return p
    def forbidden():pytest.fail('late result cannot authorize spawn')
    w=W.WatchChild()
    try:
        assert not w.tick(True,0,forbidden,probe)
        assert not w.tick(True,15,forbidden,probe)
        assert not w.tick(True,20,forbidden,probe)
        assert len(probes)==1 and probes[0].poll() is None
        assert w.snapshot(20)['probe']=='stalled'
    finally:
        release.write_text('fixture release');probes[0].child.wait(timeout=3)
    assert not w.tick(True,21,forbidden,probe)
    assert probes[0].output.closed and w.snapshot(21)['broker']=='unknown'
    assert w.snapshot(21)['probe']=='unavailable'


def test_bounded_probe_output_no_pipe_and_duplicate_keys_rejected():
    # Probe reader operates on its own completed output file; never signals.
    for code,raw,want in [(0,json.dumps(sample()).encode(),sample()),(1,json.dumps(sample()).encode(),None),
                          (0,b'x'*2049,None),(0,b'{"v":1,"v":1}',None),(0,b'\xff',None)]:
        p=object.__new__(W.WatchProbe);p.output=io.BytesIO(raw)
        assert p.result(code)==want and p.output.closed


def test_receipt_private_age_and_invalid_schema(tmp_path,monkeypatch):
    r=Replay();r.begin();assert not r.tick(6);assert not r.result(sample('own_responding','visible',.1,.2),7)
    p=tmp_path/'watch-status.json'
    monkeypatch.setattr(W,'_watch_path',lambda:p)
    monkeypatch.setattr(W.time,'time',lambda:1000)
    W.write_watch_status(r.w,7)
    value=W.read_watch_status(p,wall=1001,mono=8)
    assert value['state']=='recent_sample' and value['age_s']==1
    assert value['sample']['telemetry']=='recent_live_delivery_at_checkin'
    assert W.read_watch_status(p,wall=1021,mono=28)=={'state':'stale'}
    assert W.read_watch_status(p,wall=1001,mono=30)=={'state':'stale'}
    assert W.read_watch_status(p,wall=999,mono=8)=={'state':'stale'}
    raw=json.loads(p.read_bytes());p.write_text(json.dumps({**raw,'token':'never'}))
    assert W.read_watch_status(p,wall=1001,mono=8)=={'state':'unavailable'}
    link=tmp_path/'link';link.symlink_to(p)
    assert W.read_watch_status(link,wall=1001,mono=8)=={'state':'unavailable'}
