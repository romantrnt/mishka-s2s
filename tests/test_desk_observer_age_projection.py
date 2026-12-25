"""Current observation age and fault presentation, synthetic producer + actual PTY."""
from pathlib import Path
from types import SimpleNamespace as N
import json
import os
import pty
import re
import fcntl
import termios
import struct
import select
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest

from app.foundation.desk_telemetry import projection,realtime_projection
from app.foundation.application import ScenarioApplication
from scripts.stand_desk import History,HardwareOrder,view,paint
from scripts.desk_terminal import age_current_observations,Grid,_device
from test_server_desk import stand


def observer_fixture(fault=False,identity_mode='max_missing'):
    """Actual producer on explicit synthetic roles modeled on the observed incident.
    No private log, serial, actual USB, or patient data.
    """
    s=stand();now=time.monotonic()
    roles=('hid','audio','lighting','rfid')
    s._usb.status={r:'missing_or_unapproved' if fault or r=='rfid' else 'present' for r in roles}
    s._usb.bound={} if fault else {r:1 for r in roles if r!='rfid'}
    s._usb.observations={r:(now-.1,s._usb.status[r],None if fault or r=='rfid' else 1) for r in roles}
    s.audio_input._heartbeat=now-.02
    s.application.s2s_audio.ingress['stand'].last_meter=(now-.02,.13)
    s._startup_state='degraded' if fault else 'ready'
    if fault:
        s._input_diagnostics=lambda:dict(status='reader_exception',physical_ready=False,reader_alive=False,
            last_read_attempt_monotonic=now-60.,pressed_buttons=[1,2],raw_presses=500,raw_releases=498,errors=1,
            last_raw_key=dict(kind='press',control='button',button_id=2,at_monotonic=now-69))
        s.lighting_output.diagnostics=lambda:dict(written_batches=123,output_ready=False)
        s._usb_host=N(snapshot=lambda:dict(state='retry',attempt=4,retry_in_s=7,
            roles={r:'already_attached' for r in roles if r!='rfid'},
            attention={r:dict(reason='host_attached_guest_missing',consecutive=4,required=True,age_s=16)
                       for r in roles if r!='rfid'}))
    else:
        s._input_diagnostics=lambda:dict(status='active',physical_ready=True,reader_alive=True,
            last_read_attempt_monotonic=now-.02,pressed_buttons=[1,2],raw_presses=500,raw_releases=498,errors=0)
        s._usb_host=N(snapshot=lambda:dict(state='idle',attempt=0,retry_in_s=0,roles={},attention={}))
    # Real cached method, not a network or reader simulation. The exact
    # max_json boundary marks production acceptance false even when connected.
    if identity_mode!='unknown':
        s.application.max_json=identity_mode!='guest_only'
        s.application.settings=N(max_client_source='local_demo' if identity_mode=='synthetic' else 'expo_phone',max_synthetic_data=False)
        s.application._max_client_boundary=N(_healthy=identity_mode in ('max_ready','synthetic'),_reader_ready=identity_mode in ('max_ready','synthetic'))
        s.application.identity_status=lambda:ScenarioApplication.identity_status(s.application)
    return s


