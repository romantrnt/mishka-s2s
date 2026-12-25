"""MISHKA engineering desk: Windows-native PDH / IP Helper instruments and optional logon companion.

Standard Python for Windows. No execution-policy changes or WMI polling.
A fixed read-only native task query is used only to verify an omitted default privilege.
"""
from __future__ import annotations

import argparse
import csv
import ctypes as C
from ctypes import wintypes as W
from collections import defaultdict
import io
import hashlib
import json
import ntpath
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import stat
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

DWORD=W.DWORD
U64=C.c_ulonglong
PDH_MORE_DATA=0x800007d2
ENGINE=re.compile(r'luid_(0x[\da-f]+_0x[\da-f]+)_phys_(\d+)_eng_(\d+)_engtype_(.+)$',re.I)
ADAPTER=re.compile(r'luid_(0x[\da-f]+_0x[\da-f]+)_phys_(\d+)$',re.I)


class Value(C.Structure):
    _fields_=[('status',DWORD),('value',C.c_double)]
class Item(C.Structure):
    _fields_=[('name',W.LPWSTR),('v',Value)]
class Memory(C.Structure):
    _fields_=[('length',DWORD),('load',DWORD)]+[(s,U64) for s in ('total','free','page','pagefree','virtual','vfree','vfreeex')]
class Guid(C.Structure):
    _fields_=[('blob',C.c_ubyte*16)]
class Luid(C.Structure):
    _fields_=[('lo',DWORD),('hi',W.LONG)]
class Desc(C.Structure):
    _fields_=[('name',W.WCHAR*128)]+[(s,DWORD) for s in ('vendor','device','subsys','revision')]+[
        ('vram',C.c_size_t),('system',C.c_size_t),('shared',C.c_size_t),('luid',Luid),('flags',DWORD)]


