#!/usr/bin/env python3
"""Read-only engineering desk. Python standard library. Run with --help."""
from __future__ import annotations

import argparse
from collections import deque
import contextlib
import datetime as dt
import getpass
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
try:
    from .desk_host import WindowsHost, win_lines
    from .desk_terminal import overview, log_detail, Styled, hid_levels, hid_reader, hid_edge, recovery_attention, age_current_observations, rebase_pipeline_ages, raw_transport_view, raw_transport_readout, identity_view, identity_detail
    from .desk_service_log import ServiceLog
except ImportError:  # standalone scripts/stand_desk.py
    from desk_host import WindowsHost, win_lines
    from desk_terminal import overview, log_detail, Styled, hid_levels, hid_reader, hid_edge, recovery_attention, age_current_observations, rebase_pipeline_ages, raw_transport_view, raw_transport_readout, identity_view, identity_detail
    from desk_service_log import ServiceLog

UNKNOWN = "—"
ROLES = ("hid", "audio", "lighting", "rfid")
PAGES = ("Signal", "Device", "Events", "Host", "Overview", "Log")
GRAD = "▁▂▃▄▅▆▇█"
CHANNELS = ("7 digit", "7 fill", "6 digit", "6 fill", "6 bear", "6 comp", "5 fill", "5 digit",
            "4 digit", "4 fill", "3 fill", "3 digit", "2 digit", "2 fill", "1 fill", "1 digit", "7 comp", "7 sky")