def test_actual_producer_fault_required_optional_and_freshness():
    for project in (projection,realtime_projection):
        d=project(observer_fixture(True))
        assert d['usb_host_recovery']['roles']['hid']=='already_attached'
        assert d['usb']['hid']['bound'] is False
        assert d['hid']['level_status']=='fault_cached' and d['hid']['pressed'] is None
        assert d['hid']['cached_pressed']==[1,2] and d['handset'] is None
        assert len(d['usb_host_recovery']['attention'])==3
        assert d['writer']['ready'] is False
        g=Grid(50,12);_device(g,0,0,50,12,d);out='\n'.join(str(s) for _,s in g.lines())
        assert out.count('host only / guest missing')==3
        assert 'ATTN 3 roles' in out and 'RFID req' in out and 'ID× R× P×' in out and 'reader dead' in out and 'read 60.0s' in out
        assert 'KEY ? last 1 2' in out and 'LED CMD UNVERIFIED' in out
        assert '123' in out
        assert 'PRIVATE' not in out
    healthy=projection(observer_fixture(False))
    assert healthy['usb']['hid']['fresh'] is True and healthy['handset']=='up'
    healthy['usb']['hid']['age_s']=11.9
    healthy['usb']['lighting']['age_s']=11.9
    healthy['hid']['read_attempt_age_s']=.95
    healthy['capture']['heartbeat_s']=1.95
    saved=json.dumps(healthy,sort_keys=True)
    late=age_current_observations(healthy,.2)
    assert late['usb']['hid']['bound'] is None and late['usb']['hid']['fresh'] is False
    assert late['usb']['lighting']['bound'] is None and late['writer']['ready'] is None
    assert late['hid']['pressed'] is None and late['hid']['level_status']=='reader_stale' and late['handset'] is None
    assert late['capture']['rms'] is None and late['capture']['clean_rms'] is None
    assert json.dumps(healthy,sort_keys=True)==saved  # preserve raw historical data
    expired=age_current_observations(healthy,6.51)
    assert expired['hardwareAwaiting'] and expired['boot'] is None and expired['usb_host_recovery']=={}
    assert expired['pipeline']==healthy['pipeline'] and expired['led'] is None
    old=projection(observer_fixture(True));old['sampled_unix']=100
    new={**healthy,'sampled_unix':101,'usb_host_recovery':{}}
    order=HardwareOrder()
    assert order.select(old,1,mono=1,wall=100) is old
    assert order.select(new,2,mono=2,wall=101) is new
    refused=order.select(old,1,mono=2.1,wall=101.1)
    assert refused['hardwareAwaiting'] and refused['usb_host_recovery']=={} and refused['boot'] is None


def test_observation_expiry_in_render_without_another_source_frame(monkeypatch):
    s=observer_fixture(False);d=projection(s)
    d['hid']['read_attempt_age_s']=.9
    d['usb']['hid']['age_s']=11.9
    d['usb']['lighting']['age_s']=11.9
    h=History();clock=time.monotonic();h.update(d,None,clock)
    h.source_age_at=0;h.source_age_mono=clock
    fresh=paint(view(h,4,120,30,now=clock),False)
    late=paint(view(h,4,120,30,now=clock+.3),False)
    assert 'FEED ONLINE' in fresh and 'KEY 1 2 (obs)' in fresh and 'LED COMMANDS' in fresh
    assert 'FEED ONLINE' in late and 'KEY ? last 1 2' in late and 'stale' in late
    assert 'LED CMD UNVERIFIED' in late and 'HOOK ↑ UP' not in late and 'read 1.2s' in late
    assert 'SERVICE LOG' in late and len(late.splitlines())==29
    assert h.last['hid']['pressed']==[1,2]  # held source never rewritten
    # Compact domain count excludes optional RFID and stale bound claims.
    tiny=paint(view(h,4,54,15,now=clock+.3),False)
    assert '/3 core' in tiny and '/4' not in tiny


def test_explicit_hold_visible_even_when_feed_and_service_unavailable():
    h=History();h.update(None,'endpoint unavailable',1)
    for page in range(6):
        assert 'PAUSED' in paint(view(h,page,120,30,now=1,paused=True),False)


