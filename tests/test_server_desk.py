"""Contract, privacy, reconnect and layout tests; all inputs are synthetic."""
from collections import deque
from types import SimpleNamespace as N
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import build_opener, ProxyHandler
import pytest

from app.foundation.desk_telemetry import projection
from scripts.stand_desk import History, Source, view, paint, db, spark, win_lines, qty

def stand():
    stamps={"ingress":3, "vad_decision":15_000, "stt_result":15_000.29, "llm_request":15_000.3,
            "llm_first_token":15_001.2, "tts_request":15_001.5, "first_audio_chunk":15_001.75}
    private="private-synthetic-utterance"
    metrics=N(active_voice_turns={},completed_voice_turns=[{"outcome":"superseded","created_unix":101,
        "correlation_id":private,"timestamps_monotonic":stamps}],event_evicted=4,
        events=[{"event":"token_received","at":109,"foo":private},{"event":private,"at":111}])
    app=N(last_canonical_state={"mode":"dialogue_listening","handset":"up","name":private},
          bounded_s2s=N(metrics=metrics,llm=N(last_stats={"eval_count":90,"eval_duration":3e9}),
                        resource_snapshot=lambda: {"active_tasks":1,"queued_chunks":2}),
          s2s_audio=N(ingress={"stand":N(last_meter=(15002.1,.10))}))
    result = N(application=app,active_session_id="stand",hardware_mode="physical",graph={"nodes":["dialogue_listening"]},
             _usb=N(status={"audio":"present","hid":"present","lighting":"present"},bound={"hid":1,"audio":1,"lighting":1}),
             _input_diagnostics=lambda:dict(status="active",physical_ready=True,reader_alive=True,
                 last_read_attempt_monotonic=getattr(result,"_test_now",time.monotonic())-.02,
                 pressed_buttons=[6],events=45,errors=0),
             lighting_output=N(diagnostics=lambda:dict(written_batches=123,output_ready=True),snapshot=lambda:{str(i):int(i in {3,4}) for i in range(18)}),
             audio_input=N(_heartbeat=15002.35,_frames=347),native_echo=None,_audio_bound=True,_startup_state="ready",
             _headless_audio_dropped=0)
    return result

def sample(s=None):
    s=s or stand();s._test_now=15002.4
    try:
        return projection(s,now=15002.4,wall=111.)
    finally:
        del s._test_now

def test_projection_allowlist_and_boundary_meaning():
    d=sample(); txt=json.dumps(d)
    assert 'private-synthetic' not in txt
    p=d['pipeline']
    assert p['outcome']=='superseded' and p['gen_tok_s']==30
    assert p['times_ms']=={'asr':290,'ttft':900,'ttfa':250,'host_play':None}
    assert p['observed_pairs']==3 and p['expected_pairs']==4
    assert p['counts']=={'token_received':1} and d['capture']['rms']==.1
    assert d['capture']['ref_rms'] is None and d['usb']['rfid']['observed'] is None

def test_missing_does_not_mean_off_or_silent():
    s=stand();s._usb.status.update(audio="missing_or_unapproved",hid="missing_or_unapproved")
    d=sample(s)
    assert d['capture']['rms'] is None and d['handset'] is None
    assert d['hid']['pressed'] is None and d['usb']['hid']['bound'] is False
    s.application.bounded_s2s.llm.last_stats={}
    assert sample(s)['pipeline']['gen_tok_s'] is None
    assert db(None) is None and db(0)==-72 and db(.1)==-20

@pytest.mark.parametrize('width,height',[(40,15),(80,24),(120,36),(160,48)])
@pytest.mark.parametrize('p',range(4))
def test_layout_caps_and_no_escape_when_monochrome(width,height,p):
    h=History();h.update(sample(),None,1)
    frame=view(h,p,width,height,now=1)
    assert len(frame)<=height and max(len(s) for _,s in frame)<=width
    assert '\x1b' not in paint(frame,False)

def test_reconnect_clears_stale_hardware_and_source_rebaselines():
    h=History();d=sample();h.update(d,None,10)
    assert 'LIVE' in paint(view(h,1,80,40,now=11),False)
    assert 'STALE' in paint(view(h,1,80,40,now=15),False)
    h.update(None,'endpoint unavailable',15)
    out=paint(view(h,1,80,40,now=15),False)
    assert 'OFFLINE' in out and 'active' not in out
    h.update(d,None,20);d2=sample();d2['usb']['audio']['observed']='missing_or_unapproved'
    h.update(d2,None,22)
    assert any('AUDIO' in label and 'missing_or_unapproved' in label for _,label in h.edges)

def test_windows_host_rows_expire_and_zero_beats_missing():
    h=History();d={'adapters':[{'id':'0x0:0','g3d':0,'compute':None,'dedicated_mib':123}],
        'cpu':1,'used_mib':11,'total_mib':30,'interfaces':[{'id':13,'up':True,'rx_bps':1024,'tx_bps':0}]}
    h.add_windows(1,(2,d));h.add_windows(1,(2,d))
    assert len(h.graphs[('0x0:0','g3d')])==1
    body=paint(view(h,3,150,40,now=3),False)
    assert 'peak 0%' in body and '1.0 KiB/s' in body and 'Compute/CUDA' in body
    assert 'No fresh Windows counters' in paint(view(h,3,150,40,now=20),False)