def adapter_names():
    """DXGI adapter LUID, invariant vendor ID and dedicated capacity for exact (not guessed) joins."""
    maps={}; factory=C.c_void_p()
    def call(ptr,i,ret,*argtypes):
        table=C.cast(ptr,C.POINTER(C.POINTER(C.c_void_p))).contents
        return C.WINFUNCTYPE(ret,C.c_void_p,*argtypes)(table[i])
    iid=Guid.from_buffer_copy(uuid.UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le)
    try:
        dx=C.WinDLL('dxgi'); factoryfn=dx.CreateDXGIFactory1
        factoryfn.argtypes=[C.POINTER(Guid),C.POINTER(C.c_void_p)]
        if factoryfn(C.byref(iid),C.byref(factory))!=0: return maps
        for i in range(16):
            p=C.c_void_p()
            if call(factory,12,W.LONG,DWORD,C.POINTER(C.c_void_p))(factory,i,C.byref(p))!=0: break
            try:
                d=Desc()
                if call(p,10,W.LONG,C.POINTER(Desc))(p,C.byref(d))==0:
                    key=f"0x{d.luid.hi & 0xffffffff:08x}_0x{d.luid.lo:08x}"
                    maps[key]=(d.name,d.vendor,d.vram//1048576)
            finally: call(p,2,DWORD)(p)
    except (AttributeError,OSError): pass
    finally:
        if factory: call(factory,2,DWORD)(factory)
    return maps


class Pdh:
    def __init__(self):
        dll=C.WinDLL('pdh')
        self.collect=dll.PdhCollectQueryData;self.collect.argtypes=[W.HANDLE]
        self.arr=dll.PdhGetFormattedCounterArrayW
        self.arr.argtypes=[W.HANDLE,DWORD,C.POINTER(DWORD),C.POINTER(DWORD),C.c_void_p]
        self.arr.restype=DWORD
        self.close=dll.PdhCloseQuery;self.close.argtypes=[W.HANDLE]
        self.q=W.HANDLE()
        op=dll.PdhOpenQueryW;op.argtypes=[W.LPCWSTR,C.c_size_t,C.POINTER(W.HANDLE)]
        if op(None,0,C.byref(self.q)): raise OSError("PDH query unavailable")
        add=dll.PdhAddEnglishCounterW;add.argtypes=[W.HANDLE,W.LPCWSTR,C.c_size_t,C.POINTER(W.HANDLE)]
        self.c={}
        for key,path in {'eng':r'\GPU Engine(*)\Utilization Percentage',
                         'mem':r'\GPU Adapter Memory(*)\Dedicated Usage'}.items():
            c=W.HANDLE()
            if add(self.q,path,0,C.byref(c))==0: self.c[key]=c
        self.collect(self.q)

    def vals(self,k):
        handle=self.c.get(k)
        if not handle:return []
        size,n=DWORD(),DWORD()
        # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100 avoids clipping shared counters before grouping.
        fmt=0x200|0x8000
        if self.arr(handle,fmt,C.byref(size),C.byref(n),None)!=PDH_MORE_DATA or not 0<size.value<=2_000_000: return []
        buf=C.create_string_buffer(size.value)
        if self.arr(handle,fmt,C.byref(size),C.byref(n),buf) or n.value*C.sizeof(Item)>size.value:return []
        items=C.cast(buf,C.POINTER(Item))
        return [(items[i].name,items[i].v.value) for i in range(n.value)
                if items[i].v.status in (0,1) and items[i].name and math.isfinite(items[i].v.value) and items[i].v.value>=0]


def classify(engines,mem,names):
    groups=defaultdict(float);ads={}
    def new(id,phys):
        model=names.get(id.lower(),(None,None,None))
        return ads.setdefault((id.lower(),phys),dict(id=id.lower()+':'+phys,name=model[0],vendor=model[1],capacity_mib=model[2],
                                                     g3d=None,compute=None,copy=None,dedicated_mib=None))
    for label,v in engines:
        m=ENGINE.search(label)
        if not m: continue
        luid,phys,e,kind=m.groups(); kind=kind.lower()
        new(luid,phys)
        g='g3d' if kind=='3d' else ('compute' if kind.startswith(('compute','cuda')) else 'copy' if kind.startswith('copy') else None)
        if g:groups[(luid.lower(),phys,e,g)]+=v
    for (id,ph,e,g),v in groups.items():
        a=ads[(id,ph)];a[g]=round(min(100,max(a[g] or 0,v)),1)
    for label,v in mem:
        m=ADAPTER.search(label)
        if m:new(*m.groups())['dedicated_mib']=round(v/1048576)
    return sorted(ads.values(),key=lambda x:(x.get('vendor')!=0x10de,-(x['dedicated_mib'] or 0),x['id']))


# RFC2863 interface structure used by GetIfTable2. Only physical ports and byte counts leave the process.
class IfRow(C.Structure):
    _fields_=[('luid',U64),('index',DWORD),('guid',Guid),('alias',W.WCHAR*257),('desc',W.WCHAR*257),
              ('addr_len',DWORD),('addr',C.c_ubyte*32),('permanent',C.c_ubyte*32)]+[
              (s,DWORD) for s in ('mtu','type','tunnel','media','physmedia','access','direction')]+[
              ('flags',C.c_ubyte),('oper',DWORD),('admin',DWORD),('media_state',DWORD),('network',Guid),('connect',DWORD)]+[
              (s,U64) for s in ('txspeed','rxspeed','inoctets','inucast','innucast','indiscard','inerrors','inunknown',
               'inucastoct','inmulti','inbc','outoctets','outucast','outnucast','outdiscard','outerrors',
               'outucastoct','outmulti','outbc','outqlen')]
class IfTable(C.Structure):
    _fields_=[('n',DWORD),('rows',IfRow*1)]


class Host:
    def __init__(self):
        self.pdh=Pdh();self.names=adapter_names()
        self.prev=None;self.network={};self.k=C.WinDLL('kernel32');self.iph=C.WinDLL('iphlpapi')
        self.iph.GetIfTable2.argtypes=[C.POINTER(C.c_void_p)]
        self.iph.FreeMibTable.argtypes=[C.c_void_p]

    def read(self):
        d=dict(v=1,cpu=None,used_mib=None,total_mib=None,adapters=[],interfaces=[],net_known=False)
        mem=Memory();mem.length=C.sizeof(mem)
        if self.k.GlobalMemoryStatusEx(C.byref(mem)):
            d.update(used_mib=round((mem.total-mem.free)/1048576),total_mib=round(mem.total/1048576))
        idle,kernel,user=U64(),U64(),U64()
        if self.k.GetSystemTimes(C.byref(idle),C.byref(kernel),C.byref(user)):
            total=kernel.value+user.value; old=self.prev;self.prev=(idle.value,total)
            if old and total>old[1]: d['cpu']=round(max(0,min(100,100*(1-(idle.value-old[0])/(total-old[1])))),1)
        if self.pdh.collect(self.pdh.q)==0:
            d['adapters']=classify(self.pdh.vals('eng'),self.pdh.vals('mem'),self.names)
        ptr=C.c_void_p()
        if self.iph.GetIfTable2(C.byref(ptr))==0 and ptr:
            try:
                n=C.cast(ptr,C.POINTER(IfTable)).contents.n
                now=time.monotonic();cur={}
                if n<=4096:
                    rows=C.cast(ptr.value+IfTable.rows.offset,C.POINTER(IfRow))
                    for i in range(n):
                        row=rows[i]
                        if not(row.flags&1) or row.type not in (6,71,243,244):continue
                        key=row.luid;up=row.oper==1;rx=tx=None;old=self.network.get(key)
                        if up:
                            cur[key]=(now,row.inoctets,row.outoctets)
                            if old and now>old[0] and row.inoctets>=old[1] and row.outoctets>=old[2]:
                                rx=round((row.inoctets-old[1])/(now-old[0]));tx=round((row.outoctets-old[2])/(now-old[0]))
                        d['interfaces'].append(dict(id=row.index,up=up,rx_bps=rx,tx_bps=tx))
                    d['net_known']=True;self.network=cur
            finally:self.iph.FreeMibTable(ptr)
        return d


TASK='MISHKA-Server-Desk'
BOOT='MISHKA-Clinical-Boot'


def boot_state():
    result=subprocess.run(['schtasks.exe','/query','/tn',BOOT,'/fo','csv','/v'],capture_output=True,timeout=4)
    if result.returncode:return None,None
    rows=list(csv.reader(io.StringIO(result.stdout.decode('oem','replace'))))
    for row in rows[1:]:
        if len(row)>6 and row[1].lstrip('\\').lower()==BOOT.lower():
            return row[3].strip().lower() in {'running','выполняется','работает'},row[5]
    return None,None


PROFILE="{73efd952-eed8-44c9-bc0a-f6f93d4c47ff}"


def choose_font():
    import winreg
    names=[]
    for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive,r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    names.append(winreg.EnumValue(key,i)[0].lower())
        except OSError: pass
    for name in ("Iosevka Term","Iosevka","Cascadia Mono","Consolas"):
        if any(n==name.lower()+" (truetype)" or n.startswith(name.lower()+" regular") for n in names):
            return name
    return "Cascadia Mono"  # Windows Terminal's packaged fallback.


DESCRIPTION="MISHKA read-only server desk; independent of Clinical Boot"
SIGNATURE=b'"""MISHKA engineering desk: Windows-native'

def profile_path():
    return Path(os.environ["LOCALAPPDATA"])/"Microsoft/Windows Terminal/Fragments/MishkaServerDesk/desk.json"

def companion_dir():
    # Store Python redirects AppData writes into its package LocalCache. The real user
    # profile directory is outside that redirection and already has the user's ACL.
    base=Path(os.environ["USERPROFILE"])
    if not base.is_absolute() or not base.is_dir():
        raise SystemExit("A real interactive Windows user profile is required.")
    return base/".mishka-server-desk"

def reparse(path):
    try:
        info=path.lstat()
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400))
    except FileNotFoundError:
        return False

