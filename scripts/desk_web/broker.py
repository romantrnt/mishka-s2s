"""Private same-user engineering window. Stdlib HTTP, loopback only; no control methods."""
from __future__ import annotations

import argparse, contextlib, hmac, http.client, http.cookies, http.server, json, math, os, secrets, socket, stat, struct, subprocess, sys, tempfile, threading, time, urllib.parse
from pathlib import Path
try:
    from .geometry import load_geometry
    from .live_feed import LiveFeed, LiveSource
    from .window_open import MARKER as WINDOW_MARKER, norm as win_norm, valid_lease as native_lease_valid, recovery_prior as native_recovery_prior
except ImportError:
    from geometry import load_geometry
    from live_feed import LiveFeed, LiveSource
    from window_open import MARKER as WINDOW_MARKER, norm as win_norm, valid_lease as native_lease_valid, recovery_prior as native_recovery_prior

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
from app.foundation.desk_scope import checkout_scope
ROOT_SCOPE=checkout_scope(ROOT)
PORT=18136

class Feed:
    """Single worker, shared between painting clients; no URI contains stand credentials."""
    def __init__(self, source, windows, host, service_log=None):
        self.source,self.windows,self.host=source,windows,host
        self.service_log=service_log
        self.lock=threading.Lock();self.stop=threading.Event();self.wake=threading.Event()
        self.snapshot={};self.seen=0;self.thread=None;self.last_read=time.monotonic();self.parked=False;self.windows_lock=threading.Lock()
        self.aux_lock=threading.Lock();self.aux_sample=None;self.aux_thread=None
    def start(self):
        self.windows.start();self.aux_thread=threading.Thread(target=self.aux_run,daemon=True);self.aux_thread.start()
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
    def close(self):
        self.stop.set();self.wake.set()
        with self.windows_lock:self.windows.close()
    def aux_run(self):
        # Host command and service file I/O must not delay either backend lane.
        import re
        while not self.stop.is_set():
            if time.monotonic()-self.last_read>45:
                self.stop.wait(.5);continue
            gpu=None
            try:
                self.host.read(time.monotonic())
                m=re.search(r'GPU [0-9]+ busy ([0-9]+)%',self.host.gpu_line)
                gpu=int(m.group(1)) if m else None
            except (OSError,ValueError,TypeError):pass
            log={'state':'not_installed','rows':[]}
            if self.service_log is not None:
                try:log=self.service_log.poll()
                except Exception:log={'state':'unavailable','rows':[]}
            with self.aux_lock:self.aux_sample=(time.monotonic(),gpu,log)
            self.stop.wait(.5)

    def run(self):
        seq=0
        while not self.stop.is_set():
            try:
                # The window may stay closed or hidden all night. Leave the kernel-level
                # reopen listener alive but park WDDM/NVIDIA and HTTP collectors meanwhile.
                if time.monotonic()-self.last_read>45:
                    if not self.parked:
                        with self.windows_lock:self.windows.close();self.parked=True
                    # A returned page wakes the parked worker immediately.
                    self.wake.wait(2);self.wake.clear();continue
                if self.parked:
                    with self.windows_lock:
                        if self.stop.is_set():break
                        # Keep sampling the backend even if a native collector
                        # is still unwinding; never create two collectors.
                        ready=getattr(self.windows,'ready_to_replace',None)
                        if ready is None or ready():
                            self.windows=type(self.windows)();self.windows.start();self.parked=False
                d,err=self.source.read();at=time.monotonic();hid,hs=self.windows.sample()
                # Win collectors already filter interfaces and per-engine counters. Expire each source independently.
                raw=hs[1] if hs and not self.parked and at-hs[0]<12 else None
                if isinstance(raw,dict):
                    host={k:raw.get(k) for k in ('cpu','used_mib','total_mib','net_known')}
                    host['adapters']=[{k:a.get(k) for k in ('vendor','g3d','compute','copy','dedicated_mib','capacity_mib')} for a in raw.get('adapters',[])[:12] if isinstance(a,dict)]
                    host['interfaces']=[{k:a.get(k) for k in ('id','up','rx_bps','tx_bps')} for a in raw.get('interfaces',[])[:32] if isinstance(a,dict)]
                    for display,adapter in zip(host['adapters'],raw.get('adapters',[])):
                        name=adapter.get('name')
                        if isinstance(name,str) and all(ch.isascii() and ch.isprintable() for ch in name) and not any(ch in name for ch in '/\\:'):
                            display['name']=name[:60]
                else:host=None
                # nvidia-smi / safe log tail use separately timed cached observations.
                with self.aux_lock:aux=self.aux_sample
                fresh_aux=aux is not None and time.monotonic()-aux[0]<6
                res_log=aux[2] if fresh_aux else {'state':'unavailable','rows':[]}
                seq+=1;res={'seq':seq,'now':time.time(),'data':d,'error':err,'host':host,
                            'host_stamp':hs[0] if host is not None else None,
                            'gpu_busy':aux[1] if fresh_aux else None,'service_log':res_log}
                with self.lock:self.snapshot=res;self.seen=time.monotonic()
            except Exception:
                with self.lock:self.snapshot={};self.seen=0
            self.stop.wait(.55 if self.snapshot.get('data') else 2)
    def read(self):
        self.last_read=time.monotonic();self.wake.set()
        with self.lock:
            elapsed=time.monotonic()-self.seen
            if elapsed>6:
                return dict(now=time.time(),data=None,host=None,error='Collector resuming' if self.parked else 'Feed stale' if self.seen else 'Feed offline',service_log={'state':'unavailable','rows':[]})
            sample=dict(self.snapshot);sample['snapshot_age_s']=max(0.,elapsed)
            stamp=(sample.get('data') or {}).get('sampled_unix')
            # Same-host wall clock. Unknown/future stamps are not fabricated.
            age_s=time.time()-stamp if type(stamp) in (float,int) and math.isfinite(stamp) else None
            sample['data_age_s']=age_s if age_s is not None and age_s>=0 else None
            return sample

