"""Synthetic loopback own telemetry + actual Desk/Feed; no device/stand access."""
import json,sys,tempfile,threading,time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
ROOT=Path(__file__).resolve().parents[3];sys.path[:0]=[str(ROOT),str(Path(__file__).parent)]
from atlas_feed import fixture
from scripts.stand_desk import Source
from scripts.desk_web.broker import Desk,Feed,endpoint_ready,bootstrap_markup,ROOT_SCOPE
from scripts.desk_web.live_feed import LiveFeed,LiveSource
mode='down';lock=threading.Lock()
class Up(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def do_GET(self):
  if self.headers.get('x-stand-token')!='fixture-token':self.send_error(401);return
  if self.path=='/stand/telemetry/events':self.send_error(503);return # truthful slow fallback permitted
  if self.path!='/stand/telemetry':self.send_error(404);return
  with lock:m=mode
  if m=='down':self.send_error(503);return
  d=fixture(0)['data'];d.update(schema=1,checkout_scope='foreign' if m=='foreign' else ROOT_SCOPE,sampled_unix=time.time()-(20 if m=='stale' else 0),boot='warming',runtime='degraded')
  raw=json.dumps(d).encode('utf-8');self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
class Windows:
 def start(self):pass
 def close(self):pass
 def sample(self):return 0,None
class Host:
 gpu_line='';read=lambda self,now:None
up=ThreadingHTTPServer(('127.0.0.1',0),Up);ut=threading.Thread(target=up.serve_forever,daemon=True);ut.start()
feed=Feed(Source(up.server_port,'fixture-token',scope=ROOT_SCOPE),Windows(),Host())
live=LiveFeed(LiveSource(up.server_port,'fixture-token',ROOT_SCOPE));desk=Desk(feed,0,live=live)
p='M0,0 L10,0 L10,10 L0,10 Z';desk.geometry={'schema':1,'paths':{'bed':p,'receiver':p,**{f'key{i}':p for i in range(1,8)}},'keys':{str(i):{'color':'#345678','bbox':[0,0,10,10],'digit':p,'emblem':p if i>=6 else None} for i in range(1,8)}}
feed.start();live.start();bt=threading.Thread(target=desk.serve_forever,daemon=True);bt.start()
with tempfile.TemporaryDirectory(prefix='mishka-synthetic-bootstrap-') as td:
 print(json.dumps({'port':desk.server_port}),flush=True)
 try:
  for line in sys.stdin:
   m=line.strip()
   if m=='quit':break
   if m in ('down','warming','stale','foreign'):
    with lock:mode=m
    print(json.dumps({'mode':m}),flush=True);continue
   if m=='probe':out={'usable':endpoint_ready(desk),'receipt':desk.receipt.status()}
   elif m=='receipt':out={'receipt':desk.receipt.status()}
   elif m in ('bootstrap','bad-bootstrap'):
    # Same exact source markup as native opener. Ticket never appears in URI
    # or stdout; this file is private, ephemeral, and synthetic.
    tick=desk.grant() if m=='bootstrap' else 'expired-fixture-ticket';f=Path(td)/(m+'.html');f.write_text(bootstrap_markup(desk.server_port,tick),encoding='utf-8');out={'uri':f.as_uri()}
   else:continue
   print(json.dumps(out),flush=True)
 finally:
  live.close();feed.close();desk.shutdown();desk.server_close();up.shutdown();up.server_close();ut.join();bt.join();live.thread.join(3)
