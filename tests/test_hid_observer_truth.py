"""Synthetic exact native cache versus current observation; no opened device."""
from types import SimpleNamespace as N
import copy
import json
import math
import pytest
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.stand import HardwareIntegrationStand
from app.foundation.desk_telemetry import realtime_projection, projection
from scripts.stand_desk import HardwareOrder, History, view, paint
from scripts.desk_terminal import Grid, _device
from test_server_desk import stand


def make():
    messages=[]
    a=KeyboardHIDInputAdapter('/never-opened',messages.append)
    a._ready=True;a._status='active';a._initial_level_sync={'status':'synced'}
    a._known_levels=set(a.SUPPORTED_KEY_CODES)
    a._thread=N(is_alive=lambda:True)
    a._last_read_attempt=100.
    a.feed_key(2,1,timestamp=90.);a.feed_key(3,1,timestamp=91.)
    s=stand();s._input_diagnostics=lambda:HardwareIntegrationStand._safe_input_diagnostics(a.diagnostics())
    s._hid_status={'state':'active'}
    s.application.last_canonical_state['accepted_buttons_down']=[1,2]
    return a,s,messages


def rows(d):
    g=Grid(85,22);_device(g,0,0,85,22,d)
    return '\n'.join(str(row) for _,row in g.lines())


def test_exact_reader_healthy_fault_recovery_distinguishes_cached_keys_raw_edges_leds():
    a,s,messages=make();before=a.diagnostics()
    r=realtime_projection(s,now=100.25,wall=1000.)
    assert r['hid']['level_status']=='observed' and r['hid']['pressed']==[1,2]
    assert r['hid']['reader_alive'] is True and r['hid']['read_attempt_age_s']==.25
    assert r['hid']['last_raw_edge']=={'kind':'press','control':'button','button_id':2,'age_s':9.25}
    assert r['handset']=='up' and 'KEY 1 2 (obs)' in rows(r)
    assert a.diagnostics()==before
    a._thread=N(is_alive=lambda:False)
    r2=projection(s,now=160.,wall=1060.)
    assert r2['hid']['level_status']=='fault_cached' and r2['hid']['pressed'] is None
    assert r2['hid']['cached_pressed']==[1,2] and r2['hid']['read_attempt_age_s']==60.
    assert r2['hid']['last_raw_edge']['age_s']==69. and r2['handset'] is None
    assert r2['led']==r['led'] and r2['writer']==r['writer'] # command channel unchanged
    assert a.diagnostics()['pressed_buttons']==[1,2] and len(messages)==2
    g=rows(r2);assert 'KEY ? last 1 2' in g and 'HID FAULT' in g and 'reader dead' in g and 'last raw key 2 press 69.0s' in g
    h=History();h.update(r2,None,10);detail=paint(view(h,1,100,44,now=10),False)
    assert 'HID FAULT' in detail and 'last 1 2' in detail and 'reader dead' in detail and 'last raw key 2 press 69.0s' in detail
    a._thread=N(is_alive=lambda:True);a._last_read_attempt=161.
    a.feed_key(2,0,timestamp=161.);a.feed_key(3,0,timestamp=161.001)
    r3=realtime_projection(s,now=161.01,wall=1061.01)
    assert r3['hid']['level_status']=='observed' and r3['hid']['pressed']==[]
    assert r3['hid']['last_raw_edge']['kind']=='release' and r3['hid']['raw_releases']==2
    assert 'KEY none (obs)' in rows(r3) and len(messages)==4
    assert s.application.last_canonical_state['accepted_buttons_down']==[1,2]


@pytest.mark.parametrize('case,expected', [('idle-reader-stale','reader_stale'),('ingress-fault','fault_cached'),('owner-disconnected','fault_cached'),('desync','fault_cached'),('usb-loss','unavailable'),('unknown-time','unavailable'),('future-time','unavailable')])
def test_never_present_old_cache_as_current_when_evidence_invalid(case,expected):
    a,s,_=make();now=100.2
    if case=='idle-reader-stale':now=101.2
    elif case=='ingress-fault':s._capture_hid_fault=19
    elif case=='owner-disconnected':s._hid_status={'state':'device_disconnected'}
    elif case=='desync':a._desynchronized=True
    elif case=='usb-loss':s._usb.status['hid']='missing_or_unapproved'
    elif case=='unknown-time':a._last_read_attempt=None
    elif case=='future-time':a._last_read_attempt=800.
    d=projection(s,now=now,wall=1000.)
    assert d['hid']['level_status']==expected and d['hid']['pressed'] is None and d['hid']['cached_pressed']==[1,2]
    assert d['handset'] is None and 'KEY ? last 1 2' in rows(d) and a.diagnostics()['pressed_buttons']==[1,2]
    assert 'KEY 1 2 (obs)' not in rows(d)


@pytest.mark.parametrize('stamp',[None,True,-1,float('nan'),float('inf'),10**400,'PRIVATE_PATH'])
def test_read_stamp_sanitizes_no_privacy_leak(stamp):
    d=HardwareIntegrationStand._safe_input_diagnostics({'last_read_attempt_monotonic':stamp})
    assert 'last_read_attempt_monotonic' not in d and 'PRIVATE' not in json.dumps(d)


def test_simulator_hook_independent_of_physical_reader():
    s=stand();s.hardware_mode='simulator';d=projection(s)
    assert d['handset']=='up' and d['hid']['pressed'] is None and d['hid']['level_status']=='unavailable'