class Receipt:
    """In-memory acknowledgement of successful authenticated response writes."""
    ROUTES={'/':'page','/device-geometry':'geometry','/snapshot':'snapshot'}

    def __init__(self):
        self.lock=threading.Lock();self.started=time.monotonic()
        self.counts={k:0 for k in self.ROUTES.values()}
        self.last={};self.data_seen=False;self.log_seen=False;self.log_rows=0
        self.bootstrap_gets=0;self.follow_gets=0;self.live_frames=0;self.last_live=0.
        self.client_state_seen=False;self.client_hidden=False;self.client_bootstrap=False

    def delivered(self,path,snapshot=None,client_phase=None,client_visibility=None):
        kind=self.ROUTES.get(path)
        if kind is None:return
        with self.lock:
            self.counts[kind]+=1;self.last[kind]=time.monotonic()
            if kind=='snapshot':
                # Self-reported document visibility, never physical Windows foreground.
                # Only a complete known pair is meaningful; never keep arbitrary headers.
                self.client_state_seen=(client_phase in ('bootstrap','follow') and
                                        client_visibility in ('hidden','visible'))
                self.client_hidden=self.client_state_seen and client_visibility=='hidden'
                self.client_bootstrap=self.client_state_seen and client_phase=='bootstrap'
                if self.client_state_seen:
                    if self.client_bootstrap:self.bootstrap_gets+=1
                    else:self.follow_gets+=1
                snapshot=snapshot if isinstance(snapshot,dict) else {}
                data=snapshot.get('data')
                self.data_seen=isinstance(data,dict) and type(data.get('schema')) is int and data['schema']==1
                log=snapshot.get('service_log')
                self.log_seen=False;self.log_rows=0
                if isinstance(log,dict) and log.get('state') in ('live','catching_up'):
                    stamp=log.get('observed_unix');rows=log.get('rows')
                    if (type(stamp) in (float,int) and math.isfinite(stamp) and
                            0<=time.time()-stamp<=10 and isinstance(rows,list) and len(rows)<=120):
                        self.log_seen=True;self.log_rows=len(rows)

    def live_delivered(self):
        with self.lock:self.live_frames+=1;self.last_live=time.monotonic()

    def status(self):
        with self.lock:
            now=time.monotonic()
            out={'available':True,'broker_age_s':round(now-self.started,3),'live_frames':self.live_frames,'live_age_s':round(now-self.last_live,3) if self.last_live else -1}
            for kind,n in self.counts.items():
                out[kind+'_gets']=n
                out[kind+'_age_s']=round(now-self.last[kind],3) if kind in self.last else -1
            out.update(snapshot_data_seen=self.data_seen,snapshot_service_log_seen=self.log_seen,
                       snapshot_service_log_rows=self.log_rows,snapshot_bootstrap_gets=self.bootstrap_gets,
                       snapshot_follow_gets=self.follow_gets,snapshot_client_state_seen=self.client_state_seen,
                       snapshot_client_hidden=self.client_hidden,snapshot_client_bootstrap=self.client_bootstrap)
            return out


_CRED=struct.Struct('3i')
_ACK_COUNTS={'live_frames','page_gets','geometry_gets','snapshot_gets','snapshot_service_log_rows','snapshot_bootstrap_gets','snapshot_follow_gets'}
_ACK_AGES={'live_age_s','broker_age_s','page_age_s','geometry_age_s','snapshot_age_s'}
_ACK_FLAGS={'available','snapshot_data_seen','snapshot_service_log_seen','snapshot_client_state_seen','snapshot_client_hidden','snapshot_client_bootstrap'}


def control_address(uid=None):
    return '\0mishka-web-desk-'+str(os.getuid() if uid is None else uid)


def _address_bytes(address):
    return os.fsencode(address) if isinstance(address,str) else address


def _reply_address_ok(peer,uid):
    prefix=b'\0mishka-web-desk-status-'+str(uid).encode()+b'-'
    peer=_address_bytes(peer)
    return (isinstance(peer,bytes) and peer.startswith(prefix) and len(peer)==len(prefix)+32
            and all(c in b'0123456789abcdef' for c in peer[len(prefix):]))


def _same_uid(ancillary,flags,uid):
    if flags & (socket.MSG_TRUNC|socket.MSG_CTRUNC):return False
    creds=[_CRED.unpack(value) for level,typ,value in ancillary
           if level==socket.SOL_SOCKET and typ==socket.SCM_CREDENTIALS and len(value)==_CRED.size]
    return len(creds)==1 and creds[0][1]==uid


def _control_packet(action,scope):
    if action not in ('status','open','ensure','retire') or not isinstance(scope,str) or len(scope)!=32 or any(c not in '0123456789abcdef' for c in scope):
        raise ValueError('invalid observer scope')
    return ('v2:'+scope+':'+action).encode('ascii')


