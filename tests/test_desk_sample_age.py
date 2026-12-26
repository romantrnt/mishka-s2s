import time,copy
from scripts.stand_desk import History,view,paint,merge_desk_sources
from scripts.desk_terminal import age_current_observations,rebase_pipeline_ages
from test_desk_terminal_overview import data,fixture

def test_sample_age_distinct_from_receipt_and_event_clock():
    d=data();d['pipeline'].update(edge_age_s=.2,trace_age_s=.1,boundary_ages_s={'playback_start':.7},tail=[['token_received',.2]],recent=[['token_received',.2]])
    original=copy.deepcopy(d);h=History();h.update(d,None,100.)
    h.source_age_at=.5;h.source_age_mono=100.
    early=h.current(100.);late=h.current(101.)
    assert early['pipeline']['tail']==[['token_received',.7]]
    assert late['pipeline']['tail']==[['token_received',1.7]]
    assert abs(late['pipeline']['trace_age_s']-1.6)<1e-8
    assert abs(late['pipeline']['boundary_ages_s']['playback_start']-2.2)<1e-8
    assert h.last==original
    line=paint(view(h,4,120,30,now=100.1),False).splitlines()[1]
    assert 'SRC 600ms RX 100ms' in line and len(line)<=120
    paused=paint(view(h,4,120,30,now=100.1,paused=True),False)
    assert 'SRC 600ms RX 100ms' in paused and 'PAUSED' in paused
    assert 'SRC 1.5s RX 1.0s' in paint(view(h,4,120,30,now=101.),False)
    h.source_age_at=None
    assert 'SRC — RX 100ms' in paint(view(h,4,120,30,now=100.1),False)
    assert h.current(100.1)['pipeline']['tail']==[['token_received',None]]
    assert 'token received' in paint(view(h,4,160,44,now=100.1),False)

def test_fast_head_and_archive_tail_use_distinct_original_stamps():
    archive={'sampled_unix':100.,'pipeline':{'tail':[['tts_started',.2]],'recent':[['tts_started',.2]],'edge_age_s':.1,'times_ms':{'asr':250}}}
    fast={'sampled_unix':102.,'pipeline':{'edge_age_s':.05,'trace_age_s':.1,'boundary_ages_s':{'playback_start':.01}}}
    a=copy.deepcopy(archive);f=copy.deepcopy(fast)
    x=merge_desk_sources(archive,fast)
    assert x['sampled_unix']==102. and x['pipeline']['tail'][0][1]==2.2
    assert x['pipeline']['edge_age_s']==.05
    assert x['pipeline']['times_ms']=={'asr':250}
    h=History();h.last=x;h.last_ok=100.;h.source_age_at=.1;h.source_age_mono=100.
    y=h.current(100.2)
    assert abs(y['pipeline']['tail'][0][1]-2.5)<1e-8
    assert abs(y['pipeline']['edge_age_s']-.35)<1e-9
    assert archive==a and fast==f
    for bad in (None,93.,103.):
        x=merge_desk_sources({**archive,'sampled_unix':bad},fast)
        assert x['pipeline']['tail']==[['tts_started',None]] and x['pipeline']['edge_age_s']==.05

def test_hardware_unknown_does_not_make_archive_age_current_or_hide_historical():
    q=data();q['hardwareAwaiting']=True
    old=q['pipeline']['tail'][0][1]
    h=History();h.last=q;h.last_ok=100.;h.source_age_at=0.;h.source_age_mono=100.
    d=h.current(103.)
    assert d['hardwareAwaiting'] is True and d['pipeline']['tail'][0][1]==old+3
    assert q['pipeline']['tail'][0][1]==old
    assert rebase_pipeline_ages({'tail':[['tts_started',.2]],'edge_age_s':.2},None)=={'tail':[['tts_started',None]],'edge_age_s':None}

def test_real_120x30_pty_repeated_archive_shows_source_age_not_receipt(tmp_path):
    import fcntl,json,os,pty,re,select,struct,subprocess,sys,termios,threading
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from pathlib import Path
    fixed=data();fixed.update(schema=1,sampled_unix=time.time()-.35)
    fixed['pipeline'].update(tail=[['token_received',.2]],edge='token_received',edge_age_s=.2)
    raw=json.dumps(fixed).encode();reads=[]
    class API(BaseHTTPRequestHandler):
      def log_message(self,*a):pass
      def do_GET(self):
        if self.path!='/stand/telemetry' or self.headers.get('x-stand-token')!='fixture-token':self.send_error(401);return
        reads.append(time.monotonic());self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    api=ThreadingHTTPServer(('127.0.0.1',0),API);threading.Thread(target=api.serve_forever,daemon=True).start()
    root=Path(__file__).absolute().parents[1]
    master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',30,120,0,0))
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'PYTHONPATH':str(root),'PYTHONDONTWRITEBYTECODE':'1','STAND_ACCESS_TOKEN':'fixture-token','LANG':'C.UTF-8'}
    child=subprocess.Popen([sys.executable,'-B','-m','scripts.stand_desk','--no-color','--port',str(api.server_port)],stdin=slave,stdout=slave,stderr=slave,env=env,cwd=root);os.close(slave)
    buf=b'';frames=[]
    def get(seconds,predicate):
      nonlocal buf
      deadline=time.monotonic()+seconds
      while time.monotonic()<deadline:
        if select.select([master],[],[],.08)[0]:
          try:buf+=os.read(master,65536)
          except OSError:break
        while b'\x1b[J' in buf:
          r,buf=buf.split(b'\x1b[J',1)
          frame=r.split(b'\x1b[H')[-1].replace(b'\x1b[K',b'').decode('utf8',errors='replace').replace('\r','')
          frames.append(frame)
          if predicate(frame):return frame
      raise AssertionError(frames[-1] if frames else 'no frame')
    def ages(frame):
      match=re.search(r'SRC ([0-9.]+)(ms|s) RX ([0-9.]+)(ms|s)',frame)
      if not match:return None
      value=lambda n,u:float(n)/(1000 if u=='ms' else 1)
      return value(match[1],match[2]),value(match[3],match[4])
    try:
      first=get(3,lambda f:'FEED ONLINE' in f and ages(f) is not None)
      a=ages(first);assert a[0]>=.3 and a[1]<.5 and len(first.splitlines())==29
      later=get(4,lambda f:ages(f) is not None and ages(f)[0]>=1.4 and ages(f)[1]<.5)
      b=ages(later);assert len(reads)>=2 and b[0]>a[0]+.5 and b[1]<.5
      # Phone inputs cannot toggle display hold. Deliberate P holds both source/receipt ages.
      os.write(master,b' 1234567 p')
      held=get(2,lambda f:'PAUSED' in f and ages(f) is not None)
      assert len(held.splitlines())==29
      os.write(master,b'pe')
      event=get(3,lambda f:'PIPELINE' in f and 'token_received' in f)
      match=re.search(r'([0-9.]+)s ago +token.received',event)
      assert match and float(match.group(1))>=1.6, event
      (tmp_path/'first.txt').write_text(first,encoding='utf8')
      (tmp_path/'later.txt').write_text(later,encoding='utf8')
      (tmp_path/'paused.txt').write_text(held,encoding='utf8')
      (tmp_path/'event.txt').write_text(event,encoding='utf8')
    finally:
      try:os.write(master,b'q')
      except OSError:pass
      try:child.wait(timeout=3)
      except subprocess.TimeoutExpired:child.terminate();child.wait(timeout=2)
      os.close(master);api.shutdown();api.server_close()
