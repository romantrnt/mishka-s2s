"""Actual cached identity boundary and observer stream compatibility; no external I/O."""
import json
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pytest
from app.foundation.desk_telemetry import projection,realtime_projection,identity_projection,CHECKOUT_SCOPE
from scripts.desk_web.live_feed import LiveSource,identity_sample
from scripts.desk_terminal import age_current_observations,identity_detail,identity_badge,Grid,_device
from scripts.stand_desk import HardwareOrder
from test_desk_observer_age_projection import observer_fixture


@pytest.mark.parametrize('mode,provider,ready,reader,synthetic',[
 ('max_missing','max_json',False,False,False),('max_ready','max_json',True,True,False),
 ('guest_only','guest_only',False,False,False),('synthetic','max_json',True,True,True),
 ('unknown',None,None,None,None)])
def test_actual_projection_exact_cached_scalars(mode,provider,ready,reader,synthetic):
    s=observer_fixture(False,mode)
    for project in (projection,realtime_projection):
        d=project(s);expected={'provider':provider,'identity_ready':ready,'reader_ready':reader,'production_ready':False if provider else None,'synthetic':synthetic}
        assert d['identity']==expected and set(d['identity'])==set(expected)
        assert d['boot']=='ready' and all(d['usb'][r]['bound'] is True for r in ('hid','audio','lighting'))
        assert d['usb']['rfid']['bound'] is False
        assert 'pending' not in d['identity'] and 'source' not in d['identity']
        g=Grid(50,12);_device(g,0,0,50,12,d);text='\n'.join(str(row) for _,row in g.lines())
        assert ('RFID opt' if provider=='guest_only' else 'RFID req' if provider=='max_json' else 'RFID ?') in text
        if provider!='guest_only':assert identity_badge(d) in text
        if mode=='synthetic':assert 'SIM' in text
        if mode=='max_ready':assert 'ID production not ready' in identity_detail(d)
        stale=age_current_observations(d,6.6)
        assert stale['identity']==identity_sample() and 'RFID optional' not in identity_detail(stale)


def test_failed_or_malformed_identity_is_unknown_without_leaking_details():
    class App:
        def identity_status(self):raise RuntimeError('private sentinel')
    assert set(identity_projection(App()).values())=={None}
    class Bad:
        def identity_status(self):return {'provider':'PRIVATE_SENTINEL','identity_ready':True,'secret':'private'}
    assert set(identity_projection(Bad()).values())=={None}
    class Typed:
        def identity_status(self):return {'provider':'max_json','identity_ready':1,'reader_ready':'true','production_ready':False,'synthetic':True,'private':'never'}
    assert identity_projection(Typed())=={'provider':'max_json','identity_ready':None,'reader_ready':None,'production_ready':False,'synthetic':True}
    old=projection(observer_fixture(False,'guest_only'));old['sampled_unix']=100
    new=projection(observer_fixture(False,'max_missing'));new['sampled_unix']=101
    order=HardwareOrder()
    assert order.select(old,1,mono=1,wall=100) is old
    assert order.select(new,2,mono=2,wall=101) is new
    assert order.select(old,1,mono=2.1,wall=101.1)['identity']==identity_sample()


def test_actual_loopback_sse_exact_legacy_and_current_identity():
    new=realtime_projection(observer_fixture(False,'max_ready'));new['live_seq']=1
    old=dict(new);old.pop('identity');old['live_seq']=2
    invalid={**new,'live_seq':3,'identity':{**new['identity'],'private':'NEVER_DISPLAY'}}
    class API(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            assert self.path=='/stand/telemetry/events' and self.headers.get('x-stand-token')=='fixture'
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            for row in (new,old,invalid):self.wfile.write(b'data: '+json.dumps(row).encode()+b'\n\n')
    api=ThreadingHTTPServer(('127.0.0.1',0),API);t=threading.Thread(target=api.serve_forever,daemon=True);t.start()
    try:out=list(LiveSource(api.server_port,'fixture',CHECKOUT_SCOPE).frames())
    finally:api.shutdown();api.server_close();t.join(3)
    assert [r['live_seq'] for r in out]==[1,2,3]
    assert out[0]['identity']==new['identity'] and out[1]['identity']==out[2]['identity']==identity_sample()
    assert 'NEVER_DISPLAY' not in json.dumps(out)