def test_loopback_redirect_does_not_forward_token():
    hits=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302);self.send_header('Location',self.server.target);self.end_headers()
        def log_message(self,*args): pass
    with HTTPServer(('127.0.0.1',0),Handler) as server:
        server.target='http://127.0.0.1:%s/other'%server.server_port
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            assert Source(server.server_port,'synthetic').read()==(None,'HTTP 302')
            assert hits==['/stand/telemetry']
        finally:server.shutdown();t.join()

def test_real_stand_auth_and_no_content(monkeypatch):
    from app.foundation.config import Settings
    from app.foundation.stand import create_stand_app
    from fastapi.testclient import TestClient
    monkeypatch.setenv('STAND_ACCESS_TOKEN','synthetic-only')
    api=create_stand_app(Settings(profile='mock',hardware_mode='simulator',stand_access_token='synthetic-only'))
    with TestClient(api) as client:
        assert client.get('/stand/telemetry').status_code==401
        r=client.get('/stand/telemetry',headers={'x-stand-token':'synthetic-only'})
        assert r.status_code==200, r.text
        assert r.headers.get('Cache-Control')=='no-store'
        assert r.json()['schema']==1 and r.json()['runtime']=='simulator'
        assert r.json()['capture']['rms'] is None and 'correlation_id' not in r.text
        assert client.post('/stand/telemetry',headers={'x-stand-token':'synthetic-only'}).status_code==405

def test_host_usb_state_sanitized_and_unknown_supported():
    s=stand()
    assert projection(s)['usb_host_recovery']=={}
    s._usb_host=N(snapshot=lambda:{'state':'retry','attempt':2,'retry_in_s':3,'roles':{'hid':'not_shared','rfid':'synthetic/secret/path'},'serial':'synthetic/secret/path'})
    d=projection(s)
    assert 'synthetic/secret/path' not in json.dumps(d)
    assert d['usb_host_recovery']['roles']['rfid'] is None
    h=History();h.update(d,None,2)
    assert 'Windows attach: retry' in paint(view(h,1,125,48,now=3),False)

def test_engine_grouping_matches_physical_engine_not_sum_of_adapters():
    from deploy.clinical.desk_windows import classify
    def key(pid,i,typ): return f'pid_{pid}_luid_0x00000000_0x000102b5_phys_0_eng_{i}_engtype_{typ}'
    rows=[(key(6,0,'3D'),32),(key(7,0,'3D'),18),(key(6,1,'3D'),40),(key(6,3,'Compute_0'),66)]
    d=classify(rows,[('luid_0x00000000_0x000102b5_phys_0',3*1048576)],{})[0]
    assert d['g3d']==50 and d['compute']==66 and d['dedicated_mib']==3 and d['copy'] is None

def test_route_refuses_legacy_unconfigured(monkeypatch):
    from app.foundation.config import Settings
    from app.foundation.stand import create_stand_app
    from fastapi.testclient import TestClient
    monkeypatch.delenv('STAND_ACCESS_TOKEN',raising=False)
    api=create_stand_app(Settings(profile='mock',hardware_mode='simulator',stand_access_token=''))
    with TestClient(api) as client: assert client.get('/stand/telemetry').status_code==503

def test_watchdog_opens_only_for_new_boot_or_verified_restart():
    from deploy.clinical.desk_windows import BootObserver
    w=BootObserver()
    assert w.observe(True,"A");w.opened("A")
    assert not w.observe(True,"A")   # operator is free to close the terminal
    assert not w.observe(None,None) and not w.observe(True,"A")   # transient failed query
    assert w.observe(True,"B");w.opened("B")   # boot was re-run while logged in
    assert not w.observe(False,"B") and w.observe(True,"B")  # same-second genuine restart

def test_pipeline_raster_uses_actual_event_times_and_only_in_window():
    s=stand();metrics=s.application.bounded_s2s.metrics
    metrics.events=[dict(event='tts_started',at=100),dict(event='tts_started',at=108.8),
                   dict(event='tts_started',at=109.2),dict(event='tts_started',at=9.9)]
    d=sample(s);row=d['pipeline']['activity']['tts']
    assert len(row)==40 and sum(row)==3 and row[35]==1 and row[36]==1
    assert sum(d['pipeline']['activity']['asr'])==0


def test_stale_cached_usb_is_not_a_physical_disconnect_or_live_hook():
    s=stand()
    hid_obj=object();audio_obj=object()
    s._usb.bound={"audio":audio_obj,"hid":hid_obj}
    s._usb.observations={"audio":(15002.1,"present",audio_obj),"hid":(14980.,"present",hid_obj),
                         "lighting":(15002.1,"present",object())}
    d=sample(s)
    assert d['usb']['hid']=={'observed':'present','bound':None,'age_s':22.4,'fresh':False}
    assert d['handset'] is None and d['hid']['pressed'] is None
    assert d['usb']['audio']['bound'] is True and d['capture']['rms']==.1
    assert d['usb']['lighting']['observed']=='present' and d['usb']['lighting']['bound'] is False
    h=History();h.update(d,None,10)
    txt=paint(view(h,1,100,40,now=10),False)
    assert 'stale' in txt.lower() and 'HID' in txt