def native_digest(path):
    """Read using an unpackaged Windows executable, not Store Python's virtualized view."""
    exe=str(Path(os.environ["WINDIR"])/"System32/certutil.exe")
    try:
        result=subprocess.run([exe,"-hashfile",str(path),"SHA256"],capture_output=True,timeout=8)
    except (OSError,subprocess.SubprocessError):
        return None
    if result.returncode:return None
    for line in result.stdout.splitlines():
        digest=re.sub(rb"\s+",b"",line.lower())
        if re.fullmatch(rb"[0-9a-f]{64}",digest):
            return digest.decode("ascii")
    return None

def atomic_write(path,body):
    if reparse(path) or reparse(path.parent):
        raise SystemExit("Observer path is a link or reparse point: unchanged.")
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".desk-",suffix=".next",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(body);file.flush();os.fsync(file.fileno())
        os.replace(tmp,path)
    finally:
        try:os.unlink(tmp)
        except FileNotFoundError:pass

def native_file(path,body):
    atomic_write(path,body)
    if native_digest(path)!=hashlib.sha256(body).hexdigest():
        raise SystemExit("Observer file is not visible at the native Windows path; task unchanged.")

def store_runtime():
    return any(part in value.lower() for value in (sys.executable,sys.base_prefix,sys.prefix)
               for part in ("windowsapps","pythonsoftwarefoundation.python"))

def _terminal_profile_owned(path,wsl,*,legacy=False):
    """Recognize only this launcher; legacy target is a migration identity only."""
    try:
        if reparse(path):return False
        raw=path.read_bytes()
        rows=json.loads(raw.decode("utf-8-sig")).get("profiles",[])
        if len(rows)!=1:return False
        expected={subprocess.list2cmdline([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                    "/home/server/mishka-clinical/scripts/stand_desk.py","--installed","--single"])}
        if legacy:
            expected.add(subprocess.list2cmdline([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                    "/home/server/ag-mishka/scripts/stand_desk.py","--installed","--single"]))
        row=rows[0]
        return (row.get("guid")==PROFILE and row.get("name")=="MISHKA Server Desk"
                and row.get("commandline") in expected and native_digest(path)==hashlib.sha256(raw).hexdigest())
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        return False


def usable_profile(wsl=None):
    """Use a natively visible fragment only if it already targets Clinical."""
    wsl=wsl or str(Path(os.environ["WINDIR"])/"System32/wsl.exe")
    return _terminal_profile_owned(profile_path(),wsl)

