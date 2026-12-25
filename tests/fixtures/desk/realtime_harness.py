"""Synthetic end-to-end local HTTP relay for browser latency verification."""
import json
from pathlib import Path
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from app.foundation.desk_telemetry import realtime_projection, projection, CHECKOUT_SCOPE
from scripts.desk_web.broker import Desk
from scripts.desk_web.live_feed import LiveFeed, LiveSource
from test_server_desk import stand

fixture=stand();fixture.application.last_canonical_state['handset']='down'
lock=threading.Lock();enabled=True;archive_enabled=True;stop=threading.Event();upstream_connections=0
fixture.graph['nodes']=['dialogue_listening']
# A full archive is deliberately slow/immutable to expose any mistaken coupling.
def tick_observations():
    now=time.monotonic()
    fixture._usb.observations={r:(now,'present',1) for r in ('hid','audio','lighting')}
    fixture.audio_input._heartbeat=now-.02
tick_observations()
slow_start=time.time();slow=projection(fixture)
slow['handset']='down';slow['led']=[0]*18;slow['sampled_unix']=slow_start
class SlowFeed:
    def read(self):
        with lock:
            return {'seq':1,'now':slow_start,'data':slow if archive_enabled else None,'host':None,'error':None if archive_enabled else 'Feed offline'}

class Upstream(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        global upstream_connections
        if self.path!='/stand/telemetry/events' or self.headers.get('x-stand-token')!='fixture-token':self.send_error(401);return
        with lock:
            if not enabled:self.send_error(503);return
            upstream_connections+=1
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
        seq=0
        try:
            while not stop.is_set():
                with lock:
                    if not enabled:return
                    tick_observations();d=realtime_projection(fixture)
                    seq+=1;d['live_seq']=seq
                self.wfile.write(b'data: '+json.dumps(d).encode()+b'\n\n');self.wfile.flush()
                stop.wait(.025)
        except OSError:pass

p='M0,0 L10,0 L10,10 L0,10 Z'
geom={'schema':1,'paths':{'bed':p,'receiver':p,**{f'key{i}':p for i in range(1,8)}},
      'keys':{str(i):{'color':'#345678','bbox':[0,0,10,10],'digit':p,'emblem':p if i>=6 else None} for i in range(1,8)}}
up=ThreadingHTTPServer(('127.0.0.1',0),Upstream);ut=threading.Thread(target=up.serve_forever,daemon=True);ut.start()
live=LiveFeed(LiveSource(up.server_port,'fixture-token',CHECKOUT_SCOPE));live.start()
broker=Desk(SlowFeed(),0,live=live);broker.geometry=geom
bt=threading.Thread(target=broker.serve_forever,daemon=True);bt.start()
print(json.dumps({'port':broker.server_port,'ticket':broker.grant()}),flush=True)
try:
    for line in sys.stdin:
        command=line.strip()
        if command=='quit':break
        with lock:
            if command in ('up','down'):
                fixture.application.last_canonical_state['handset']=command
                fixture.lighting_output.snapshot=lambda: {str(i):int(command=='up' and i in {3,4}) for i in range(18)}
            elif command=='drop':enabled=False
            elif command=='resume':enabled=True
            elif command=='archive-drop':archive_enabled=False
            elif command=='archive-resume':
                archive_enabled=True;slow['sampled_unix']=time.time()
            else:continue
            event_time=time.time()
        print(json.dumps({'command':command,'event_ms':event_time*1000,'frames':broker.receipt.status()['live_frames']}),flush=True)
finally:
    stop.set();live.close();broker.shutdown();broker.server_close();up.shutdown();up.server_close();ut.join();bt.join();live.thread.join(2)
