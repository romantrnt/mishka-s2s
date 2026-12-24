"""Optional persistent, read-only Windows telemetry relay for a WSL terminal."""
import contextlib
import json
import math
import os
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
    def __init__(self):
        self.lock=threading.Lock()
        self.closed=threading.Event()
        self.latest=None
        self.proc=None
        self.n=0

    def start(self):
        if not os.access(SHELL, os.X_OK): return
        threading.Thread(target=self._run,daemon=True).start()

    def _run(self):
        try:
            raw=collector_source()
        except (OSError,ValueError,SyntaxError): return
        while not self.closed.is_set():
            try:
                with subprocess.Popen(collector_command(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,stdin=subprocess.PIPE) as p:
                    with self.lock:
                        self.proc=p
                    if self.closed.is_set(): p.terminate(); return
                    # Python executes stdin as a script only after EOF. Bytes are
                    # identical to the validated source, not a quoted code argument.
                    try:
                        p.stdin.write(raw)
                        p.stdin.flush()
                    finally:
                        p.stdin.close()
                    for line in p.stdout:
                        if self.closed.is_set(): break
                        if len(line)>32768: continue
                        try:
                            d=json.loads(line.decode("utf-8-sig"))
                            if isinstance(d,dict) and d.get("v")==1:
                                with self.lock:
                                    self.latest=(time.monotonic(), d)
                                    self.n+=1
                        except (ValueError,TypeError,UnicodeError): pass
            except (OSError,subprocess.SubprocessError): pass
            finally:
                with self.lock: self.proc=None
            self.closed.wait(8)

    def sample(self):
        with self.lock: return self.n,self.latest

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