def control_once(control,receipt,launch,*,scope=ROOT_SCOPE,ensure=None,begin_retire=None,shutdown=None):
    """Fixed same-user observer channel. Scope is not a secret or a credential.

    Old/unscoped commands cannot open or retire a new observer. All actions
    require an authenticated local sender, exact scope and a bounded reply.
    """
    msg,anc,flags,peer=control.recvmsg(64,socket.CMSG_SPACE(_CRED.size))
    uid=os.getuid()
    if not _same_uid(anc,flags,uid) or not _reply_address_ok(peer,uid):return
    try:prefix,claimed,action=msg.decode('ascii').split(':')
    except (ValueError,UnicodeError):return
    try:packet=_control_packet(action,claimed)
    except ValueError:return
    if prefix!='v2' or msg!=packet:return
    matched=hmac.compare_digest(claimed,scope)
    retiring=False
    if action=='status':
        result=receipt.status() if matched else {'available':False}
    elif action=='open':
        result={'accepted':bool(matched and launch())}
    elif action=='ensure':
        result={'accepted':bool(matched and ensure is not None and ensure())}
    else:
        retiring=bool(matched and begin_retire is not None and shutdown is not None and begin_retire())
        result={'accepted':retiring}
    try:control.sendto(json.dumps(result,allow_nan=False,separators=(',',':')).encode('ascii'),peer)
    finally:
        # Once the exact owner accepted retirement, complete it even if the
        # local caller exits before reading the acknowledgement.
        if retiring:shutdown()


def _validate_receipt(value):
    # Even a same-user response is restricted to fixed numerical/boolean fields.
    if not isinstance(value,dict) or set(value)!=_ACK_COUNTS|_ACK_AGES|_ACK_FLAGS:return False
    return (all(type(value[k]) is bool for k in _ACK_FLAGS) and value['available']
            and all(type(value[k]) is int and 0<=value[k]<2**53 for k in _ACK_COUNTS)
            and all(type(value[k]) in (int,float) and math.isfinite(value[k]) and -1<=value[k]<2**53 for k in _ACK_AGES)
            and value['snapshot_service_log_rows']<=120
            and value['snapshot_bootstrap_gets']+value['snapshot_follow_gets']<=value['snapshot_gets']
            and (value['snapshot_client_state_seen'] or
                 not (value['snapshot_client_hidden'] or value['snapshot_client_bootstrap'])))


def _request_control(action,scope,address=None,timeout=2):
    try:
        uid=os.getuid();address=control_address(uid) if address is None else address
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as response:
            response.settimeout(timeout)
            response.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
            response.bind('\0mishka-web-desk-status-'+str(uid)+'-'+secrets.token_hex(16))
            response.sendto(_control_packet(action,scope),address)
            body,anc,flags,peer=response.recvmsg(4096,socket.CMSG_SPACE(_CRED.size))
            if not _same_uid(anc,flags,uid) or _address_bytes(peer)!=_address_bytes(address):return None
            return json.loads(body)
    except (OSError,ValueError,TypeError,AttributeError,OverflowError):return None


def request_status(address=None,timeout=2,scope=ROOT_SCOPE):
    """Read only this exact installed observer; never bind its service address."""
    result=_request_control('status',scope,address,timeout)
    return result if _validate_receipt(result) else {'available':False}


def watch_status(address=None,scope=ROOT_SCOPE,timeout=2):
    """Fixed read-only companion check-in; no authentication token or content.

    A missing/status-denied response is NOT absence. Only a short successful
    bind of this exact per-UID singleton address proves vacancy at this instant.
    The actual broker launch still competes atomically for that same address.
    """
    address=control_address() if address is None else address
    out=dict(v=1,broker='unknown',browser='unknown',follow_age_s=None,live_age_s=None)
    try:_control_packet('status',scope)
    except ValueError:return out
    receipt=request_status(address=address,scope=scope,timeout=timeout)
    if _validate_receipt(receipt):
        out['broker']='own_responding'
        if not receipt['page_gets'] or not receipt['snapshot_follow_gets']:
            out['browser']='no_follow'
        elif (receipt['snapshot_client_state_seen'] and not receipt['snapshot_client_bootstrap']
                and receipt['snapshot_age_s']>=0):
            out['browser']='hidden' if receipt['snapshot_client_hidden'] else 'visible'
            out['follow_age_s']=receipt['snapshot_age_s']
        if receipt['live_frames'] and receipt['live_age_s']>=0:
            out['live_age_s']=receipt['live_age_s']
        return out
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as guard:
            guard.bind(address)
            out['broker']='singleton_absent'
    except OSError as e:
        import errno
        if e.errno==errno.EADDRINUSE:out['broker']='occupied_or_unresponsive'
    return out


def request_action(action,scope=ROOT_SCOPE,address=None,timeout=2):
    if action not in ('open','ensure','retire'):return False
    value=_request_control(action,scope,address,timeout)
    return isinstance(value,dict) and set(value)=={'accepted'} and value['accepted'] is True


def request_retirement(scope=ROOT_SCOPE,address=None,timeout=12):
    """Gracefully retire the acknowledged scoped broker, then prove release.

    No PID enumeration, process signal, browser close, or stand control. A
    legacy, foreign or already absent observer is never guessed or killed.
    """
    address=control_address() if address is None else address
    if not request_action('retire',scope,address):return False
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as guard:
            try:guard.bind(address);return True
            except OSError as e:
                import errno
                if e.errno!=errno.EADDRINUSE:return False
        time.sleep(.1)
    return False


def fresh_launch_feed(snapshot,wall=None):
    """Current authenticated own-checkout engineering telemetry, not /ready.

    Source.read verifies the installed profile token and exact checkout scope.
    Feed supplies same-host observation ages; cached/unknown/future samples
    never open a desktop. The engine may still be warming or degraded.
    """
    if not isinstance(snapshot,dict):return False
    data=snapshot.get('data')
    if not isinstance(data,dict) or type(data.get('schema')) is not int or data['schema']!=1:return False
    if not all(isinstance(data.get(k),dict) for k in ('pipeline','capture','hid','writer','usb')):return False
    stamp=data.get('sampled_unix');ages=[snapshot.get(k) for k in ('snapshot_age_s','data_age_s')]
    if not all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=6 for v in ages):return False
    now=time.time() if wall is None else wall
    return type(stamp) in (int,float) and math.isfinite(stamp) and 0<=now-stamp<=6


