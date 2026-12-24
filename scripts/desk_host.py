"""Optional persistent, read-only Windows telemetry relay for a WSL terminal."""
import contextlib
import json
import math
import os
import selectors
from pathlib import Path
import subprocess
import threading
import time

SHELL="/mnt/c/Windows/py.exe"

def collector_source():
    """Only the fixed, authorized source from the current installed checkout.

    Windows UNC access to the WSL filesystem is not guaranteed in a scheduled
    logon/SSH context. Stream the identical ordinary Python sampler over stdin;
    no source argument, externally supplied text, network, or search path is used.
    """
    src=Path(__file__).resolve().parents[1]/"deploy/clinical/desk_windows.py"
    if src.is_symlink() or not src.is_file():raise ValueError("collector source unavailable")
    with src.open("rb") as f:raw=f.read(131073)
    if len(raw)>131072 or not raw.startswith(b'"""MISHKA engineering desk: Windows-native'):
        raise ValueError("unexpected collector source")
    compile(raw,"<MISHKA-collector>","exec")
    return raw

def collector_command():
    return [SHELL,"-3","-I","-u","-","collect"]



class WindowsHost:
    # PDH sends one bounded sample every two seconds. A blocked interop pipe
    # or suspended native sampler is not a permanent source of last values.
    IDLE_TIMEOUT=15.
    RETRY_DELAY=2.
    LINE_LIMIT=32768

    def __init__(self):
        self.lock=threading.Lock()
        self.closed=threading.Event()
        self.latest=None
        self.proc=None
        self.thread=None
        self.n=0

    def start(self):
        if not os.access(SHELL, os.X_OK): return
        with self.lock:
            if self.thread is not None or self.closed.is_set():return
            self.thread=threading.Thread(target=self._run,daemon=True)
            self.thread.start()

    def _sample_line(self,line):
        try:
            d=json.loads(line.decode("utf-8-sig"))
            if isinstance(d,dict) and d.get("v")==1:
                with self.lock:
                    self.latest=(time.monotonic(), d)
                    self.n+=1
                return True
        except (ValueError,TypeError,UnicodeError):pass
        return False

    def _relay(self,p,raw):
        # The WSL py.exe bridge owns ordinary POSIX pipes. Nonblocking I/O
        # makes both source delivery and the output heartbeat bounded; never
        # spawn a second collector while the old exact Popen is still ours.
        deadline=time.monotonic()+self.IDLE_TIMEOUT
        offset=0;buf=bytearray();dropping=False
        with selectors.DefaultSelector() as sel:
            infd=p.stdin.fileno();outfd=p.stdout.fileno()
            os.set_blocking(infd,False);os.set_blocking(outfd,False)
            sel.register(infd,selectors.EVENT_WRITE);sel.register(outfd,selectors.EVENT_READ)
            while not self.closed.is_set():
                remain=deadline-time.monotonic()
                if remain<=0:return
                for key,_ in sel.select(min(remain,.5)):
                    if key.fd==infd:
                        try:nwrite=os.write(infd,raw[offset:offset+32768])
                        except BlockingIOError:continue
                        if nwrite<=0:return
                        offset+=nwrite
                        if offset>=len(raw):
                            sel.unregister(infd);p.stdin.close()
                    else:
                        try:chunk=os.read(outfd,self.LINE_LIMIT)
                        except BlockingIOError:continue
                        if not chunk:return
                        for i,part in enumerate(chunk.split(b"\n")):
                            if i:
                                if not dropping and self._sample_line(bytes(buf)):
                                    deadline=time.monotonic()+self.IDLE_TIMEOUT
                                buf.clear();dropping=False
                            if not dropping:
                                if len(buf)+len(part)>self.LINE_LIMIT:
                                    buf.clear();dropping=True
                                else:buf.extend(part)

    @staticmethod
    def _finish_process(p):
        for stream in (p.stdin,p.stdout):
            if stream is not None:
                with contextlib.suppress(OSError):stream.close()
        if p.poll() is None:
            with contextlib.suppress(OSError):p.terminate()
            try:p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Exact subprocess we created, never a PID search or an
                # unrelated native process. The monitor can exit independently.
                with contextlib.suppress(OSError):p.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):p.wait(timeout=2)

    def _run(self):
        try:
            raw=collector_source()
        except (OSError,ValueError,SyntaxError): return
        while not self.closed.is_set():
            p=None
            try:
                p=subprocess.Popen(collector_command(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,stdin=subprocess.PIPE)
                with self.lock:self.proc=p
                self._relay(p,raw)
            except (OSError,subprocess.SubprocessError):pass
            finally:
                if p is not None:self._finish_process(p)
                with self.lock:
                    # No old sample can masquerade as an active sampler.
                    self.latest=None
                    if self.proc is p and (p is None or p.poll() is not None):self.proc=None
            if p is not None and p.poll() is None:
                # An unconfirmed termination must not multiply native
                # samplers. Leave this source unavailable, with no guesses.
                return
            self.closed.wait(self.RETRY_DELAY)

    def sample(self):
        with self.lock: return self.n,self.latest

    def ready_to_replace(self):
        # Call only after close; never replace a sampler until the exact
        # old subprocess and worker have both finished.
        with self.lock:
            return self.closed.is_set() and (self.thread is None or not self.thread.is_alive()) and (self.proc is None or self.proc.poll() is not None)

    def close(self):
        self.closed.set()
        with self.lock: p=self.proc
        if p and p.poll() is None:
            with contextlib.suppress(OSError): p.terminate()


def win_lines(d, now, histories, width, spark, qty):
    rows=[("title"," Host instruments"),("rule","WINDOWS   /   WDDM engine occupancy, physical adapters")]
    if not d or now-d[0]>12:
        return rows+[("warn","  No fresh Windows counters."),("dim","  Run on the stand through Windows Terminal / WSL interop.")]
    sample=d[1]
    rows.append(("metric",f"  CPU {qty(sample.get('cpu'),'%')}    RAM {qty(sample.get('used_mib'),' MiB')} / {qty(sample.get('total_mib'),' MiB')}"))
    rows.append(("dim", "  CPU "+spark(histories.get(("host","cpu"),()),min(24,width//4),100)+
                 "  RAM "+spark(histories.get(("host","ram"),()),min(24,width//4),max(1,sample.get("total_mib") or 1))))
    adapters=sample.get("adapters",[])
    # DXGI also enumerates Microsoft's software rasterizer. It is not a GPU.
    for adapter in (a for a in adapters if a.get("vendor")!=0x1414):
        aid=str(adapter.get("id",""))
        if not all(c in "0123456789abcdefABCDEF:x_" for c in aid): continue
        model=str(adapter.get("name") or aid)
        model="".join(ch for ch in model if ch.isascii() and ch.isprintable())[:45]
        rows.append(("rule", f"GPU   {model}    dedicated {qty(adapter.get('dedicated_mib'),' MiB')} / {qty(adapter.get('capacity_mib'),' MiB')}"))
        capacity=adapter.get("capacity_mib")
        if type(capacity) in (float,int) and capacity>0:
            rows.append(("dim",f"  VRAM trend          {spark(histories.get((aid,'dedicated_mib'),()),min(38,max(4,width-43)),capacity)}"))
        for k,label in (("g3d","3D"),("compute","Compute/CUDA"),("copy","Copy")):
            seq=histories.get((aid,k),())
            valid=[v for v in seq if type(v) in (float,int) and math.isfinite(v)]
            high=max(valid) if valid else None
            rows.append(("meter",f"  {label:<13}{qty(adapter.get(k),'%'):>5}  {spark(seq,min(38,max(4,width-43)),100)}    peak {qty(high,'%')}"))
    if not sample.get("adapters"):
        rows.append(("dim","  No WDDM engine rows. Missing counters do not mean 0% load."))
    rows.append(("rule","NETWORK   /   physical Windows interfaces"))
    interfaces=sample.get("interfaces",[])
    for nic in (n for n in interfaces if n.get("up")):
        if type(nic.get("id")) is not int: continue
        def rate(key):
            v=nic.get(key)
            return qty(v/1024 if type(v) in (int,float) else None," KiB/s",1)
        rows.append(("body",f"  IF {nic['id']:<4} {'link up' if nic.get('up') else 'link down':<10}  RX {rate('rx_bps'):>12}   TX {rate('tx_bps'):>12}"))
        sr=histories.get((str(nic["id"]),"rx_bps"),())
        st=histories.get((str(nic["id"]),"tx_bps"),())
        peak=max((v for v in (*sr,*st) if type(v) in (float,int)), default=0)
        if peak: rows.append(("dim",f"  RX {spark(sr,min(16,width//5),peak)}   TX {spark(st,min(16,width//5),peak)}   scale {peak/1024:.0f} KiB/s"))
    down=[str(n["id"]) for n in interfaces if n.get("up") is False and type(n.get("id")) is int]
    if down: rows.append(("dim","  Link down: IF "+", ".join(down)))
    if not sample.get("interfaces"):
        rows.append(("dim", "  No physical interfaces." if sample.get("net_known") else "  Adapter counters unavailable."))
    rows.append(("dim",f"  Windows sample {max(0,now-d[0]):.1f}s ago. Link up is not Internet reachability."))
    return rows