def finite(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def text(x):
    if x is None:
        return UNKNOWN
    # Never allow terminal escapes, controls or bidi override in a rendered field.
    return "".join(c for c in str(x) if c.isascii() and c.isprintable())[:100] or UNKNOWN


def qty(x, unit="", precision=0):
    return f"{x:.{precision}f}{unit}" if finite(x) else UNKNOWN


def when(x):
    return qty(x, "s", 1)


def db(rms):
    if not finite(rms):
        return None
    return max(-72., 20*math.log10(max(1.e-12, rms)))


def meter(rms, width):
    level = db(rms)
    if level is None:
        return "·"*width+"   not measured"
    n = round(min(1., (72+level)/72)*width)
    caption = "≤−72" if level == -72 else f"{level:.1f}"
    return "▓"*n+"░"*(width-n)+f"   {caption} dBFS"


def spark(samples, width, maximum=1):
    values = list(samples)[-width:]
    return " "*(width-len(values))+"".join("·" if not finite(v) else
                   GRAD[min(7, int(min(1, v/maximum)*7))] for v in values)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Source:
    def __init__(self, port, token, *, scope=None):
        self.scope = scope
        self.url = f"http://127.0.0.1:{port}/stand/telemetry"
        self.token = token
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.last_sample_stamp = None
        self.last_sample_seen = None

    def read(self):
        req = urllib.request.Request(self.url, headers={"x-stand-token": self.token}, method="GET")
        try:
            with self.client.open(req, timeout=1.5) as response:
                raw = response.read(32769)
            if len(raw) > 32768:
                return None, "payload limit"
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("schema") != 1:
                return None, "incompatible feed"
            actual_scope=data.pop("checkout_scope",None)
            if self.scope is not None and actual_scope!=self.scope:
                return None, "stand checkout mismatch"
            for k in ("pipeline","capture","hid","writer","usb"):
                if not isinstance(data.get(k), dict):
                    return None, "incomplete feed"
            stamp=data.get("sampled_unix")
            if finite(stamp):
                now=time.monotonic()
                if stamp!=self.last_sample_stamp:
                    self.last_sample_stamp,self.last_sample_seen=stamp,now
                elif self.last_sample_seen is not None and now-self.last_sample_seen>6:
                    return None,"source sample stale"
            return data, None
        except urllib.error.HTTPError as e:
            return None, {401:"credential rejected",403:"access denied",404:"feed not installed",
                          503:"service not ready"}.get(e.code, "HTTP "+str(e.code))
        except (ValueError, TypeError, OSError, urllib.error.URLError, TimeoutError):
            return None, "endpoint unavailable"


class HardwareOrder:
    """Observer-only floor shared by slow/archive and latest hardware lanes."""
    def __init__(self):
        self.floor = None
        self.clock = None
        self.recovery_at = None

    def select(self, sample, receipt, *, mono=None, wall=None):
        mono = time.monotonic() if mono is None else mono
        wall = time.time() if wall is None else wall
        if self.clock and abs((wall-self.clock[0])-(mono-self.clock[1])) > 1.:
            self.floor = None
            self.recovery_at = mono
        self.clock = (wall, mono)
        if sample is None:
            return None
        stamp = sample.get("sampled_unix")
        fresh = (finite(stamp) and -.25 <= wall-stamp <= 6.5 and finite(receipt)
                 and (self.recovery_at is None or receipt >= self.recovery_at))
        if fresh and (self.floor is None or stamp >= self.floor):
            self.floor = stamp
            self.recovery_at = None
            return sample
        # Archive remains available, but must never reassert old current levels.
        usb = {r: {**v, "fresh": False, "bound": None}
               for r,v in sample.get("usb",{}).items() if isinstance(v,dict)}
        raw=raw_transport_view(sample.get('hid'),None,stale=True)
        return {**sample, "hardwareAwaiting": True, "boot": None, "mode": None, "handset": None,
                "hid": {"status": None, "level_source": None, "level_status": "unavailable",
                        "pressed": None, "cached_pressed": None, "reader_alive": None,
                        "read_attempt_age_s": None, "last_raw_edge": None,**({'raw_transport':raw} if raw else {})},
                "led": None, "writer": {"ready": None}, "capture": {}, "usb": usb,
                "usb_host_recovery": {}, "identity": identity_view({})}


def merge_desk_sources(base,fast):
    """Fast head has its own stamp; inherited archive event rows retain theirs."""
    base=base or {}
    old,new=base.get('sampled_unix'),fast.get('sampled_unix')
    offset=new-old if finite(new) and finite(old) and 0<=new-old<=6.5 else None
    archived=rebase_pipeline_ages(base.get('pipeline'),offset,event_rows_only=True)
    return {**base,**fast,"identity":identity_view(fast),
            "pipeline":{**archived,**fast.get("pipeline",{})}}


class History:
    def __init__(self):
        self.service_log = None
        self.fast_state = None
        self.samples = deque(maxlen=80)
        self.edges = deque(maxlen=28)
        self.previous = None
        self.last = None
        self.last_ok = None
        self.source_age_at = None; self.source_age_mono = None
        self.error = "connecting"
        self.windows = None
        self.win_id = 0
        self.graphs = {}

    def source_age(self,now):
        if self.last is None or self.source_age_at is None or self.source_age_mono is None or self.last_ok is None:return None
        return self.source_age_at+max(0.,now-self.source_age_mono)

    def current(self,now):
        if self.last is None:return None
        elapsed=self.source_age(now)
        selected=age_current_observations(self.last,elapsed) if elapsed is not None else self.last
        if elapsed is None:
            raw=raw_transport_view(selected.get('hid'),None,stale=True)
            if raw:selected={**selected,'handset':None,'hid':{**(selected.get('hid') or {}),'raw_transport':raw,'level_status':'unavailable','pressed':None}}
        return {**selected,'pipeline':rebase_pipeline_ages(selected.get('pipeline'),elapsed)}

    def add_windows(self, seq, sample):
        if sample is None or seq == self.win_id: return
        self.win_id,self.windows = seq,sample
        data=sample[1]
        values={("host","cpu"):data.get("cpu"), ("host","ram"):data.get("used_mib")}
        for a in data.get("adapters",[]):
            for k in ("g3d","compute","copy","dedicated_mib"): values[(a["id"],k)] = a.get(k)
        for nic in data.get("interfaces",[]):
            for k in ("rx_bps","tx_bps"): values[(str(nic["id"]),k)] = nic.get(k)
        for key in list(self.graphs):
            if key not in values: del self.graphs[key]
        for k,v in values.items():
            self.graphs.setdefault(k,deque(maxlen=32)).append(v)

    def update(self, d, error, now):
        if error or d is None:
            if self.error is None:
                self.edges.appendleft((now, "link lost · device state unknown"))
            self.last, self.error, self.previous = None, error or "offline", None
            self.source_age_at=None;self.source_age_mono=None
            self.samples.append(None)
            return
        if self.previous is None:
            self.edges.appendleft((now, "feed connected · snapshot acquired"))
        def role_state(row):
            if row.get('fresh') is False:return 'stale'
            if row.get('observed')=='present':return 'bound' if row.get('bound') is True else 'present_unbound'
            return row.get('observed')
        roles={r:role_state(d.get('usb',{}).get(r,{}) or {}) for r in ROLES}
        if self.previous is not None:
            for r in ROLES:
                if self.previous[r] != roles[r]:
                    self.edges.appendleft((now, f"{r.upper():8} {text(self.previous[r])} → {text(roles[r])}"))
        self.previous = roles
        self.last, self.last_ok, self.error = d, now, None
        stamp=d.get('sampled_unix')
        age=time.time()-stamp if finite(stamp) else None
        self.source_age_at=max(0.,age) if age is not None and -.25<=age<=6.5 else None
        self.source_age_mono=time.monotonic() if self.source_age_at is not None else None
        level = db(d["capture"].get("rms"))
        self.samples.append(None if level is None else min(1.,(level+72)/72))


class Host:
    """Terminal-host statistics, deliberately not attributed to the remote HTTP endpoint."""
    def __init__(self, gpu=False):
        self.prev = None
        self.gpu = gpu
        self.gpu_line = UNKNOWN
        self.gpu_refresh = -100.
        self.sys_line = UNKNOWN

    def read(self, now):
        usage, ram = None, UNKNOWN
        try:
            c = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
            idle, total = c[3]+c[4], sum(c)
            if self.prev is not None:
                i,t = self.prev
                if total>t: usage = max(0.,min(100.,100*(1-(idle-i)/(total-t))))
            self.prev = (idle,total)
            m = {v[0].rstrip(":"): int(v[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                 if (v:=line.split())[0].startswith(("MemTotal:","MemAvailable:"))}
            ram=f"{(m['MemTotal']-m['MemAvailable'])/1048576:.1f}/{m['MemTotal']/1048576:.1f} GiB"
        except (OSError,ValueError,IndexError,KeyError):
            pass
        self.sys_line = f"CPU {qty(usage,'%')}    RAM {ram}"
        if self.gpu and now-self.gpu_refresh>=5:
            self.gpu_refresh = now
            self.gpu_line = UNKNOWN
            exe = next((p for p in ("/usr/lib/wsl/lib/nvidia-smi","/usr/bin/nvidia-smi") if os.access(p,os.X_OK)),None)
            if exe:
                try:
                    r=subprocess.run([exe,"--query-gpu=index,utilization.gpu,memory.used,memory.total,clocks.current.graphics",
                                      "--format=csv,noheader,nounits"],capture_output=True,timeout=1,check=True)
                    i,u,used,cap,mhz = (int(v.strip()) for v in r.stdout.decode("ascii").splitlines()[0].split(","))
                    self.gpu_line=f"GPU {i} busy {u}%    {mhz} MHz    VRAM {used/1024:.1f}/{cap/1024:.1f} GiB"
                except (OSError,ValueError,IndexError,subprocess.SubprocessError):
                    pass
        return self.sys_line + ("    "+self.gpu_line if self.gpu else "    GPU off (--gpu)")


def raster(values):
    if not isinstance(values,list) or len(values)!=40: return UNKNOWN
    return "".join("·" if not finite(n) or n==0 else "░" if n==1 else "▒" if n<4 else "▓" if n<8 else "█" for n in values)


def trace_lines(p):
    t = p.get("times_ms",{})
    result=[("metric", "  ┌── MIC   frame ingress"),
            ("dim",    "  │"),
            ("metric", f"  ├─ VAD → ASR    result          {qty(t.get('asr'),' ms')}"),
            ("metric", f"  ├─ LLM          first token     {qty(t.get('ttft'),' ms')}"),
            ("metric", f"  ├─ TTS          first chunk     {qty(t.get('ttfa'),' ms')}"),
            ("metric", f"  └─ PCM          host start      {qty(t.get('host_play'),' ms')}"),
            ("dim",    "     PCM ≠ sound at receiver")]
    return result


def view(h, page, cols, rows, host="", now=None, scroll=0, paused=False):
    now = time.monotonic() if now is None else now
    if page==4:
        return overview(h,cols,rows,host,now,paused)
    if page==5:
        return log_detail(h,cols,rows,paused,scroll)
    width=max(16, cols-2)
    height=max(4, rows)
    snapshot = h.current(now)
    stale = h.last_ok is not None and now-h.last_ok > 4
    live = snapshot is not None and not stale
    status = "PAUSED · held snapshot" if paused else ("FEED LIVE" if live else ("FEED STALE" if stale and snapshot else "FEED OFFLINE"))
    line=lambda label, val: ("body",f"  {label:<16}{val}")
    # Fit the evidence status first: a narrow terminal must still say OFFLINE.
    brand = " MISHKA   SERVER"
    if len(brand) + 1 + len(status) > width:
        brand = " MISHKA"
    if len(brand) + 1 + len(status) > width:
        status = "PAUSED" if paused else status.removeprefix("FEED ")
    base = [("accent",brand + status.rjust(max(len(status) + 1, width - len(brand)))),
            ("nav", "O overview   "+"   ".join(f"{key} {x.upper()}" if n==page else f"{key} {x.lower()}" for n,(key,x) in enumerate(zip("VDEH",PAGES[:4])))+"   L log")]
    body=[]
    if page==3:
        body=win_lines(h.windows,now,h.graphs,width,spark,qty)
        body += [("rule","TERMINAL HOST   WSL when launched on the stand"),("dim","  "+host)]
    elif not live:
        body=[("warn", "  "+text(h.error or "no fresh sample")),
              ("body","  No live handset, LED or inference values."),("dim","  Automatic reconnect · no commands sent")]
    else:
        d=snapshot; p=d["pipeline"]; c=d["capture"]; w=d["writer"]; inp=d["hid"]
        tasks=p.get("tasks",{})
        if page==0:
            s = "Physical" if d.get("runtime")=="physical" else text(d.get("runtime"))
            body += [("title",f" {s}   /   {text(d.get('mode'))}"),
                     ("dim",f"  Handset {text(d.get('handset'))}    Boot {text(d.get('boot'))}    Active tasks {qty(tasks.get('active_tasks'))}"),
                     ("rule","VOICE PATH   "+text(p.get("trace"))+" trace   "+text(p.get("outcome"))+
                       f"   {qty(p.get('observed_pairs'))}/{qty(p.get('expected_pairs'))} intervals"+
                       (", opened "+when(p.get("trace_age_s"))+" ago" if finite(p.get("trace_age_s")) else ""))]
            path=trace_lines(p)
            lanes=p.get("activity") or {}
            matrix=[("rule","EVENTS   20 seconds, oldest to newest")]
            for k,lab in (("asr","ASR done"),("llm","LLM chunk"),("tts","TTS start"),("pcm","PCM ready"),("play","Playback")):
                lane=lanes.get(k)
                matrix.append(("meter",f"{lab:<11}{raster(lane)}  {sum(lane) if isinstance(lane,list) else UNKNOWN}"))
            matrix.append(("dim","One cell = 500ms; density = event count."))
            if width>=108:
                col=max(45,width-59)
                for (left,l),(right,r) in zip(path,matrix):
                    body.append((left,l[:col].ljust(col)+"│ "+r))
            else:
                body+=path+matrix
            body+= [("dim",f"  {text(p.get('edge'))}   {when(p.get('edge_age_s'))} ago    Last LLM {qty(p.get('gen_tok_s'),' tok/s',1)}"
                          +f"    Queue {qty(tasks.get('queued_chunks'),' chunks / ')+qty(tasks.get('queued_bytes'),' B')}"),
                    ("rule","AUDIO   dBFS   "+text(c.get("source")))]
            for label,key in (("IN","rms"),("AEC","clean_rms"),("REF","ref_rms")):
                body.append(("meter",f"  {label:<6}{meter(c.get(key),max(6,min(38,width-25)))}"))
            body += [("dim",f"  Input history     "+spark(h.samples,min(50,max(6,width-22)))),
                     ("rule","CAPTURE HOST"),
                     ("body",f"  Callback {when(c.get('heartbeat_s'))} ago    Frames {qty(c.get('frames'))}    Queue drops {qty(c.get('drops'))}")]
        elif page==1:
            body += [("title"," Device bus"),("dim","  USB discovery / binding, last observed by the stand"),
                     ("rule","ROLE          DISCOVERY                 BINDING")]
            for r in ROLES:
                role=d["usb"].get(r,{})
                bind=role.get("bound")
                stale_role=role.get("fresh") is False
                seen=("stale "+when(role.get("age_s"))) if stale_role and finite(role.get("age_s")) else UNKNOWN if stale_role else text(role.get("observed"))
                body.append(("warn" if stale_role else "body",f"  {r.upper():12}{seen:26}"+("bound" if bind is True and not stale_role else "not bound" if bind is False and not stale_role else UNKNOWN)))
            body.append(("body","  Identity "+identity_detail(d)))
            recovery=d.get("usb_host_recovery") or {}
            if recovery.get("state") in {"checking","retry"}:
                rr=recovery.get("roles",{})
                body += [("warn",f"  Windows attach: {text(recovery.get('state'))}  attempt {qty(recovery.get('attempt'))}  retry {when(recovery.get('retry_in_s'))}"),
                         ("dim","  "+"  ".join(f"{r}: {text(rr.get(r))}" for r in ROLES))]
            for role, detail in recovery_attention(recovery):body.append(("warn","  ATTENTION "+role+"  "+detail))
            if d.get("hardwareAwaiting") is True:body.append(("warn","  Awaiting newer hardware observation"))
            keys,level_status,_=hid_levels(inp)
            body += [("rule","HANDSET & KEYPAD"),line("Hook",text(d.get("handset"))),line("HID",level_status),
                     ("body","  "+keys),("dim","  "+hid_reader(inp)),("dim","  "+hid_edge(inp)),
                     ("dim",f"  Press {qty(inp.get('raw_presses'))}   Release {qty(inp.get('raw_releases'))}   Errors {qty(inp.get('errors'))}")]
            raw=raw_transport_readout(inp)
            if raw:
                body+= [("rule","RAW transport · actual source observation, not whole readiness"),("body","  "+raw[0]+"  "+raw[2]),("dim","  "+raw[3])]
            body.append(("rule","LIGHTING   desired channel values, not measured light"))
            cells=d.get("led") or []
            for row in range(0,18,6 if width>=100 else 4):
                step=6 if width>=100 else 4
                body.append(("meter","  "+"  ".join(
                    f"{'█' if v==1 else '░' if v==0 else '?'} {j:02} {CHANNELS[j]:7}"
                    for j,v in enumerate(cells[row:row+step],row) if j<18)))
            body += [("dim",f"  UART   pending {qty(w.get('pending_batches'))}   written {qty(w.get('written_batches'))}   failed {qty(w.get('failed_batches'))}"),
                     ("dim",f"  Generation {qty(w.get('generation'))}   dropped {qty(w.get('dropped_batches'))}")]
        else:
            body += [("title"," Event desk"),("rule","INFERENCE   measured intervals; some overlap")]
            finer=p.get("optional_ms") or {}
            for key,lab in (("dispatch","LLM request → dispatch"),("token","Dispatch → first token"),
                            ("terminal","First token → clean terminal"),("validation","First spoken validation")):
                body.append(("body", f"  {lab:<34}{qty(finer.get(key),' ms')}"))
            body += [("rule","PIPELINE   recent technical events, newest first")]
            tail=p.get("tail") or []
            body += [line(when(age_s)+" ago",text(ev)) for ev,age_s in reversed(tail)]
            if not tail: body.append(("dim","  No matching pipeline events in the bounded window."))
            body += [("rule","COUNTS   bounded window; not lifetime totals")]
            counts=p.get("counts") or {}
            for k in sorted(counts, key=lambda x:-counts[x])[:8]:
                body.append(("body",f"  {text(k):24}{qty(counts[k]):>6}"))
            body += [("rule","USB & LINK CHANGES   observed while this desk was open")]
            body += [line(when(now-ts)+" ago",msg) for ts,msg in list(h.edges)[:12]]
        if h.windows and now-h.windows[0] <= 12:
            wc=h.windows[1]; adapters=wc.get("adapters") or []
            three=[a.get("g3d") for a in adapters if a.get("vendor")==0x10de and finite(a.get("g3d"))]
            body += [("rule","HOST   Windows"),("dim",f"  CPU {qty(wc.get('cpu'),'%')}   RAM {qty(wc.get('used_mib'),' MiB')}   NVIDIA 3D {qty(max(three) if three else None,'%')}    [H] full counters")]
        else:
            body += [("rule","TERMINAL HOST   WSL when launched on the stand"),("dim","  "+host)]
    lim=max(1,height-len(base)-2); offset=min(max(0,scroll),max(0,len(body)-lim))
    footer=("dim",f" Q quit   O overview   V/D/E/H details   L log   J/K scroll   P pause       {offset+1}–{min(offset+lim,len(body))}/{len(body)}")
    output=base+[("dim","─"*width)]+body[offset:offset+lim]+[footer]
    return [(kind,s[:width]) for kind,s in output[:height]]


PALETTE={"accent":"1;38;5;255","title":"1;97","rule":"38;5;250","body":"37","metric":"97","meter":"38;5;250","warn":"38;5;215","nav":"1;37","dim":"38;5;246"}


def paint(lines,color):
    return "\n".join((s.ansi() if isinstance(s,Styled) else f"\033[{PALETTE[k]}m{s}\033[0m") if color else s for k,s in lines)


@contextlib.contextmanager
def keyboard():
    if os.name=="nt":
        import msvcrt
        def read(timeout):
            if msvcrt.kbhit(): return msvcrt.getwch()
            time.sleep(timeout)
            return ""
        yield read
        return
    import select, termios, tty
    fd=sys.stdin.fileno(); old=termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield lambda wait: os.read(fd,1).decode("ascii",errors="ignore") if select.select([fd],[],[],wait)[0] else ""
    finally:
        termios.tcsetattr(fd,termios.TCSADRAIN,old)


def desk_key(key, page, scroll, paused, paused_at, now):
    """Only deliberate desk controls; phone HID digits and Space are inert."""
    maps = {'v':0, 'd':1, 'e':2, 'h':3, 'o':4, '0':4, '\x1b':4, 'l':5}
    k = key.lower() if isinstance(key, str) else ''
    if k in ('q','\x03'):
        return page,scroll,paused,paused_at,True
    if k in maps:
        page,scroll=maps[k],0
    elif k in ('j','k'):
        scroll=max(0,min(4096 if page==5 else 100,scroll+(1 if k=='j' else -1)))
    elif k=='p':
        paused=not paused;paused_at=now if paused else None
    return page,scroll,paused,paused_at,False


def main(argv=None):
    cmd=argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--port",type=int,default=18025,help="loopback stand port; SSH tunnel also supported")
    cmd.add_argument("--installed",action="store_true",help="load validated credentials of this installed WSL stand")
    cmd.add_argument("--single",action="store_true",help="only one automatic desk for this WSL user")
    cmd.add_argument("--once",action="store_true",help="print one plain-text frame and exit")
    cmd.add_argument("--gpu",action="store_true",help="sample terminal-host nvidia-smi at most once per 5s (automatic on installed stand)")
    cmd.add_argument("--no-color",action="store_true")
    cmd.add_argument("--view",choices=[s.lower() for s in PAGES],default="overview",help="overview opens the combined display; other views show expanded individual diagnostics")
    args=cmd.parse_args(argv)
    if not 1<=args.port<=65535: cmd.error("invalid port")
    if args.installed and args.port != 18025: cmd.error("installed credentials require stand port 18025")
    singleton=None
    if args.single and os.name=="posix":
        import socket
        singleton=socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            # Linux abstract socket: no file, and always released at process exit.
            singleton.bind("\0mishka-server-desk-"+str(os.getuid()))
        except OSError as exc:
            import errno
            if exc.errno==errno.EADDRINUSE: return 0
            raise
    token=os.environ.get("STAND_ACCESS_TOKEN","");scope=None
    if args.installed:
        # Never pass credentials in an argument, URL or debug message.
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        try:
            from deploy.clinical.boot import profile
            from app.foundation.desk_scope import checkout_scope
            token=profile()["STAND_ACCESS_TOKEN"];scope=checkout_scope()
        except (ImportError,RuntimeError,ValueError,KeyError,OSError):
            cmd.exit(2,"Installed stand profile unavailable. Use a protected loopback tunnel or run as the stand user.\n")
    if not token:
        if not sys.stdin.isatty(): cmd.exit(2,"No terminal for credential prompt.\n")
        token=getpass.getpass("Stand credential (hidden): ")
    if not token: cmd.exit(2,"Missing credential.\n")
    source=Source(args.port,token,scope=scope)
    h, page, host=History(),PAGES.index(args.view.capitalize()),Host(args.gpu or args.installed)
    service=ServiceLog.installed() if args.installed else ServiceLog()
    once=args.once or not(sys.stdin.isatty() and sys.stdout.isatty())
    windows=WindowsHost()
    if not once or args.view in ("host","overview"): windows.start()
    if once:
        if args.view in ("host","overview") and os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop"):
            deadline=time.monotonic()+12
            while windows.sample()[1] is None and time.monotonic()<deadline: time.sleep(.1)
            h.add_windows(*windows.sample())
        windows.close()
        d,err=source.read(); now=time.monotonic(); h.update(HardwareOrder().select(d,now),err,now)
        h.service_log=service.poll()
        print(paint(view(h,page,shutil.get_terminal_size((120,40)).columns,56,host.read(now)),False))
        return 2 if err else 0
    bus=queue.Queue(maxsize=1); log_bus=queue.Queue(maxsize=1); stop=threading.Event()
    def follow_service():
        while not stop.is_set():
            sample=service.poll()
            try: log_bus.put_nowait(sample)
            except queue.Full:
                try: log_bus.get_nowait()
                except queue.Empty: pass
                try: log_bus.put_nowait(sample)
                except queue.Full: pass
            stop.wait(.5)
    # Independent of HTTP retries and only in the observer process.
    threading.Thread(target=follow_service,daemon=True).start()
    def poll():
        backoff=.5
        while not stop.is_set():
            d,err=source.read(); now=time.monotonic(); sample=(d,err,now,host.read(now))
            try: bus.put_nowait(sample)
            except queue.Full:
                try: bus.get_nowait()
                except queue.Empty: pass
                try: bus.put_nowait(sample)
                except queue.Full: pass
            backoff=min(5,backoff*1.6) if err else .5
            stop.wait(backoff)
    worker=threading.Thread(target=poll,daemon=True); worker.start()
    live=None;live_serial=-1;live_present=False;fast_receipt=0.;slow=(None,"connecting",0.)
    hardware_order=HardwareOrder()
    if args.installed and scope is not None:
        from scripts.desk_web.live_feed import LiveFeed, LiveSource
        live=LiveFeed(LiveSource(args.port,token,scope));live.subscribe();live.start()
    paused=False; paused_at=None; scroll=0; cached=None; local=""; color=not(args.no_color or "NO_COLOR" in os.environ)
    sys.stdout.write("\033[?1049h\033[?25l")
    try:
        with keyboard() as read:
            while True:
                page,scroll,paused,paused_at,quit=desk_key(read(.08),page,scroll,paused,paused_at,time.monotonic())
                if quit:break
                if not paused:
                    h.add_windows(*windows.sample())
                    try: h.service_log=log_bus.get_nowait()
                    except queue.Empty: pass
                    changed=False
                    try:
                        d,err,at,local=bus.get_nowait();slow=(d,err,at);changed=True
                    except queue.Empty: pass
                    if live is not None:
                        serial,fast,_=live.wait(live_serial,timeout=0)
                        had=fast is not None
                        if serial!=live_serial or had!=live_present:changed=True
                        if serial!=live_serial and had:fast_receipt=time.monotonic()
                        live_serial,live_present=serial,had
                        h.fast_state="realtime" if fast is not None else "slow fallback"
                        if changed:
                            d,err,at=slow
                            if fast is not None and (d is None or fast['sampled_unix']>=d.get('sampled_unix',0)):
                                merged=merge_desk_sources(d,fast)
                                h.update(hardware_order.select(merged,fast_receipt),None,fast_receipt)
                            else:h.update(hardware_order.select(d,at),err,at)
                    elif changed:
                        d,err,at=slow;h.update(hardware_order.select(d,at),err,at)
                width,height=shutil.get_terminal_size()
                view_now=paused_at if paused and paused_at is not None else time.monotonic()
                frame=paint(view(h,page,width,height,local,view_now,scroll,paused),color)
                if frame!=cached:
                    sys.stdout.write("\033[H"+"\033[K\r\n".join(frame.splitlines())+"\033[K\033[J");sys.stdout.flush()
                    cached=frame
    except KeyboardInterrupt:
        pass
    finally:
        stop.set(); windows.close()
        if live is not None:live.unsubscribe();live.close()
        sys.stdout.write("\033[0m\033[?25h\033[?1049l");sys.stdout.flush()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