def install_profile(wsl):
    # MS Store virtualizes the fragment path too. Do not write a misleading copy
    # or ask Windows Terminal to select a GUID the real app cannot see.
    if store_runtime():return usable_profile(wsl)
    path=profile_path()
    spec={"profiles":[{"guid":PROFILE,"name":"MISHKA Server Desk","commandline":
            subprocess.list2cmdline([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                "/home/server/mishka-clinical/scripts/stand_desk.py","--installed","--single"]),
            "font":{"face":choose_font(),"size":11},"background":"#0C0D0E","foreground":"#DFE4E2",
            "cursorColor":"#DFE4E2","padding":"12,8,12,8","suppressApplicationTitle":True}]}
    try:
        if path.exists() and not _terminal_profile_owned(path,wsl,legacy=True):return False
        body=json.dumps(spec,indent=2).encode("utf-8")
        atomic_write(path,body)
        return native_digest(path)==hashlib.sha256(body).hexdigest()
    except (OSError,ValueError,SystemExit):
        return False


def terminal():
    wsl=str(Path(os.environ['WINDIR'])/'System32/wsl.exe')
    args=[wsl,'-d','Ubuntu-24.04','-u','server','--exec','python3','/home/server/mishka-clinical/scripts/stand_desk.py','--installed','--single']
    wt=shutil.which('wt.exe')
    if wt: args=[wt,'-w','new','new-tab']+(['-p',PROFILE] if usable_profile() else [])+['--title','MISHKA Server Desk','--suppressApplicationTitle']+args
    subprocess.Popen(args,creationflags=0 if wt else subprocess.CREATE_NEW_CONSOLE)


def show(automatic=False):
    """Open the isolated browser only; terminal is never an automatic fallback."""
    wsl=str(Path(os.environ["WINDIR"])/"System32/wsl.exe")
    args=[wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
          "/home/server/mishka-clinical/scripts/desk_web/broker.py","--installed"]
    if automatic:args.append('--automatic')
    return subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)


class BootObserver:
    def __init__(self): self.prior=None; self.stopped=True
    def observe(self, running, stamp):
        if running is False: self.stopped=True
        if running is not True: return False
        return self.stopped or stamp!=self.prior
    def opened(self,stamp): self.stopped=False; self.prior=stamp


WATCH_BROKERS=('unknown','own_responding','singleton_absent','occupied_or_unresponsive')
WATCH_BROWSERS=('unknown','no_follow','visible','hidden')
WATCH_SAMPLE_TTL=20.


def watch_sample(value):
    """Untrusted subprocess output: accept only the fixed scoped projection."""
    if not isinstance(value,dict) or set(value)!={'v','broker','browser','follow_age_s','live_age_s'}:return None
    if type(value['v']) is not int or value['v']!=1:return None
    if value['broker'] not in WATCH_BROKERS or value['browser'] not in WATCH_BROWSERS:return None
    for k in ('follow_age_s','live_age_s'):
        age=value[k]
        if age is not None and not (type(age) in (int,float) and math.isfinite(age) and 0<=age<2**53):return None
    if value['broker']!='own_responding':
        if value['browser']!='unknown' or value['follow_age_s'] is not None or value['live_age_s'] is not None:return None
    if (value['browser'] in ('visible','hidden'))!=(value['follow_age_s'] is not None):return None
    return value