def test_real_120x30_pty_fault_recover_and_no_phone_pause(tmp_path):
    state={'fault':False,'offline':False,'identity':'max_missing'};requests=[]
    class API(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            requests.append(self.path)
            if self.path!='/stand/telemetry' or self.headers.get('x-stand-token')!='fixture-token':self.send_error(401);return
            if state['offline']:self.send_error(503);return
            body=json.dumps(projection(observer_fixture(state['fault'],state['identity']))).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    api=ThreadingHTTPServer(('127.0.0.1',0),API);t=threading.Thread(target=api.serve_forever,daemon=True);t.start()
    # Real CLI input and Source.read through a PTY over the synthetic API.
    # No installed profile, no native Windows/WSL helper or actual devices.
    root=Path(__file__).absolute().parents[1]
    program=r'''
import time,sys
from scripts import stand_desk as d
class Service:
    def poll(self):
        return dict(state='live',observed_unix=time.time(),filtered=1,skipped_bytes=0,rotations=0,rows=[
            dict(seq=1,source_unix=None,observed_unix=time.time(),severity='ERROR',message='HTTP GET 503'),
            dict(seq=2,source_unix=None,observed_unix=time.time(),severity='WARNING',message='dialogue_listening_light_failed')])
d.ServiceLog=Service
raise SystemExit(d.main(['--no-color','--port',sys.argv[1]]))
'''
    master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',30,120,0,0))
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'PYTHONPATH':str(root),'PYTHONDONTWRITEBYTECODE':'1','STAND_ACCESS_TOKEN':'fixture-token','LANG':'C.UTF-8'}
    child=subprocess.Popen([sys.executable,'-B','-c',program,str(api.server_port)],stdin=slave,stdout=slave,stderr=slave,env=env,cwd=root);os.close(slave)
    frames=[];buf=b''
    def collect(seconds,predicate=None):
        nonlocal buf
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if select.select([master],[],[],min(.08,max(0,end-time.monotonic())))[0]:
                try:buf+=os.read(master,65536)
                except OSError:break
            while b'\x1b[J' in buf:
                raw,buf=buf.split(b'\x1b[J',1)
                frame=raw.split(b'\x1b[H')[-1].replace(b'\x1b[K',b'').decode('utf8',errors='replace').replace('\r','')
                frames.append(frame)
                if predicate and predicate(frame):return frame
        if predicate:raise AssertionError(frames[-1] if frames else repr(buf[-1000:]))
        return ''
    try:
        healthy=collect(4,lambda s:'FEED ONLINE' in s and 'KEY 1 2 (obs)' in s and 'HTTP GET 503' in s)
        assert len(healthy.splitlines())==29 and all(len(x)<=120 for x in healthy.splitlines())
        state['fault']=True
        fault=collect(4,lambda s:'host only / guest missing' in s and 'HID FAULT' in s)
        assert fault.count('host only / guest missing')==3
        match=re.search(r'read (\d+\.\d)s',fault);assert match and 60<=float(match.group(1))<62, fault
        assert 'KEY ? last 1 2' in fault and 'LED CMD UNVERIFIED' in fault and 'HTTP GET 503' in fault
        before=len(frames);os.write(master,b' 1234567 '*15);collect(1)
        assert all('PAUSED' not in s and 'Device bus' not in s for s in frames[before:])
        os.write(master,b'p');collect(3,lambda s:'PAUSED' in s)
        state['fault']=False;before=len(frames);collect(1)
        assert all('FEED ONLINE' not in s for s in frames[before:])
        os.write(master,b'p');restored=collect(4,lambda s:'FEED ONLINE' in s and 'KEY 1 2 (obs)' in s)
        assert 'host only / guest missing' not in restored
        assert 'RFID req' in restored and 'ID× R× P×' in restored
        # Core guest links recovered, but identity is still not ready in
        # max_json. The other three identity fields never imply whole readiness.
        state['identity']='max_ready'
        collect(4,lambda s:'RFID req' in s and 'ID✓ R✓ P×' in s)
        state['identity']='guest_only'
        collect(4,lambda s:'RFID opt' in s and 'guest only' in s)
        state['identity']='unknown'
        unknown=collect(4,lambda s:'RFID ?' in s and 'ID? R? P?' in s)
        assert 'RFID opt' not in unknown
        state['identity']='synthetic'
        collect(4,lambda s:'RFID req' in s and 'ID✓ R✓ P× SIM' in s)
        state['identity']='max_missing'
        collect(4,lambda s:'RFID req' in s and 'ID× R× P×' in s)
        state['offline']=True
        offline=collect(4,lambda s:'FEED OFFLINE' in s)
        assert 'KEY 1 2 (obs)' not in offline and 'HTTP GET 503' in offline
        state['offline']=False
        collect(5,lambda s:'FEED ONLINE' in s and 'KEY 1 2 (obs)' in s)
        os.write(master,b'q');assert child.wait(timeout=3)==0
        assert requests and set(requests)=={'/stand/telemetry'}
        proof=os.environ.get('DESK_PROOF_DIR')
        if proof:
            for name,frame in [('healthy',healthy),('fault',fault),('offline',offline),('recovered',restored)]:
                (Path(proof)/('pty120x30-'+name+'.txt')).write_text(frame+'\n')
    finally:
        os.close(master)
        if child.poll() is None:child.kill();child.wait(timeout=3)
        api.shutdown();api.server_close();t.join(3)