def endpoint_ready(server):
    """Authenticated loopback probe of serving broker; never browser delivery.

    Unlike a bound socket or scheduled task state, this proves the handler can
    return a fresh read-only engineering sample. The cookie stays local/in
    memory, no stand token or ticket in arguments, URLs or logs.
    """
    conn=None
    try:
        conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=1.5)
        conn.request('GET','/launch-readiness',headers={'Cookie':'desk_session='+server.key,'Cache-Control':'no-cache'})
        res=conn.getresponse();raw=res.read(129)
        return res.status==200 and len(raw)<=128 and json.loads(raw)=={'schema':1,'usable':True}
    except (OSError,ValueError,TypeError,http.client.HTTPException):return False
    finally:
        if conn is not None:conn.close()


class DisplayRecovery:
    """Single-window intent and bounded backoff; no native I/O or focus here.

    Authenticated browser follow requests are the heartbeat. A live page can
    truthfully report unavailable backend or slow SSE; never reload it just
    because a clinical model, fast stream, or USB is degraded. Hidden pages
    remain under explicit desktop ownership rather than stealing focus.
    """
    GRACE=20.;BACKOFF=(2.,5.,10.,20.,45.)
    def __init__(self):
        self.tries=0;self.due=0.;self.attempt=None;self.follow_floor=0;self.page_floor=0;self.require_page=False;self.seen=False;self.ack_persisted=False;self.ack_due=0.
    def browser_alive(self,receipt):
        age=receipt.get('snapshot_age_s',-1)
        ok=(receipt.get('page_gets',0)>0 and receipt.get('snapshot_client_state_seen') is True
            and receipt.get('snapshot_client_bootstrap') is False and receipt.get('snapshot_follow_gets',0)>self.follow_floor
            and (not self.require_page or receipt.get('page_gets',0)>self.page_floor)
            and type(age) in (int,float) and math.isfinite(age) and 0<=age<=12)
        if ok:self.seen=True;self.tries=0;self.attempt=None;self.require_page=False;self.due=0.
        return ok
    def needs_ack(self,now,receipt):
        return self.browser_alive(receipt) and not self.ack_persisted and now>=self.ack_due
    def recorded_ack(self,now,ok):
        self.ack_persisted=bool(ok);self.ack_due=now+5.
    def needs_probe(self,now,receipt,explicit=False):
        if self.browser_alive(receipt) and not explicit:return False
        if self.seen and receipt.get('snapshot_client_hidden') is True and not explicit:return False
        return now>=self.due
    def choose(self,now,receipt,ready,explicit=False):
        if not self.needs_probe(now,receipt,explicit):return None
        if not ready:
            self.due=now+self.BACKOFF[min(self.tries,len(self.BACKOFF)-1)];self.tries+=1
            return None
        if explicit and now>=self.due:return 'explicit'
        if explicit:return None
        if self.attempt is None and not self.seen:return 'automatic'
        return 'recover'
    def attempted(self,now,receipt,action):
        # Never count an earlier authenticated browser's heartbeat as proof of
        # the newly launched app. Reuse/restore needs a new follow, a launch
        # also needs a fresh authenticated document response.
        self.follow_floor=receipt.get('snapshot_follow_gets',0)
        self.page_floor=receipt.get('page_gets',0)
        self.require_page=action=='launched'
        self.attempt=now;self.ack_persisted=False;self.ack_due=0.
        self.due=now+max(self.GRACE,self.BACKOFF[min(self.tries,len(self.BACKOFF)-1)])
        self.tries+=1