class WatchProbe:
    """One read-only WSL child, no pipe/thread backlog or timeout termination."""
    def __init__(self):
        # A private temporary file, not a pipe that could block on a forgotten
        # writer or cause communicate() to wait on a remote inherited handle.
        self.output=tempfile.TemporaryFile(mode='w+b')
        try:
            wsl=str(Path(os.environ["WINDIR"])/"System32/wsl.exe")
            self.child=subprocess.Popen([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                "/home/server/mishka-clinical/scripts/desk_web/broker.py","--watch-status"],
                creationflags=subprocess.CREATE_NO_WINDOW,stdout=self.output,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
        except BaseException:
            self.output.close();raise
    def poll(self):
        return self.child.poll()
    def result(self,status):
        # Only after the exact Popen handle reports exit. Never signal a
        # wrapper: its relation to a running guest broker is not proved.
        try:
            if status!=0:return None
            self.output.seek(0);raw=self.output.read(2049)
            if len(raw)>2048:return None
            def unique(rows):
                out={}
                for k,v in rows:
                    if k in out:raise ValueError('duplicate key')
                    out[k]=v
                return out
            return watch_sample(json.loads(raw,object_pairs_hook=unique))
        except (OSError,ValueError,TypeError,UnicodeError,OverflowError,RecursionError):return None
        finally:self.output.close()


class WatchChild:
    """Separate wrapper lifetime, exact broker response and browser delivery.

    A healthy foreground WSL broker normally never exits. A hung wrapper with
    no independently observed broker can look identical to it at Popen.poll().
    Keep exactly one unresolved launch and one read-only probe; never kill,
    overlap, or assume vacancy from a timeout. Retry only after prior launch
    exit and a fresh positively observed vacancy under the current Boot state.
    """
    BACKOFF=(2.,5.,10.,20.,45.)
    WRAPPER_GRACE=25.
    PROBE_BUDGET=12.
    PROBE_INTERVAL=5.
    ACK_INTERVAL=10.
    ABSENCE_TTL=12.
    def __init__(self):
        self.child=None;self.started=0.;self.due=0.;self.failures=0
        self.probe=None;self.probe_started=0.;self.probe_due=0.;self.probe_epoch=0
        self.boot=None;self.epoch=0;self.sample=None;self.probe_last='not_started'
        self.wrapper_poll='not_present'
    def invalidate(self,now):
        self.epoch+=1;self.sample=None;self.probe_due=now
    def backoff(self,now):
        self.due=now+self.BACKOFF[min(self.failures,len(self.BACKOFF)-1)];self.failures+=1
    def current(self,now,max_age=WATCH_SAMPLE_TTL):
        if self.sample is None:return None,None
        value,at=self.sample;age=now-at
        return (value,age) if 0<=age<=max_age else (None,None)
    def tick(self,running,now,spawn,probe_spawn,stamp=None):
        current_boot=(running,stamp if running is True else None)
        if current_boot!=self.boot:
            self.boot=current_boot;self.invalidate(now)
        if self.child is not None:
            try:status=self.child.poll();self.wrapper_poll='present' if status is None else 'not_present'
            except (OSError,ValueError,subprocess.SubprocessError):status=None;self.wrapper_poll='unknown'
            if status is not None:
                duration=max(0.,now-self.started);self.child=None
                if duration>=30:self.failures=0
                self.backoff(now);self.invalidate(now)
        if self.probe is not None:
            try:status=self.probe.poll()
            except (OSError,ValueError,subprocess.SubprocessError):status=None
            elapsed=now-self.probe_started
            if status is None:
                self.probe_last='stalled' if elapsed>=self.PROBE_BUDGET else 'pending'
                if self.probe_last=='stalled':self.sample=None
            else:
                value=self.probe.result(status);self.probe=None
                # A result from before an exit/Boot change cannot authorize a
                # launch, and a delayed child is not a fresh observation.
                valid=(running is True and self.probe_epoch==self.epoch and
                       0<=elapsed<self.PROBE_BUDGET and watch_sample(value) is not None)
                self.sample=(value,self.probe_started) if valid else None
                self.probe_last='observed' if valid else 'unavailable'
                self.probe_due=now+self.PROBE_INTERVAL
                if self.probe_epoch!=self.epoch:self.probe_due=now
                if valid and value['broker']=='own_responding':
                    self.failures=0;self.due=now;self.probe_due=now+self.ACK_INTERVAL
        if running is not True:
            # Do not let a diagnostic invoke wsl.exe merely to wake a stopped
            # or unknown distribution. Still poll existing handles to completion.
            return False
        value,age=self.current(now,self.ABSENCE_TTL)
        if self.child is None and self.probe is None and now>=self.due and value and value['broker']=='singleton_absent':
            self.invalidate(now)
            try:
                self.child=spawn();self.started=now;self.wrapper_poll='present'
                self.probe_due=now+self.PROBE_INTERVAL
                return True
            except (OSError,ValueError,subprocess.SubprocessError):
                self.backoff(now)
        if self.probe is None and now>=self.probe_due:
            # A probe is never an opener and a stuck probe never starts more
            # diagnostic children. Completion is reconciled on the next tick.
            try:self.probe=probe_spawn();self.probe_started=now;self.probe_epoch=self.epoch;self.probe_last='pending'
            except (OSError,ValueError,subprocess.SubprocessError):
                self.sample=None;self.probe_due=now+self.PROBE_INTERVAL;self.probe_last='unavailable'
        return False

    def snapshot(self,now):
        value,age=self.current(now)
        broker=value['broker'] if value else 'unknown'
        wrapper='none'
        elapsed=max(0.,now-self.started) if self.child is not None else None
        if self.child is not None:
            if self.wrapper_poll=='unknown':wrapper='unknown'
            elif broker=='own_responding':wrapper='present_with_scope_response'
            elif elapsed<self.WRAPPER_GRACE:wrapper='starting_unconfirmed'
            else:wrapper='stalled_unresolved'
        browser='unknown';telemetry='unknown'
        if broker=='own_responding':
            marker=value['browser'];follow=value['follow_age_s'];live=value['live_age_s']
            if marker=='no_follow':browser='no_follow_observed'
            elif marker in ('visible','hidden'):
                browser='following_'+marker if follow+age<=12 else 'follow_stale'
            # Last successful authenticated SSE write, not proof of current
            # foreground, browser paint, core readiness or physical acceptance.
            telemetry='recent_live_delivery_at_checkin' if live is not None and live<=2 else 'no_recent_live_delivery_at_checkin'
        running=self.boot[0] if self.boot else None
        return dict(v=1,boot='running' if running is True else 'not_running' if running is False else 'unknown',
                    wrapper=wrapper,wrapper_age_s=round(elapsed,3) if elapsed is not None else None,
                    probe=self.probe_last,broker=broker,broker_sample_age_s=round(age,3) if age is not None else None,
                    browser=browser,telemetry=telemetry)


_WATCH_FIELDS={'v','boot','wrapper','wrapper_age_s','probe','broker','broker_sample_age_s','browser','telemetry',
               'sampled_wall_ms','sampled_monotonic_ms'}
_WATCH_ENUMS=dict(boot=('running','not_running','unknown'),
                  wrapper=('none','unknown','starting_unconfirmed','present_with_scope_response','stalled_unresolved'),
                  probe=('not_started','pending','stalled','observed','unavailable'),
                  broker=WATCH_BROKERS,
                  browser=('unknown','no_follow_observed','following_visible','following_hidden','follow_stale'),
                  telemetry=('unknown','recent_live_delivery_at_checkin','no_recent_live_delivery_at_checkin'))


def _watch_path():
    root=companion_dir()
    if not root.is_dir() or reparse(root):raise OSError('observer profile unavailable')
    return root/'watch-status.json'


def write_watch_status(observer,now):
    """Private native observer receipt, no IDs, command line, patient data or secrets."""
    try:
        value=observer.snapshot(now)
        value.update(sampled_wall_ms=int(time.time()*1000),sampled_monotonic_ms=int(now*1000))
        atomic_write(_watch_path(),json.dumps(value,separators=(',',':'),allow_nan=False).encode('ascii'))
    except (OSError,ValueError,TypeError,SystemExit):pass


def read_watch_status(path=None,wall=None,mono=None):
    """A read-only historical sample, explicitly stale if its two clocks expire."""
    try:
        path=_watch_path() if path is None else path
        if reparse(path) or reparse(path.parent):raise OSError('unverified observer receipt')
        with path.open('rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):raise OSError('invalid receipt')
            raw=f.read(4097)
        if len(raw)>4096:raise ValueError('oversize receipt')
        value=json.loads(raw)
        if not isinstance(value,dict) or set(value)!=_WATCH_FIELDS or type(value['v']) is not int or value['v']!=1:raise ValueError('schema')
        if any(value[k] not in allowed for k,allowed in _WATCH_ENUMS.items()):raise ValueError('enum')
        for k in ('wrapper_age_s','broker_sample_age_s'):
            age=value[k]
            if age is not None and not (type(age) in (int,float) and math.isfinite(age) and 0<=age<2**53):raise ValueError('age')
        stamps=[value[k] for k in ('sampled_wall_ms','sampled_monotonic_ms')]
        if any(type(x) is not int or x<0 for x in stamps):raise ValueError('stamp')
        now=[int((time.time() if wall is None else wall)*1000),int((time.monotonic() if mono is None else mono)*1000)]
        ages=[(n-x)/1000 for n,x in zip(now,stamps)]
        if any(a<0 or a>WATCH_SAMPLE_TTL for a in ages) or abs(ages[0]-ages[1])>2:
            return {'state':'stale'}
        return {'state':'recent_sample','age_s':round(max(ages),3),'sample':value}
    except (OSError,ValueError,TypeError,SystemExit,OverflowError,RecursionError):return {'state':'unavailable'}


def native_identity():
    """Use the current Windows access token, never USERDOMAIN/WORKGROUP aliases."""
    try:
        r=subprocess.run([str(Path(os.environ["WINDIR"])/"System32/whoami.exe"),"/user","/fo","csv","/nh"],capture_output=True,timeout=4)
        if r.returncode:return None,None
        for line in csv.reader(io.StringIO(r.stdout.decode("oem","replace"))):
            if len(line)!=2:continue
            account,sid=(v.strip() for v in line)
            if account and account.isprintable() and re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+)+",sid,re.I):
                return account,sid.upper()
    except (OSError,subprocess.SubprocessError,ValueError,LookupError):
        pass
    return None,None

def native_user_sid():
    return native_identity()[1]

def watcher_args(exe,dest):
    return ('-3 ' if ntpath.basename(str(exe)).lower()=='pyw.exe' else '')+'"'+str(dest)+'" watch'

def task_xml(user,exe,args):
    from xml.sax.saxutils import escape
    return ('<?xml version="1.0" encoding="UTF-16"?><Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        '<RegistrationInfo><Description>{desc}</Description></RegistrationInfo>'
        '<Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{u}</UserId></LogonTrigger></Triggers>'
        '<Principals><Principal id="Author"><UserId>{u}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>'
        '<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>'
        '<Actions Context="Author"><Exec><Command>{e}</Command><Arguments>{a}</Arguments></Exec></Actions></Task>').format(
            desc=escape(DESCRIPTION),u=escape(user),e=escape(str(exe)),a=escape(args))

def _task_xml_text(raw):
    """schtasks /XML may emit UTF-8 bytes with the XML UTF-16 declaration.
    Decode the transport before parsing; any malformed/oversize input remains denied.
    """
    if isinstance(raw,bytes):
        if len(raw)>128*1024:raise ValueError("observer XML too large")
        raw=raw.decode("utf-16" if raw[:2] in (b"\xff\xfe",b"\xfe\xff") else "utf-8-sig")
    if not isinstance(raw,str) or len(raw)>128*1024:raise ValueError("observer XML invalid")
    return raw


def _native_limited_task_xml():
    """Only on a missing XML RunLevel, prove actual scheduler privilege and exact scope."""
    import base64
    ps=r"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$t=Get-ScheduledTask -TaskName 'MISHKA-Server-Desk'
if($t.Principal.RunLevel -ne 'Limited' -or $t.Principal.LogonType -ne 'Interactive' -or $t.Actions.Count -ne 1){exit 2}
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
[Console]::Write((Export-ScheduledTask -TaskName $t.TaskName))"""
    exe=Path(os.environ["WINDIR"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result=subprocess.run([str(exe),"-NoProfile","-NonInteractive","-EncodedCommand",
            base64.b64encode(ps.encode("utf-16-le")).decode("ascii")],capture_output=True,timeout=8)
        return _task_xml_text(result.stdout) if result.returncode==0 else None
    except (OSError,ValueError,TypeError,UnicodeError,subprocess.SubprocessError):
        return None


def owned_task(raw,users,exe,dest,legacy,*,native_limited_default=False):
    """Fail closed; only our exact logon companion, old or new, may be replaced."""
    try:
        root=ET.fromstring(_task_xml_text(raw));actions=root.find(".//{*}Actions");triggers=root.find(".//{*}Triggers");principals=root.find(".//{*}Principals")
        if root.findtext(".//{*}Description")!=DESCRIPTION or any(x is None or len(x)!=1 for x in (actions,triggers,principals)):return False
        action,trigger,principal=list(actions)[0],list(triggers)[0],list(principals)[0]
        if action.tag.split('}')[-1]!="Exec" or trigger.tag.split('}')[-1]!="LogonTrigger" or principal.tag.split('}')[-1]!="Principal":return False
        names={str(u).casefold() for u in users if u}
        levels=principal.findall('{*}RunLevel')
        limited=(len(levels)==1 and levels[0].text=="LeastPrivilege") or (not levels and native_limited_default is True)
        return (principal.findtext('{*}LogonType')=="InteractiveToken" and limited
                and principal.find('{*}GroupId') is None and principal.find('{*}RequiredPrivileges') is None
                and principal.findtext('{*}UserId','').casefold() in names
                and trigger.findtext('{*}UserId','').casefold() in names
                and trigger.findtext('{*}Enabled','true').lower()=="true"
                and actions.get("Context",principal.get("id"))==principal.get("id")
                and ntpath.normcase(ntpath.normpath(action.findtext('{*}Command','')))==ntpath.normcase(ntpath.normpath(str(exe)))
                and action.findtext('{*}Arguments') in {watcher_args(exe,dest),watcher_args(exe,legacy)})
    except (ET.ParseError,TypeError,ValueError,AttributeError,UnicodeError):
        return False

def install():
    folder=companion_dir();dest=folder/"desk_windows.py"
    legacy=Path(os.environ['LOCALAPPDATA'])/'MishkaServerDesk'/'desk_windows.py'
    account,sid=native_identity()
    if not account or not sid or not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+)+",sid,re.I):
        raise SystemExit("Cannot verify current Windows token identity; task unchanged.")
    identities={account,sid}
    # This environment-derived name may be an unresolvable WORKGROUP alias;
    # use it ONLY to recognize an exact stale XML from the previous failed installer.
    prior_alias=os.environ.get('USERDOMAIN','')+'\\'+os.environ.get('USERNAME','')
    exe=Path(os.environ['WINDIR'])/'pyw.exe'
    if not exe.exists():exe=Path(sys.executable).with_name('pythonw.exe')
    if not exe.exists():raise SystemExit('No installed windowless Python runtime')
    args=watcher_args(exe,dest);sch=str(Path(os.environ['WINDIR'])/'System32/schtasks.exe')
    existing=subprocess.run([sch,'/Query','/TN',TASK,'/XML'],capture_output=True,timeout=6)
    migration=False
    if existing.returncode==0:
        data=existing.stdout
        if not owned_task(data,identities,exe,dest,legacy):
            # The Scheduler omits its default Limited RunLevel in a real export.
            # Do NOT infer it from missing XML; require a native Limited receipt
            # plus the exact same independently parsed task scope. An explicit
            # elevated/foreign action cannot enter this fallback.
            if not owned_task(data,identities,exe,dest,legacy,native_limited_default=True):
                raise SystemExit('Different existing task with the same name: unchanged.')
            proof=_native_limited_task_xml()
            if proof is None or not owned_task(proof,identities,exe,dest,legacy,native_limited_default=True):
                raise SystemExit('Cannot verify current limited observer task: unchanged.')
        tree=ET.fromstring(_task_xml_text(data))
        migration=(tree.findtext(".//{*}Exec/{*}Arguments")!=args
                   or tree.findtext(".//{*}Principal/{*}UserId","").upper()!=sid
                   or tree.findtext(".//{*}LogonTrigger/{*}UserId","").upper()!=sid)
    if reparse(folder) or reparse(dest):
        raise SystemExit("Observer directory is a link or reparse point: unchanged.")
    raw=Path(__file__).read_bytes()
    if not raw.startswith(SIGNATURE):raise SystemExit("Unrecognized observer source.")
    if dest.exists() and not dest.read_bytes().startswith(SIGNATURE):
        raise SystemExit('Existing unrecognized file at companion location: unchanged.')
    changed=not dest.exists() or dest.read_bytes()!=raw
    # Both files are confirmed readable by native Windows itself before task registration.
    native_file(dest,raw)
    if existing.returncode!=0 or migration:
        spec=dest.with_suffix('.xml')
        xml=task_xml(sid,exe,args).encode('utf-16')
        if reparse(spec):raise SystemExit("Observer XML is a link or reparse point: unchanged.")
        if spec.exists():
            old_xml=spec.read_bytes()
            # A failed old /Create can leave our exact XML with the unresolvable
            # env alias. It is not proof of ownership of an actual scheduled task.
            stale_own_attempt=(existing.returncode!=0 and
                old_xml==task_xml(prior_alias,exe,args).encode('utf-16'))
            if not owned_task(old_xml,identities,exe,dest,legacy) and not stale_own_attempt:
                raise SystemExit('Unrecognized observer task XML: unchanged.')
        native_file(spec,xml)
        command=[sch,'/Create','/TN',TASK,'/XML',str(spec)]
        if migration:command.append('/F')  # exact previous owner/trigger/action was verified
        subprocess.run(command,check=True,timeout=10)
    wt_profile=False
    if shutil.which("wt.exe"):
        wt_profile=install_profile(str(Path(os.environ["WINDIR"])/"System32/wsl.exe"))
    if existing.returncode==0 and (changed or migration):
        # Restart only this previously verified interactive observer so IgnoreNew cannot
        # silently retain the old watcher in memory. Clinical Boot is never ended here.
        subprocess.run([sch,'/End','/TN',TASK],capture_output=True,timeout=6)
    subprocess.run([sch,'/Run','/TN',TASK],check=True,timeout=8)
    print(json.dumps({"companion_installed":True,"native_files_verified":True,"token_sid_verified":True,
                      "terminal_profile_verified":wt_profile,"terminal_default_fallback":not wt_profile}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['once','collect','watch','install','show','terminal','status','dry-run'])
    args=parser.parse_args()
    if args.action=='install':install();return
    if args.action=='show':show();return
    if args.action=='terminal':terminal();return
    if args.action in {'status','dry-run'}:
        try:boot=boot_state()
        except (OSError,ValueError,subprocess.SubprocessError):boot=(None,None)
        print(json.dumps({**dict(zip(('running','started'),boot)),
                'windows_terminal':bool(shutil.which("wt.exe")),
                'font':choose_font(),'python':sys.version.split()[0], 'companion':TASK, 'companion_location':'user_profile','store_runtime':store_runtime(),'terminal_profile_verified':usable_profile(),'watch_observation':read_watch_status(),'writes':False}))
        return
    if args.action=='watch':
        observer=WatchChild()
        while True:
            try:live,stamp=boot_state()
            except (OSError,ValueError,subprocess.SubprocessError):live,stamp=None,None
            try:
                observer.tick(live,time.monotonic(),lambda:show(automatic=True),WatchProbe,stamp=stamp)
            except (OSError,ValueError,subprocess.SubprocessError):pass
            write_watch_status(observer,time.monotonic())
            time.sleep(5)
    h=Host()
    try:
        h.read();time.sleep(.65)
        while True:
            print(json.dumps(h.read(),separators=(',',':'),ensure_ascii=True),flush=True)
            if args.action=='once':return
            time.sleep(2)
    finally:h.pdh.close(h.pdh.q)


if __name__=='__main__':main()
