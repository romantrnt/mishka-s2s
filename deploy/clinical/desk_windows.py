"""MISHKA engineering desk: Windows-native PDH / IP Helper instruments and optional logon companion.

Standard Python for Windows. No PowerShell scripts, execution-policy changes or WMI polling.
"""
from __future__ import annotations

import argparse
import csv
import ctypes as C
from ctypes import wintypes as W
from collections import defaultdict
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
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


def profile_path():
    return Path(os.environ["LOCALAPPDATA"])/"Microsoft/Windows Terminal/Fragments/MishkaServerDesk/desk.json"


def install_profile(wsl):
    path=profile_path()
    spec={"profiles":[{"guid":PROFILE,"name":"MISHKA Server Desk","commandline":
            subprocess.list2cmdline([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                "/home/server/ag-mishka/scripts/stand_desk.py","--installed","--single"]),
            "font":{"face":choose_font(),"size":11},"background":"#0C0D0E","foreground":"#DFE4E2",
            "cursorColor":"#B4DFBB","padding":"12,8,12,8","suppressApplicationTitle":True}]}
    if path.exists():
        existing=json.loads(path.read_text(encoding="utf-8-sig"))
        if [p.get("guid") for p in existing.get("profiles",[])]!=[PROFILE]:
            raise SystemExit("Unrelated existing Terminal fragment: unchanged.")
    path.parent.mkdir(parents=True,exist_ok=True)
    nxt=path.with_suffix(".next");nxt.write_text(json.dumps(spec,indent=2),encoding="utf-8");os.replace(nxt,path)


def terminal():
    wsl=str(Path(os.environ['WINDIR'])/'System32/wsl.exe')
    args=[wsl,'-d','Ubuntu-24.04','-u','server','--exec','python3','/home/server/ag-mishka/scripts/stand_desk.py','--installed','--single']
    wt=shutil.which('wt.exe')
    if wt: args=[wt,'-w','new','new-tab']+(['-p',PROFILE] if profile_path().exists() else [])+['--title','MISHKA Server Desk','--suppressApplicationTitle']+args
    subprocess.Popen(args,creationflags=0 if wt else subprocess.CREATE_NEW_CONSOLE)


def show():
    """Open the isolated local window; terminal remains an explicit fallback."""
    wsl=str(Path(os.environ["WINDIR"])/"System32/wsl.exe")
    args=[wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
          "/home/server/ag-mishka/scripts/desk_web/broker.py","--installed"]
    subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)


class BootObserver:
    def __init__(self): self.prior=None; self.stopped=True
    def observe(self, running, stamp):
        if running is False: self.stopped=True
        if running is not True: return False
        return self.stopped or stamp!=self.prior
    def opened(self,stamp): self.stopped=False; self.prior=stamp


def install():
    from xml.sax.saxutils import escape
    dest=Path(os.environ['LOCALAPPDATA'])/'MishkaServerDesk'/'desk_windows.py'
    user=os.environ['USERDOMAIN']+'\\'+os.environ['USERNAME']
    exe=Path(os.environ['WINDIR'])/'pyw.exe'
    if not exe.exists(): exe=Path(sys.executable).with_name('pythonw.exe')
    if not exe.exists(): raise SystemExit('No installed windowless Python runtime')
    args=('-3 ' if exe.name.lower()=='pyw.exe' else '')+'"'+str(dest)+'" watch'
    sch=str(Path(os.environ['WINDIR'])/'System32/schtasks.exe')
    existing=subprocess.run([sch,'/Query','/TN',TASK,'/XML'],capture_output=True)
    if existing.returncode==0:
        data=existing.stdout.decode('utf-16') if existing.stdout[:2] in (b'\xff\xfe',b'\xfe\xff') else existing.stdout
        root=ET.fromstring(data)
        acts=root.findall('.//{*}Exec')
        if (len(acts)!=1 or root.findtext(".//{*}LogonType")!="InteractiveToken"
                or len(root.findall(".//{*}LogonTrigger"))!=1
                or acts[0].findtext('{*}Command','').lower()!=str(exe).lower() or acts[0].findtext('{*}Arguments')!=args):
            raise SystemExit('Different existing task with the same name: unchanged.')
    dest.parent.mkdir(parents=True,exist_ok=True)
    if Path(__file__).resolve()!=dest.resolve():
        if dest.exists() and not dest.read_bytes().startswith(bytes([34])*3+b"MISHKA engineering desk: Windows-native"):
            raise SystemExit('Existing unrecognized file at companion location: unchanged.')
        tmp=dest.with_suffix('.next');shutil.copyfile(__file__,tmp);os.replace(tmp,dest)
    if existing.returncode!=0:
        xml='''<?xml version="1.0" encoding="UTF-16"?><Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<RegistrationInfo><Description>MISHKA read-only server desk; independent of Clinical Boot</Description></RegistrationInfo>
<Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{u}</UserId></LogonTrigger></Triggers>
<Principals><Principal id="Author"><UserId>{u}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
<Actions Context="Author"><Exec><Command>{e}</Command><Arguments>{a}</Arguments></Exec></Actions></Task>'''.format(u=escape(user),e=escape(str(exe)),a=escape(args))
        spec=dest.with_suffix('.xml');spec.write_text(xml,encoding='utf-16')
        subprocess.run([sch,'/Create','/TN',TASK,'/XML',str(spec)],check=True)
    if shutil.which("wt.exe"):
        install_profile(str(Path(os.environ["WINDIR"])/"System32/wsl.exe"))
    subprocess.run([sch,'/Run','/TN',TASK],check=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['once','collect','watch','install','show','terminal','status','dry-run'])
    args=parser.parse_args()
    if args.action=='install':install();return
    if args.action=='show':show();return
    if args.action=='terminal':terminal();return
    if args.action in {'status','dry-run'}:
        print(json.dumps({**dict(zip(('running','started'),boot_state())),
                'windows_terminal':bool(shutil.which("wt.exe")),
                'font':choose_font(),'python':sys.version.split()[0], 'companion':TASK, 'writes':False}))
        return
    if args.action=='watch':
        observer=BootObserver()
        while True:
            try:
                live,stamp=boot_state()
                if observer.observe(live,stamp): show();observer.opened(stamp)
            except (OSError,ValueError,subprocess.SubprocessError):pass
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