class Desk(http.server.ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    def __init__(self,feed,port=PORT,live=None):
        self.live=live
        self.geometry=load_geometry();self.feed=feed;self.key=secrets.token_urlsafe(32);self.ticket=None;self.until=0;self.lock=threading.Lock();self.receipt=Receipt()
        self.window_epoch=secrets.token_hex(16);self.window_lock=threading.Lock()
        super().__init__(('127.0.0.1',port),Handler)
    def grant(self):
        with self.lock:self.ticket=secrets.token_urlsafe(32);self.until=time.monotonic()+70;return self.ticket
    def take(self,v):
        with self.lock:
            if not self.ticket or time.monotonic()>=self.until or not hmac.compare_digest(self.ticket,v):return False
            self.ticket=None;self.until=0;return True

class Handler(http.server.BaseHTTPRequestHandler):
    server_version='MishkaDesk'
    def log_message(self,*a):pass
    def safe_host(self):return self.headers.get('Host','')=='127.0.0.1:'+str(self.server.server_port)
    def session(self):
        c=http.cookies.SimpleCookie()
        try:c.load(self.headers.get('Cookie',''))
        except http.cookies.CookieError:return False
        return 'desk_session' in c and hmac.compare_digest(c['desk_session'].value,self.server.key)
    def out(self,status,body=b'',typ='text/plain; charset=utf-8',extra=None):
        self.send_response(status);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers();self.wfile.write(body)
    def stream_live(self):
        live=self.server.live
        if live is None or not live.subscribe():self.out(503);return
        self.connection.settimeout(2)
        try:
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Connection','close')
            self.end_headers();self.wfile.flush()
            seq=-1;had_sample=False
            while True:
                current,sample,running=live.wait(seq)
                if not running:return
                if sample is not None and current!=seq:
                    packet=b'data: '+json.dumps(sample,separators=(',',':'),allow_nan=False).encode('ascii')+b'\n\n'
                    self.wfile.write(packet);self.wfile.flush();had_sample=True
                    self.server.receipt.live_delivered()
                elif sample is None and (current!=seq or had_sample):
                    self.wfile.write(b'data: {"live_error":"Realtime feed unavailable"}\n\n');self.wfile.flush();had_sample=False
                else:
                    self.wfile.write(b': keepalive\n\n');self.wfile.flush()
                seq=current
        except (OSError,ValueError,TypeError):pass
        finally:live.unsubscribe();self.close_connection=True

    def do_GET(self):
        if not self.safe_host():self.out(403);return
        if not self.session():
            # Native loopback transport preflight sees only the nonsecret
            # current broker identity and 401; no readiness, credentials or data.
            extra={'X-Desk-Transport':self.server.window_epoch} if self.path=='/launch-readiness' else None
            self.out(401,b'Open the local Mishka Server Desk launcher.',extra=extra);return
        if self.path=='/launch-readiness':
            if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none'):self.out(403);return
            # Internal readiness probe must not increment actual browser receipt counters.
            files=('index.html','desk.css','desk.js','topology.js','device.js','service-view.js')
            usable=all((HERE/f).is_file() for f in files) and fresh_launch_feed(self.server.feed.read())
            self.out(200,json.dumps({'schema':1,'usable':bool(usable)},separators=(',',':')).encode('ascii'),'application/json');return
        if self.path=='/live':
            if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none'):self.out(403);return
            self.stream_live();return
        if self.path=='/device-geometry':
            if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none'):self.out(403);return
            if self.server.geometry is None:self.server.geometry=load_geometry()
            if self.server.geometry is None:self.out(503,b'Private display kit unavailable');return
            self.out(200,json.dumps(self.server.geometry,ensure_ascii=True,allow_nan=False,separators=(',',':')).encode(),'application/json');self.server.receipt.delivered('/device-geometry');return
        if self.path=='/snapshot':
            if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none'):self.out(403);return
            snapshot=self.server.feed.read()
            self.out(200,json.dumps(snapshot,ensure_ascii=True,allow_nan=False,separators=(',',':')).encode(),'application/json')
            phase=self.headers.get_all('X-Desk-Client-Phase',[])
            visibility=self.headers.get_all('X-Desk-Client-Visibility',[])
            self.server.receipt.delivered('/snapshot',snapshot,phase[0] if len(phase)==1 else None,
                                          visibility[0] if len(visibility)==1 else None);return
        files={'/':('index.html','text/html; charset=utf-8'),'/desk.css':('desk.css','text/css; charset=utf-8'),'/desk.js':('desk.js','application/javascript; charset=utf-8'),'/topology.js':('topology.js','application/javascript; charset=utf-8'),'/device.js':('device.js','application/javascript; charset=utf-8'),'/service-view.js':('service-view.js','application/javascript; charset=utf-8')}
        item=files.get(self.path)
        if not item:self.out(404);return
        self.out(200,(HERE/item[0]).read_bytes(),item[1])
        if self.path=='/':self.server.receipt.delivered('/')
    def do_POST(self):
        # The private local launch page navigates a POST. Stand credentials never enter the browser.
        if self.path!='/unlock' or not self.safe_host() or self.headers.get('Origin') not in ('null',None):
            self.out(403);return
        try:size=int(self.headers.get('Content-Length','0'))
        except ValueError:size=-1
        if not 16<=size<=128 or self.headers.get('Content-Type','').split(';')[0]!='application/x-www-form-urlencoded':self.out(400);return
        try:v=urllib.parse.parse_qs(self.rfile.read(size).decode('ascii'),strict_parsing=True).get('ticket',[''])[0]
        except (ValueError,UnicodeError):v=''
        if not self.server.take(v):self.out(403);return
        # A 303 from a local file keeps Chromium's cross-site redirect chain and suppresses
        # a freshly issued Strict cookie. A local landing document starts a same-origin GET.
        self.out(200,b'<!doctype html><meta charset=utf-8><meta http-equiv=refresh content="0;url=/"><a href="/">Open monitor</a>',
                 'text/html; charset=utf-8',{'Set-Cookie':'desk_session='+self.server.key+'; Path=/; HttpOnly; SameSite=Strict'})

# The native helper is deliberately separate from the HTTP routes and from
# the clinical Boot task. Native argv contains fixed source + nonsecret scope.
def window_context():
    cmd=Path('/mnt/c/Windows/System32/cmd.exe')
    proc=subprocess.run([str(cmd),'/d','/c','echo %LOCALAPPDATA%'],cwd='/mnt/c',stdout=subprocess.PIPE,timeout=4,check=True)
    loc=proc.stdout.decode('utf-8','replace').strip()
    if not loc or not loc.lower().startswith('c:\\users\\'):raise RuntimeError('No interactive Windows user profile')
    def convert(flag,p):
        return subprocess.check_output(['wslpath',flag,str(p)],text=True,timeout=3).strip()
    root=Path(convert('-u',loc))/'MishkaServerDesk'
    dest=root/'launch';profile=root/'Browser'
    if any(p.is_symlink() for p in (root,dest,profile)):raise RuntimeError('Observer directory is a link')
    browsers=['/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe','/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe','/mnt/c/Program Files/Google/Chrome/Application/chrome.exe']
    exe=next((x for x in browsers if Path(x).is_file()),None)
    if not exe:raise RuntimeError('No Edge or Chrome app window available')
    return root,dest,profile,convert('-w',exe),convert('-w',profile)


def run_window_helper(req):
    src=HERE/'window_open.py'
    if src.is_symlink() or not src.is_file():raise RuntimeError('Native observer helper unavailable')
    with src.open('rb') as f:raw=f.read(131073)
    if len(raw)>131072 or not raw.startswith(b'"""Native, scoped browser app window lease'):
        raise RuntimeError('Unexpected native observer source')
    proc=subprocess.run(['/mnt/c/Windows/py.exe','-3','-I','-u','-',json.dumps(req,ensure_ascii=True,separators=(',',':'))],
        input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd='/mnt/c',timeout=14,check=True)
    if len(proc.stdout)>8192:raise RuntimeError('Unexpected native observer receipt')
    result=json.loads(proc.stdout.decode('utf-8-sig'))
    if not isinstance(result,dict) or not isinstance(result.get('action'),str):raise RuntimeError('Invalid native observer receipt')
    return result


def lease_valid(lease,exe,profile):
    return native_lease_valid(lease,exe,profile)


def read_window_file(path,limit):
    try:
        # Fixed owner-local files only. Nonregular files/links are not receipts.
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    except FileNotFoundError:return None
    with os.fdopen(fd,'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):raise RuntimeError('Observer receipt is not a regular file')
        raw=f.read(limit+1)
    if len(raw)>limit:raise RuntimeError('Observer receipt is too large')
    return raw


def load_window_lease(root,exe,profile):
    raw=read_window_file(root/'window-lease.json',4096)
    if raw is None:return None
    def unique(rows):
        out={}
        for k,v in rows:
            if k in out:raise ValueError('Duplicate observer lease key')
            out[k]=v
        return out
    lease=json.loads(raw,object_pairs_hook=unique)
    if not lease_valid(lease,exe,profile):raise RuntimeError('Observer lease is not recognized')
    return lease


def save_window_lease(root,lease,exe,profile):
    if not lease_valid(lease,exe,profile):raise RuntimeError('Invalid observer scope receipt')
    path=root/'window-lease.json'
    if path.is_symlink():raise RuntimeError('Observer lease is a link')
    fd,name=tempfile.mkstemp(prefix='.window-lease-',dir=root)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(lease,f,ensure_ascii=True,allow_nan=False,separators=(',',':'));f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        with contextlib.suppress(FileNotFoundError):Path(name).unlink()


def prelease_proof(root,req):
    """Optional one-time installation receipt, never supplied over HTTP."""
    path=root/'prelease-proof.json'
    raw=read_window_file(path,1024)
    if raw is None:return None
    p=json.loads(raw)
    if not isinstance(p,dict) or set(p)!={'pid','creation','setup_before','setup_after'}:
        raise RuntimeError('Unrecognized prelease proof')
    if not all(type(p[k]) is int and 0<p[k]<limit for k,limit in (('pid',2**32),('creation',2**64))):
        raise RuntimeError('Unrecognized prelease process')
    if not all(type(p[k]) in (int,float) and math.isfinite(p[k]) for k in ('setup_before','setup_after')) or not 0<p['setup_after']-p['setup_before']<=900:
        raise RuntimeError('Unrecognized setup interval')
    # SSH may not see this HWND. Probe *inside this existing interactive broker*
    # for the independently identified PID only, returning no titles or argv.
    probe=run_window_helper(dict(req,**p,action='probe-adoption'))
    hwnd=probe.get('hwnd')
    if probe.get('action')!='identified' or type(hwnd) is not int or not 0<hwnd<2**64:
        return None
    outcome=run_window_helper(dict(req,**p,hwnd=hwnd,action='adopt'))
    lease=outcome.get('lease')
    if outcome.get('action')!='adopted' or not lease_valid(lease,req['exe'],req['profile']) or lease['pid']!=p['pid'] or lease['creation']!=p['creation'] or lease['epoch']!='prelease-adopted' or not lease['confirmed']:
        return None
    save_window_lease(root,lease,req['exe'],req['profile'])
    # Lease persisted first. A failed cleanup does not permit another adoption.
    with contextlib.suppress(OSError,RuntimeError):
        if read_window_file(path,1024)==raw:path.unlink()
    return lease


def persist_browser_ack(server):
    """Durable *restriction* after real successful browser document/follow.

    This is not a new PID/window identity or clinical readiness proof. A prior
    authenticated app must never later qualify for the special unconfirmed
    unknown-title recovery just because a new broker resets receipt counters.
    """
    receipt=server.receipt.status();age=receipt.get('snapshot_age_s',-1)
    if (not receipt.get('page_gets') or not receipt.get('snapshot_follow_gets')
            or receipt.get('snapshot_client_state_seen') is not True or receipt.get('snapshot_client_bootstrap') is not False
            or type(age) not in (int,float) or not 0<=age<=12):return False
    with server.window_lock:
        root,_,_,exe,prof=window_context();lease=load_window_lease(root,exe,prof)
        if lease is None or lease['epoch']!=server.window_epoch or lease['pid']<=0:return False
        # Persist the restrictive ack irrespective of native title visibility.
        updated={**{k:v for k,v in lease.items() if k!='pending'},'acknowledged':True}
        if not lease['confirmed']:
            try:
                result=run_window_helper(dict(exe=exe,profile=prof,epoch=server.window_epoch,action='prepare',intent='confirm',lease=lease))
                proof=result.get('lease')
                if (result.get('action')=='present' and lease_valid(proof,exe,prof) and proof['confirmed']
                        and all(proof[k]==lease[k] for k in ('pid','creation','epoch'))):updated={**proof,'acknowledged':True}
            except (OSError,ValueError,TypeError,RuntimeError,subprocess.SubprocessError):pass
        if updated!=lease:save_window_lease(root,updated,exe,prof)
        return True


def bootstrap_markup(port,ticket):
    # One-time broker ticket (not stand credential); no URL token, no external
    # scripts or network destination. The native app starts only after the
    # broker's own authenticated readiness check.
    return '<!doctype html><meta charset="utf-8"><title>Mishka · Engineering — connecting</title><meta name="referrer" content="no-referrer"><form method="post" action="http://127.0.0.1:%d/unlock"><input type="hidden" name="ticket" value="%s"><button>Open monitor</button></form><script>document.forms[0].submit()</script>'%(port,ticket)


def launch_windows(server,intent='explicit'):
    # Every explicit show is serialized, including initial start. HTTP serving
    # proceeds independently so Chromium can authenticate and render its title.
    with server.window_lock:
        root,dest,profile,exe,prof=window_context()
        root.mkdir(parents=True,exist_ok=True)
        lease=load_window_lease(root,exe,prof)
        # A nonempty pre-lease Chromium profile is not proof of no open window.
        # Adopt the exact previously recorded HWND once, not every Chrome PID.
        req=dict(exe=exe,profile=prof,epoch=server.window_epoch)
        if intent!='explicit':req['intent']=intent
        if intent=='recover':
            receipt=server.receipt.status()
            req['allow_unconfirmed_unknown']=bool(receipt['broker_age_s']>=DisplayRecovery.GRACE
                and all(receipt[k]==0 for k in ('page_gets','geometry_gets','snapshot_gets','live_frames')))
        if lease is None and profile.exists() and any(profile.iterdir()):
            lease=prelease_proof(root,req)
            if lease is None:return {'action':'untracked'}
        decision=run_window_helper(dict(req,action='prepare',lease=lease))
        action=decision['action']
        if action!='launch':
            if decision.get('lease') is not None:save_window_lease(root,decision['lease'],exe,prof)
            return decision
        dest.mkdir(exist_ok=True);profile.mkdir(exist_ok=True)
        fd,name=tempfile.mkstemp(prefix='open-',suffix='.html',dir=dest)
        def clean():
            with contextlib.suppress(OSError):Path(name).unlink()
        t=threading.Timer(75,clean);t.daemon=True;t.start()
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(bootstrap_markup(server.server_port,server.grant()))
        path=subprocess.check_output(['wslpath','-w',name],text=True,timeout=3).strip()
        uri='file:///'+urllib.parse.quote(path.replace('\\','/'),safe='/:')
        # Reserve uncertainty before spawning: a crash/timeout must never
        # cause the next explicit show to create another unproven app window.
        reuse=decision.get('reuse')
        if reuse is not None and not lease_valid(reuse,exe,prof):raise RuntimeError('Invalid prior observer receipt')
        recovery=decision.get('recovery') is True
        if recovery and (reuse is not None or native_recovery_prior(lease,exe,prof,server.window_epoch,time.time()) is None):
            raise RuntimeError('Invalid vacancy recovery receipt')
        # Preserve the exact observed prior receipt inside a distinct zero-PID
        # reservation; never turn its confirmed bit into a fictitious pending PID.
        prior=lease.get('pending',{}).get('prior') if lease is not None and 'pending' in lease else lease if lease is not None and lease['pid']>0 else None
        pending=dict(marker=WINDOW_MARKER,pid=0,creation=0,exe=exe,profile=prof,epoch=server.window_epoch,launched=time.time(),confirmed=False,
                     pending=dict(attempt=secrets.token_hex(16),prior=prior))
        save_window_lease(root,pending,exe,prof)
        launch_req=dict(req,action='launch',uri=uri,reuse=reuse)
        if recovery:launch_req['recover_lease']=lease
        result=run_window_helper(launch_req)
        if load_window_lease(root,exe,prof)!=pending:raise RuntimeError('Observer reservation changed')
        receipt=result.get('lease')
        if result.get('action') in ('transport-unavailable','unverified-session','helper-busy','recovery-unverified','unverified-scope','unknown-window','rejected'):
            # Explicit native pre-spawn denial only. Restore the exact
            # previous receipt (including an older pending marker), not a
            # synthesized confirmed reuse. Ambiguous results retain reservation.
            if receipt is not None and receipt!=reuse and receipt!=lease:raise RuntimeError('Unverified pre-spawn receipt')
            if lease is not None:save_window_lease(root,lease,exe,prof)
            else:(root/'window-lease.json').unlink()
        elif receipt is not None:
            if (result.get('action')!='launched' or not lease_valid(receipt,exe,prof) or receipt['epoch']!=server.window_epoch or receipt['pid']<=0 or 'pending' in receipt):
                raise RuntimeError('Unverified new observer receipt')
            if not receipt['confirmed']:
                # Native PID+birth alone means a real process exists, not that
                # its browser followed. Keep prior provenance until title/ack.
                if 'acknowledged' in receipt:raise RuntimeError('Unexpected native acknowledgement')
                receipt={**receipt,'pending':pending['pending']}
            elif prior is not None and prior.get('acknowledged') is True and all(receipt[k]==prior[k] for k in ('pid','creation')):
                # Same actual Chromium process, new app epoch: retain the
                # previous authenticated-client restriction, not a new ack.
                receipt={**receipt,'acknowledged':True}
            save_window_lease(root,receipt,exe,prof)
        return result


def adopt_windows_window(pid,creation,hwnd,before,after):
    """Owner-only, explicit migration. No enumeration or UI action."""
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as guard:
        # Never race a current broker's persisted lease or a live show.
        guard.bind(control_address())
        root,_,_,exe,prof=window_context()
        if load_window_lease(root,exe,prof) is not None:raise RuntimeError('Observer already has a lease')
        result=run_window_helper(dict(action='adopt',exe=exe,profile=prof,epoch='prelease-adopted',
            pid=pid,creation=creation,hwnd=hwnd,setup_before=before,setup_after=after))
        if result['action']!='adopted' or result.get('lease') is None:return False
        save_window_lease(root,result['lease'],exe,prof)
        return True


def primary_or_signal(scope=ROOT_SCOPE,automatic=False):
    # Per-user kernel namespace, independent of HTTP. Trigger relaunch without distributing a web credential.
    if not hasattr(socket,'AF_UNIX'):raise RuntimeError('Start from WSL')
    s=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM);addr=control_address()
    s.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
    try:s.bind(addr);s.settimeout(1);return s
    except OSError as e:
        import errno
        s.close()
        if e.errno!=errno.EADDRINUSE:raise
        if not request_action('ensure' if automatic else 'open',scope,addr):raise RuntimeError('Observer scope mismatch or legacy broker; retire the exact old observer first')
        return None

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--installed',action='store_true')
    mode.add_argument('--status',action='store_true',help='Read fixed delivery counts from this exact installed observer')
    mode.add_argument('--watch-status',action='store_true',help='Read exact singleton check-in for the Windows companion')
    mode.add_argument('--retire',action='store_true',help='Explicitly retire only this installed observer (not the clinical server)')
    mode.add_argument('--adopt-window',nargs=5,metavar=('PID','FILETIME','HWND','SETUP_BEFORE','SETUP_AFTER'),help='One-time exact pre-lease observer adoption; broker must be stopped')
    parser.add_argument('--automatic',action='store_true',help='Managed display: no periodic foreground steal')
    args=parser.parse_args(argv)
    if args.automatic and not args.installed:parser.error('--automatic requires --installed')
    if args.adopt_window:
        try:
            a=args.adopt_window
            ok=adopt_windows_window(int(a[0]),int(a[1]),int(a[2]),float(a[3]),float(a[4]))
        except (OSError,ValueError,TypeError,RuntimeError,subprocess.SubprocessError):ok=False
        print('adopted' if ok else 'not adopted')
        return 0 if ok else 2
    if args.watch_status:
        print(json.dumps(watch_status(),allow_nan=False,separators=(',',':')))
        return 0
    if args.status:
        result=request_status()
        print(json.dumps(result,allow_nan=False))
        return 0 if result['available'] else 2
    if args.retire:
        ok=request_retirement()
        print('retired' if ok else 'retirement not confirmed')
        return 0 if ok else 2
    try:control=primary_or_signal(automatic=args.automatic)
    except (OSError,RuntimeError):
        print('Observer unavailable: existing broker scope mismatch or legacy protocol',file=sys.stderr)
        return 2
    if control is None:return 0
    from scripts.stand_desk import Source, Host, WindowsHost
    from deploy.clinical.boot import profile
    token=profile()['STAND_ACCESS_TOKEN']
    try:
        from scripts.desk_service_log import ServiceLog
        log=ServiceLog.installed()
    except (ImportError,OSError,RuntimeError,ValueError):
        log=None
    feed=Feed(Source(18025,token,scope=ROOT_SCOPE),WindowsHost(),Host(True),log)
    live=LiveFeed(LiveSource(18025,token,ROOT_SCOPE));srv=Desk(feed,live=live)
    open_gate=threading.Lock();retiring=threading.Event();wake=threading.Event();explicit=threading.Event();policy=DisplayRecovery()
    if not args.automatic:explicit.set()
    def schedule_open():
        if retiring.is_set():return False
        explicit.set();wake.set();return True
    def ensure_open():
        if retiring.is_set():return False
        wake.set();return True
    def listen():
        while not feed.stop.is_set():
            try:control_once(control,srv.receipt,schedule_open,ensure=ensure_open,begin_retire=begin_retire,shutdown=srv.shutdown)
            except (TimeoutError,OSError,RuntimeError,subprocess.SubprocessError):pass
    def monitor():
        while not feed.stop.is_set() and not retiring.is_set():
            now=time.monotonic();receipt=srv.receipt.status();manual=explicit.is_set()
            if policy.needs_ack(now,receipt) and open_gate.acquire(blocking=False):
                ok=False
                try:
                    if retiring.is_set():return
                    ok=persist_browser_ack(srv)
                except (OSError,ValueError,TypeError,RuntimeError,subprocess.SubprocessError):pass
                finally:policy.recorded_ack(time.monotonic(),ok);open_gate.release()
            if policy.needs_probe(now,receipt,manual):
                intent=policy.choose(now,receipt,endpoint_ready(srv),manual)
                if intent and open_gate.acquire(blocking=False):
                    action='unavailable'
                    try:
                        if retiring.is_set():return
                        if manual:explicit.clear()
                        action=launch_windows(srv,intent=intent).get('action','unavailable')
                    except (OSError,ValueError,TypeError,RuntimeError,subprocess.SubprocessError):pass
                    finally:
                        policy.attempted(time.monotonic(),receipt,action);open_gate.release()
            wake.wait(1);wake.clear()
    def begin_retire():
        # No interruption of an exact native window/lease transaction.
        if retiring.is_set() or not open_gate.acquire(blocking=False):return False
        retiring.set();wake.set();return True
    feed.start();live.start()
    monitor_thread=threading.Thread(target=monitor,name='desk-display-recovery',daemon=True)
    try:
        monitor_thread.start()
        threading.Thread(target=listen,daemon=True).start()
        srv.serve_forever()
    finally:
        live.close();feed.close();wake.set();srv.server_close();monitor_thread.join(16)
        if live.thread is not None:live.thread.join(2)
        # Let our own read-only workers unwind before the shared observer
        # control address becomes available to another checkout.
        if feed.thread is not None:feed.thread.join(4)
        if feed.aux_thread is not None:feed.aux_thread.join(2)
        t=feed.windows.thread
        if t is not None:t.join(5)
        control.close()
if __name__=='__main__':raise SystemExit(main())