def test_native_fast_slow_floor_preserves_archive_never_reasserts_old_hardware():
    a,s,_=make();old=projection(s,now=100.,wall=1000.)
    a.feed_key(2,0,timestamp=100.1);a.feed_key(3,0,timestamp=100.2);a._last_read_attempt=100.2
    newer=projection(s,now=100.2,wall=1000.2);original=copy.deepcopy(old)
    order=HardwareOrder()
    assert order.select(old,1.,mono=1.,wall=1000.) is old
    assert order.select(newer,1.2,mono=1.2,wall=1000.2) is newer
    aged=order.select(old,1.,mono=1.3,wall=1000.3)
    assert aged['hardwareAwaiting'] and aged['handset'] is None and aged['led'] is None and aged['hid']['pressed'] is None and aged['hid']['cached_pressed'] is None
    assert aged['pipeline']==old['pipeline'] and old==original
    assert order.select(newer,1.2,mono=1.4,wall=1000.4) is newer
    # Wall clock moved: old receipt cannot establish new epoch even if its timestamp is coincidentally plausible.
    shifted={**newer,'sampled_unix':900.}
    assert order.select(shifted,1.2,mono=1.5,wall=900.)['hardwareAwaiting']
    assert order.select(shifted,1.6,mono=1.6,wall=900.1) is shifted
    assert order.select({**shifted,'sampled_unix':90000.},1.7,mono=1.7,wall=900.2)['hardwareAwaiting']


def test_phone_hid_space_and_digits_cannot_pause_or_change_console_pages():
    from scripts.stand_desk import desk_key
    control=(4,0,False,None)
    for key in ' 12123344556677  ' * 20:
        assert desk_key(key,*control,100.)==(*control,False)
    assert desk_key('p',*control,101.)==(4,0,True,101.,False)
    held=(4,0,True,101.)
    for key in ' 1234567 ':assert desk_key(key,*held,102.)==(*held,False)
    assert desk_key('P',*held,103.)==(*control,False)
    for key,page in [('V',0),('D',1),('E',2),('H',3),('O',4),('L',5),('0',4),('\x1b',4)]:
        assert desk_key(key,*control,100.)==(page,0,False,None,False)
    assert desk_key('q',*control,100.)[-1] is True


def test_actual_terminal_pty_auto_live_and_only_deliberate_pause():
    """Real main()/cbreak keyboard/PTY, synthetic observer (no stand/device)."""
    import os,pty,fcntl,termios,struct,select,subprocess,sys,time
    from pathlib import Path
    program=r'''
import time
from types import SimpleNamespace as N
from scripts import stand_desk as d
class Source:
    def __init__(self,*args,**kwargs):pass
    def read(self):
        return {'schema':1,'sampled_unix':time.time(),'runtime':'physical','mode':'dialogue_listening','boot':'ready','handset':'up','usb':{},'hid':{'status':'active','level_status':'observed','pressed':[],'cached_pressed':[],'reader_alive':True,'read_attempt_age_s':.02},'led':[0]*18,'writer':{},'capture':{},'pipeline':{'times_ms':{},'tasks':{},'activity':{}}},None
class Host:
    def __init__(self,*args):pass
    def read(self,now):return 'fixture host'
class Windows:
    def start(self):pass
    def sample(self):return (0,None)
    def close(self):pass
class Service:
    def poll(self):return None
d.Source=Source;d.Host=Host;d.WindowsHost=Windows;d.ServiceLog=Service
raise SystemExit(d.main(['--no-color']))
'''
    master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',42,140,0,0));
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'PYTHONPATH':str(Path(__file__).absolute().parents[1]),'PYTHONDONTWRITEBYTECODE':'1','STAND_ACCESS_TOKEN':'synthetic-only','LANG':'C.UTF-8'}
    child=subprocess.Popen([sys.executable,'-B','-c',program],stdin=slave,stdout=slave,stderr=slave,env=env,cwd=Path(__file__).absolute().parents[1]);os.close(slave)
    def collect(seconds,needle=None):
        end=time.monotonic()+seconds;buf=b''
        while time.monotonic()<end:
            if select.select([master],[],[],min(.08,max(0,end-time.monotonic())))[0]:
                try:buf+=os.read(master,65536)
                except OSError:break
                if needle and needle in buf:break
        if needle:assert needle in buf,buf[-1200:]
        return buf
    try:
        initial=collect(3.,b'ONLINE');assert b'PAUSED' not in initial
        os.write(master,b' 1234567 '*20);unwanted=collect(1.0);assert b'PAUSED' not in unwanted and b'VOICE PATH' not in unwanted
        os.write(master,b'p');assert b'PAUSED' in collect(2.,b'PAUSED')
        os.write(master,b'1234567   '*20);assert b'ONLINE' not in collect(1.0)
        os.write(master,b'P');assert b'ONLINE' in collect(2.,b'ONLINE')
        os.write(master,b'v');assert b'VOICE PATH' in collect(2.,b'VOICE PATH')
        os.write(master,b'1234567 ');assert b'Device bus' not in collect(.65)
        os.write(master,b'd');assert b'Device bus' in collect(2.,b'Device bus')
        os.write(master,b'o');assert b'ONLINE' in collect(2.,b'ONLINE')
        os.write(master,b'q');assert child.wait(timeout=3)==0
    finally:
        os.close(master)
        if child.poll() is None:child.kill();child.wait(timeout=3)
