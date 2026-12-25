"""Independent, standard-local-account host observer. Observation only.

No enrollment/registration, account or ACL mutation, WSL invocation, USB
commands, service control, remote listener, guardian lease or restart executor.
"""
from __future__ import annotations

import argparse
import base64
import csv
import ctypes
from ctypes import wintypes as W
import hashlib
import hmac
import io
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET

TASK='MISHKA-Clinical-Healer-Observe-Standard'
BOOT='MISHKA-Clinical-Boot'
ROOT_NAME='MISHKA-Clinical-Observer-Standard'
SOURCE='healer_standard_observer.py'
MANIFEST='standard-observer.json'
STATUS='standard-observer-status.json'
CHALLENGE='observation-challenge.json'
CHANNELS=('guest','owner_native')
ROLE_NAMES=('hid','lighting','audio','capture','playback','rfid')
NS='http://schemas.microsoft.com/windows/2004/02/mit/task'
ADMINS={'S-1-5-18','S-1-5-32-544'}
MAX=128*1024; MAX_XML=256*1024; MAX_INT=(1<<53)-1
READ=0x1200a9; WRITE=0x1301bf|0x40
# Replacement/control rights on ancestors of a pre-existing, privately ACL'd root.
REPLACE=0x00010000|0x40|0x00040000|0x00080000|0x10000000|0x40000000
# Ordinary workstation rights only. A shutdown privilege may be assigned to
# ordinary Users by OS policy; the observer contains no caller or executor for it.
STANDARD_PRIVS={'SeChangeNotifyPrivilege','SeIncreaseWorkingSetPrivilege','SeTimeZonePrivilege',
                'SeShutdownPrivilege','SeUndockPrivilege'}
DANGEROUS_GROUPS={'S-1-5-32-544','S-1-5-32-547','S-1-5-32-548','S-1-5-32-549',
                  'S-1-5-32-550','S-1-5-32-551','S-1-5-32-552','S-1-5-32-557',
                  'S-1-5-32-556','S-1-5-32-578','S-1-5-18','S-1-5-19','S-1-5-20'}
TASK_STATES={1:'disabled',2:'queued',3:'ready',4:'running'}
SERVICE_STATES={1:'stopped',2:'start_pending',3:'stop_pending',4:'running',5:'continue_pending',6:'pause_pending',7:'paused'}
PERIOD_MS=15000; CHALLENGE_MS=120000; RECEIPT_MS=45000; CLOCK_STEP_MS=5000


def integer(x,lo=0,hi=MAX_INT):return type(x) is int and lo<=x<=hi
def digest(x):return isinstance(x,str) and re.fullmatch(r'[0-9a-f]{64}',x) is not None
def epoch(x):return isinstance(x,str) and re.fullmatch(r'[0-9a-f]{32}',x) is not None
def sid(x):return isinstance(x,str) and re.fullmatch(r'S-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}',x) is not None
def std_sid(x):return sid(x) and 1000<=int(x.rsplit('-',1)[1])<2**32
def sha(x):return hashlib.sha256(x).hexdigest()
def canon(x):return (json.dumps(x,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode('ascii')
def same(a,b):return ntpath.normcase(a)==ntpath.normcase(b)
def now_wall():return time.time_ns()//1_000_000
def now_mono():return time.monotonic_ns()//1_000_000


def native_path(value):
    if not isinstance(value,str) or len(value)>512 or not re.fullmatch(r'[A-Za-z]:\\[^\x00-\x1f"<>|?*:%/]+',value):raise ValueError('native_path')
    parts=value[3:].split('\\')
    if (any(not x or x in ('.','..') or x.endswith(('.', ' ')) or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?',x,re.I) for x in parts)
            or ntpath.normpath(value)!=value):raise ValueError('native_path')
    return value


def public_key(x):
    # RSA-3072 with fixed public exponent 65537, no private key on observer.
    return isinstance(x,str) and re.fullmatch(r'[0-9a-f]{768}',x) is not None and int(x,16).bit_length()==3072 and int(x,16)&1==1


def manifest(root,python,observer_sid,core_sid,boot_sha,source_sha,python_sha,channel_id,guest_key=None,owner_native_key=None):
    root=native_path(root);python=native_path(python)
    if (ntpath.basename(root)!=ROOT_NAME or ntpath.basename(ntpath.dirname(root)).casefold()!='programdata'
            or ntpath.dirname(ntpath.dirname(root))!=root[:3] or ntpath.basename(python).lower()!='python.exe'
            or any(t in python.lower() for t in ('\\windowsapps\\','\\users\\','\\temp\\'))
            or not std_sid(observer_sid) or not sid(core_sid) or observer_sid==core_sid
            or observer_sid.rsplit('-',1)[0]!=core_sid.rsplit('-',1)[0]
            or not all(digest(x) for x in (boot_sha,source_sha,python_sha,channel_id))
            or any(x is not None and not public_key(x) for x in (guest_key,owner_native_key))
            or guest_key is not None and guest_key==owner_native_key):raise ValueError('enrollment')
    return dict(v=1,mode='observe_only',task=TASK,root=root,python=python,observer_sid=observer_sid,core_sid=core_sid,
                boot_sha256=boot_sha,source_sha256=source_sha,python_sha256=python_sha,channel_id=channel_id,
                public_keys={'guest':guest_key,'owner_native':owner_native_key},actuator_enabled=False)


def valid_manifest(m):
    try:return (type(m) is dict and type(m.get('v')) is int and m.get('actuator_enabled') is False and m==manifest(m['root'],m['python'],m['observer_sid'],m['core_sid'],m['boot_sha256'],m['source_sha256'],m['python_sha256'],m['channel_id'],m['public_keys']['guest'],m['public_keys']['owner_native']))
    except (ValueError,TypeError,KeyError,AttributeError):return False


def child(m,*names):return native_path(ntpath.join(m['root'],*names))
def task_xml(m):
    if not valid_manifest(m):raise ValueError('manifest')
    ET.register_namespace('',NS);tag=lambda name:'{'+NS+'}'+name
    root=ET.Element(tag('Task'),version='1.2')
    def add(parent,name,text=None,**attrs):
        n=ET.SubElement(parent,tag(name),attrs);n.text=text;return n
    reg=add(root,'RegistrationInfo');add(reg,'Description','Independent standard local identity observer only');add(reg,'URI','\\'+TASK)
    tr=add(root,'Triggers');b=add(tr,'BootTrigger');add(b,'Enabled','true');add(b,'ExecutionTimeLimit','PT0S');add(b,'Delay','PT20S')
    p=add(add(root,'Principals'),'Principal',id='StandardObserver');add(p,'UserId',m['observer_sid']);add(p,'LogonType','S4U');add(p,'RunLevel','LeastPrivilege')
    s=add(root,'Settings')
    for name,value in (('MultipleInstancesPolicy','IgnoreNew'),('DisallowStartIfOnBatteries','false'),('StopIfGoingOnBatteries','false'),('AllowHardTerminate','false'),('StartWhenAvailable','true'),('RunOnlyIfNetworkAvailable','false'),('AllowStartOnDemand','true'),('Enabled','true'),('Hidden','false'),('RunOnlyIfIdle','false'),('WakeToRun','false'),('ExecutionTimeLimit','PT0S'),('Priority','7')):add(s,name,value)
    retry=add(s,'RestartOnFailure');add(retry,'Interval','PT1M');add(retry,'Count','3')
    exe=add(add(root,'Actions',Context='StandardObserver'),'Exec');add(exe,'Command',m['python'])
    add(exe,'Arguments',subprocess.list2cmdline(['-I','-S','-B',child(m,'source',SOURCE),'run','--manifest',child(m,'plan',MANIFEST),'--manifest-sha256',sha(canon(m))]));add(exe,'WorkingDirectory',child(m,'source'))
    return ET.tostring(root,encoding='utf-16',xml_declaration=True)


def parse_json(raw,limit=MAX):
    if not isinstance(raw,bytes) or not 1<=len(raw)<=limit:raise ValueError('size')
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d:raise ValueError('duplicate')
            d[k]=v
        return d
    def no_constant(_):raise ValueError('constant')
    return json.loads(raw.decode('utf-8'),object_pairs_hook=unique,parse_constant=no_constant)


def token_reason(t,expected):
    """No token fallback: any unavailable/malformed/linked admin token denies."""
    keys={'sid','is_local','elevated','elevation_type','integrity','session','primary','groups','privileges'}
    if not isinstance(t,dict) or set(t)!=keys or not std_sid(expected) or t['sid']!=expected or t['is_local'] is not True:return 'identity_unproved'
    if t['elevated'] is True:return 'token_elevated'
    if t['elevated'] is not False or type(t['elevation_type']) is not int or t['elevation_type']!=1:return 'token_linked_or_unknown'
    if t['integrity']!=8192 or type(t['integrity']) is not int or t['session']!=0 or type(t['session']) is not int or t['primary'] is not True:return 'nonstandard_session'
    groups=t['groups'];priv=t['privileges']
    if (not isinstance(groups,dict) or not 1<=len(groups)<=2048 or any(not isinstance(k,str) or not integer(v,0,0xffffffff) for k,v in groups.items())
            or not isinstance(priv,list) or len(priv)>128 or any(not isinstance(x,str) for x in priv)):return 'token_unproved'
    # An admin SID in a deny-only group is still not a genuine standard identity.
    if DANGEROUS_GROUPS.intersection(groups) or any(g in groups for g in ('S-1-5-4','S-1-5-14','S-1-5-6')):return 'privileged_or_interactive_group'
    if not (groups.get('S-1-5-3',0)&4) or groups.get('S-1-5-3',0)&0x10:return 'batch_logon_unproved'
    if not set(priv)<=STANDARD_PRIVS:return 'privileged_token'
    return 'standard_batch'


def native_token():
    if os.name!='nt':raise OSError('windows_required')
    k=ctypes.WinDLL('kernel32',use_last_error=True);a=ctypes.WinDLL('advapi32',use_last_error=True)
    class SA(ctypes.Structure):_fields_=[('sid',ctypes.c_void_p),('attrs',W.DWORD)]
    class GROUPS(ctypes.Structure):_fields_=[('count',W.DWORD),('first',SA)]
    class LUID(ctypes.Structure):_fields_=[('low',W.DWORD),('high',W.LONG)]
    class LA(ctypes.Structure):_fields_=[('luid',LUID),('attrs',W.DWORD)]
    class PRIVS(ctypes.Structure):_fields_=[('count',W.DWORD),('first',LA)]
    k.GetCurrentProcess.restype=W.HANDLE;k.CloseHandle.argtypes=[W.HANDLE];k.LocalFree.argtypes=[ctypes.c_void_p];k.LocalFree.restype=ctypes.c_void_p
    a.OpenProcessToken.argtypes=[W.HANDLE,W.DWORD,ctypes.POINTER(W.HANDLE)];a.OpenProcessToken.restype=W.BOOL
    a.GetTokenInformation.argtypes=[W.HANDLE,ctypes.c_int,ctypes.c_void_p,W.DWORD,ctypes.POINTER(W.DWORD)];a.GetTokenInformation.restype=W.BOOL
    a.ConvertSidToStringSidW.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p)];a.ConvertSidToStringSidW.restype=W.BOOL
    a.LookupPrivilegeNameW.argtypes=[W.LPCWSTR,ctypes.POINTER(LUID),W.LPWSTR,ctypes.POINTER(W.DWORD)];a.LookupPrivilegeNameW.restype=W.BOOL
    a.LookupAccountSidW.argtypes=[W.LPCWSTR,ctypes.c_void_p,W.LPWSTR,ctypes.POINTER(W.DWORD),W.LPWSTR,ctypes.POINTER(W.DWORD),ctypes.POINTER(W.DWORD)];a.LookupAccountSidW.restype=W.BOOL
    k.GetComputerNameW.argtypes=[W.LPWSTR,ctypes.POINTER(W.DWORD)];k.GetComputerNameW.restype=W.BOOL
    h=W.HANDLE()
    if not a.OpenProcessToken(k.GetCurrentProcess(),8,ctypes.byref(h)):raise OSError('token')
    try:
        def info(which):
            n=W.DWORD();a.GetTokenInformation(h,which,None,0,ctypes.byref(n))
            if not 0<n.value<=256*1024:raise OSError('token_info')
            b=ctypes.create_string_buffer(n.value)
            if not a.GetTokenInformation(h,which,b,len(b),ctypes.byref(n)) or not 0<n.value<=len(b):raise OSError('token_info')
            return b
        def number(which):
            b=info(which)
            if len(b)!=4:raise OSError('token_number')
            return W.DWORD.from_buffer(b).value
        def sidstr(pointer):
            s=ctypes.c_void_p()
            if not pointer or not a.ConvertSidToStringSidW(pointer,ctypes.byref(s)):raise OSError('token_sid')
            try:return ctypes.wstring_at(s)
            finally:k.LocalFree(s)
        user=info(1);user_ptr=SA.from_buffer(user).sid;user_sid=sidstr(user_ptr)
        name=ctypes.create_unicode_buffer(256);domain=ctypes.create_unicode_buffer(256);n=W.DWORD(256);d=W.DWORD(256);use=W.DWORD();computer=ctypes.create_unicode_buffer(256);c=W.DWORD(256)
        local=bool(a.LookupAccountSidW(None,user_ptr,name,ctypes.byref(n),domain,ctypes.byref(d),ctypes.byref(use)) and use.value==1 and k.GetComputerNameW(computer,ctypes.byref(c)) and domain.value.casefold()==computer.value.casefold())
        b=info(2);count=W.DWORD.from_buffer(b).value;start=GROUPS.first.offset
        if not 0<count<=2048 or start+count*ctypes.sizeof(SA)>len(b):raise OSError('groups')
        groups={}
        for i in range(count):
            v=SA.from_buffer(b,start+i*ctypes.sizeof(SA));s=sidstr(v.sid)
            if s in groups:raise OSError('duplicate_group')
            groups[s]=v.attrs
        b=info(3);count=W.DWORD.from_buffer(b).value;start=PRIVS.first.offset
        if count>128 or start+count*ctypes.sizeof(LA)>len(b):raise OSError('privileges')
        priv=[]
        for i in range(count):
            v=LA.from_buffer(b,start+i*ctypes.sizeof(LA));name=ctypes.create_unicode_buffer(256);n=W.DWORD(256)
            if not a.LookupPrivilegeNameW(None,ctypes.byref(v.luid),name,ctypes.byref(n)):raise OSError('privilege_name')
            priv.append(name.value)
        b=info(25);integrity=sidstr(SA.from_buffer(b).sid)
        if not re.fullmatch(r'S-1-16-[0-9]+',integrity):raise OSError('integrity')
        elevation=number(20)
        if elevation not in (0,1):raise OSError('elevation')
        return dict(sid=user_sid,is_local=local,elevated=bool(elevation),elevation_type=number(18),integrity=int(integrity.rsplit('-',1)[1]),
                    session=number(12),primary=number(8)==1,groups=groups,privileges=priv)
    finally:k.CloseHandle(h)


def acl_valid(r,kind,m):
    """Inspect raw applicable/inherited ACEs, not an optimistic access test."""
    if (not valid_manifest(m) or not isinstance(r,dict) or set(r)!={'owner','directory','reparse','dacl','rules'} or r['reparse'] is not False or r['dacl'] is not True
            or type(r['directory']) is not bool or not isinstance(r['rules'],list) or not 1<=len(r['rules'])<=512):return False
    observer=m['observer_sid'];core=m['core_sid'];trusted=set(ADMINS);allowed={};owner=trusted.copy()
    if kind=='anchor':
        # TrustedInstaller is identified by the OS, not a string from a config.
        owner.add('trusted_installer')
        if r['owner'] not in owner or r['directory'] is not True:return False
        for a in r['rules']:
            if not ace_valid(a):return False
            if a['access']=='allow' and not a['flags']&8 and a['sid'] not in owner and a['mask']&REPLACE:return False
        return True
    if kind in ('runtime','runtime_file'):
        # An existing machine-wide immutable Python runtime may be generally
        # readable. Other principals still cannot write/replace/control it.
        owner.add('trusted_installer')
        if r['owner'] not in owner or (kind=='runtime_file' and r['directory']):return False
        return all(ace_valid(a) and (a['access']=='deny' or a['sid'] in owner or not(a['mask']&~READ)) for a in r['rules'])
    if kind in ('root','source','plan','code','manifest'):
        allowed={observer:READ}
        if kind in ('root','source','plan'):allowed[core]=READ
    elif kind in ('state','state_file'):
        allowed={observer:WRITE}
        if kind=='state_file':owner.add(observer)
    elif kind in ('request','request_file'):
        allowed={observer:WRITE,core:READ}
        if kind=='request_file':owner.add(observer)
    elif kind in ('inbox','receipt_file'):
        allowed={observer:READ,core:WRITE}
        if kind=='receipt_file':owner.add(core)
    else:return False
    if r['owner'] not in owner:return False
    # Ancestor and private root are directories, exact dynamic paths are files.
    if kind in ('root','source','plan','state','request','inbox') and not r['directory']:return False
    if kind in ('code','manifest','state_file','request_file','receipt_file') and r['directory']:return False
    grant={who:0 for who in allowed}
    for a in r['rules']:
        if not ace_valid(a):return False
        who=a['sid'];mask=a['mask'];applies=not a['flags']&8
        if a['access']=='deny':
            # Complex deny ordering is not enrollment proof. Reject all private deny ACEs.
            return False
        if who in trusted:continue
        # All private inheritable future rights matter even if inherit-only.
        if who not in allowed or mask&~allowed[who]:return False
        if applies:grant[who]|=mask
    return all(grant[who]&READ==READ and (allowed[who]==READ or grant[who]&0x1301bf==0x1301bf) for who in allowed)


def ace_valid(a):
    return (isinstance(a,dict) and set(a)=={'sid','access','flags','mask'} and isinstance(a['sid'],str) and len(a['sid'])<=256
            and a['access'] in ('allow','deny') and integer(a['flags'],0,31) and integer(a['mask'],0,0xffffffff)
            and not(a['flags']&12 and not a['flags']&3))


ACL_PS=r'''$ErrorActionPreference='Stop'
try {
 $paths=ConvertFrom-Json ([Environment]::GetEnvironmentVariable('MISHKA_STANDARD_ACL_PATHS'))
 if($paths.Count -gt 64){exit 2}
 $ti=[System.Security.Principal.NTAccount]::new('NT SERVICE','TrustedInstaller').Translate([System.Security.Principal.SecurityIdentifier]).Value
 $rows=@()
 foreach($path in $paths){
  $item=Get-Item -LiteralPath $path -Force
  $acl=Get-Acl -LiteralPath $path
  $raw=[System.Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(),0)
  if($null -eq $raw.Owner -or $null -eq $raw.DiscretionaryAcl -or $raw.DiscretionaryAcl.Count -gt 512 -or -not ([int]$raw.ControlFlags -band 4)){exit 2}
  $rules=@()
  foreach($ace in $raw.DiscretionaryAcl){
   if($ace -isnot [System.Security.AccessControl.CommonAce] -or $ace.IsCallback -or $null -eq $ace.SecurityIdentifier){exit 2}
   $access=switch($ace.AceQualifier.ToString()){ 'AccessAllowed'{'allow'} 'AccessDenied'{'deny'} default{exit 2} }
   $who=$ace.SecurityIdentifier.Value; if($who -ceq $ti){$who='trusted_installer'}
   $rules+=@{sid=$who;access=$access;flags=[int]$ace.AceFlags;mask=[uint32](([int64]$ace.AccessMask) -band 4294967295L)}
  }
  $owner=$raw.Owner.Value; if($owner -ceq $ti){$owner='trusted_installer'}
  $rows+=@{owner=$owner;directory=[bool]$item.PSIsContainer;reparse=[bool]([int]$item.Attributes -band 1024);dacl=$true;rules=@($rules)}
 }
 [Console]::Write((ConvertTo-Json -InputObject @($rows) -Compress -Depth 6))
}catch{exit 3}'''


def system32():
    if os.name!='nt':raise OSError('windows_required')
    b=ctypes.create_unicode_buffer(32768);n=ctypes.windll.kernel32.GetSystemDirectoryW(b,len(b))
    if not 0<n<len(b):raise OSError('system_directory')
    return native_path(b.value)


def fixed_drive(path):
    if os.name!='nt':return False
    root=ntpath.splitdrive(native_path(path))[0]+'\\';fn=ctypes.windll.kernel32.GetDriveTypeW;fn.argtypes=[W.LPCWSTR];fn.restype=W.UINT
    return fn(root)==3


def qrun(argv,timeout=6,env=None,limit=MAX_XML):
    try:
        p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,env=env,check=False)
        if p.returncode==0 and 1<=len(p.stdout)<=limit:return p.stdout
    except (OSError,subprocess.SubprocessError):pass
    return None


def native_acls(paths):
    if not 1<=len(paths)<=64:raise ValueError('acl_paths')
    for p in paths:
        if p!=ntpath.splitdrive(p)[0]+'\\':native_path(p)
    exe=ntpath.join(system32(),'WindowsPowerShell','v1.0','powershell.exe')
    raw=qrun([exe,'-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode(ACL_PS.encode('utf-16-le')).decode('ascii')],timeout=8,
             env={**os.environ,'MISHKA_STANDARD_ACL_PATHS':json.dumps(paths,ensure_ascii=True)},limit=MAX_XML)
    r=parse_json(raw,MAX_XML)
    if not isinstance(r,list) or len(r)!=len(paths):raise ValueError('acl_report')
    return r


def check_acls(m,pairs,read=native_acls):
    try:
        pairs=list(dict.fromkeys(pairs));paths=[p for p,_ in pairs]
        if len(set(paths))!=len(paths) or not 1<=len(paths)<=64:return False
        r=read(paths)
        return len(r)==len(pairs) and all(acl_valid(x,kind,m) for x,(_,kind) in zip(r,pairs))
    except (OSError,ValueError,TypeError,AttributeError,RecursionError):return False


def file_bytes(path,limit=MAX):
    p=Path(path);s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or getattr(s,'st_file_attributes',0)&0x400 or not 1<=s.st_size<=limit:raise ValueError('not_regular')
    with p.open('rb') as f:
        actual=os.fstat(f.fileno());raw=f.read(limit+1)
    after=p.lstat()
    if (actual.st_dev,actual.st_ino,actual.st_size,actual.st_mtime_ns)!=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns) or (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns)!=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns) or len(raw)!=s.st_size:raise ValueError('file_changed')
    return raw


def atomic(directory,name,value):
    if name not in (STATUS,CHALLENGE):raise ValueError('output_name')
    directory=Path(directory);tmp=directory/('.tmp-'+secrets.token_hex(8));target=directory/name
    raw=canon(value)
    if len(raw)>MAX:raise ValueError('output_size')
    if target.exists() or target.is_symlink():file_bytes(target)
    try:
        with tmp.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()


def ancestors(p):
    out=[];p=ntpath.dirname(p)
    while p:
        out.append(p)
        if p==ntpath.dirname(p):break
        p=ntpath.dirname(p)
    return out


def startup_preflight(m,manifest_path,expected):
    if os.name!='nt' or not valid_manifest(m):return 'enrollment_unproved'
    try:t=native_token();reason=token_reason(t,m['observer_sid'])
    except (OSError,ValueError,AttributeError):return 'token_unproved'
    if reason!='standard_batch':return reason
    try:
        if not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode:return 'python_flags'
        if not same(str(Path(__file__).resolve()),child(m,'source',SOURCE)) or not same(sys.executable,m['python']) or not same(str(Path(manifest_path).absolute()),child(m,'plan',MANIFEST)):return 'path_mismatch'
        if not fixed_drive(m['root']) or not fixed_drive(m['python']):return 'drive_unproved'
        files=[(m['python'],'runtime_file'),(child(m,'source',SOURCE),'code'),(child(m,'plan',MANIFEST),'manifest')]
        root_pairs=[(m['root'],'root')]+[(child(m,x),x) for x in ('source','plan','state','request','inbox')]
        # Admin-protected installed runtime and its stdlib/search roots. All
        # ancestors must resist unrelated account path replacement.
        pyroot=ntpath.dirname(m['python']);runtime=[(pyroot,'runtime')]
        for entry in sys.path:
            if not entry or not same(ntpath.commonpath([pyroot,native_path(entry)]),pyroot):return 'runtime_path'
            if Path(entry).exists() and not same(entry,pyroot):runtime.append((entry,'runtime'))
        direct={ntpath.normcase(p) for p,_ in files+root_pairs+runtime}
        anchor_paths=[]
        for p,_ in files+root_pairs+runtime:
            for parent in ancestors(p):
                if ntpath.normcase(parent) not in direct and parent not in anchor_paths:anchor_paths.append(parent)
        if not check_acls(m,files+root_pairs+runtime+[(p,'anchor') for p in anchor_paths]):return 'acl_unproved'
        if sha(file_bytes(manifest_path))!=expected or sha(canon(m))!=expected or sha(file_bytes(__file__))!=m['source_sha256'] or sha(file_bytes(m['python'],128*1024*1024))!=m['python_sha256']:return 'source_pin'
        return 'standard_batch'
    except (OSError,ValueError,TypeError,AttributeError,RecursionError):return 'enrollment_unproved'

# Strict fixed RSA public-key verification. RFC 8017 EMSA-PKCS1-v1_5 SHA-256
# encoding; no private key, no decryption/signing or flexible padding parser.
_SHA256_DI=bytes.fromhex('3031300d060960864801650304020105000420')

def rsa_verify(raw,signature,key):
    if not public_key(key) or not isinstance(signature,str) or not re.fullmatch(r'[0-9a-f]{768}',signature) or not isinstance(raw,bytes) or len(raw)>MAX:return False
    n=int(key,16);s=int(signature,16)
    if not 0<s<n:return False
    expected=_SHA256_DI+hashlib.sha256(raw).digest()
    encoded=b'\x00\x01'+b'\xff'*(384-len(expected)-3)+b'\x00'+expected
    return hmac.compare_digest(pow(s,65537,n).to_bytes(384,'big'),encoded)


def make_challenge(m,observer_epoch,wall,nonce=None):
    if not valid_manifest(m) or not epoch(observer_epoch) or not integer(wall,1,MAX_INT-CHALLENGE_MS):raise ValueError('challenge')
    nonce=secrets.token_hex(32) if nonce is None else nonce
    if not digest(nonce):raise ValueError('nonce')
    return dict(v=1,channel_id=m['channel_id'],observer_epoch=observer_epoch,nonce=nonce,issued_wall_ms=wall,expires_wall_ms=wall+CHALLENGE_MS)


def challenge_valid(c,m,wall):
    return (valid_manifest(m) and isinstance(c,dict) and set(c)=={'v','channel_id','observer_epoch','nonce','issued_wall_ms','expires_wall_ms'} and type(c['v']) is int and c['v']==1
            and c['channel_id']==m['channel_id'] and epoch(c['observer_epoch']) and digest(c['nonce']) and integer(c['issued_wall_ms'],1)
            and integer(c['expires_wall_ms'],1) and c['expires_wall_ms']-c['issued_wall_ms']==CHALLENGE_MS and integer(wall,1) and c['issued_wall_ms']<=wall<c['expires_wall_ms'])


def observation_valid(kind,v):
    if not isinstance(v,dict):return False
    if kind=='guest':
        if (set(v)!={'process','api','roles','active_visit'} or v['process'] not in ('owned','absent','foreign_or_unproven','unknown') or v['api'] not in ('ready','degraded','unreachable','auth_failed','unknown')
                or (v['active_visit'] is not None and v['active_visit'] is not True) or not isinstance(v['roles'],dict) or set(v['roles'])!=set(ROLE_NAMES)
                or any(x not in ('ready','failed','unknown','not_required') for x in v['roles'].values()) or any(v['roles'][r]=='not_required' for r in ROLE_NAMES if r!='rfid')):return False
        # No positive guest endpoint/API state from absent/unowned process.
        if v['process']!='owned' and (v['api'] in ('ready','degraded') or any(x in ('ready','not_required') for x in v['roles'].values())):return False
        return True
    if kind=='owner_native':
        return (set(v)=={'wsl_listed','wsl_shell','usbipd','native_roles'} and v['wsl_listed'] in ('running','stopped','unknown') and v['wsl_shell'] in ('responsive','unresponsive','unknown')
                and (v['wsl_listed']!='stopped' or v['wsl_shell']=='unknown') and v['usbipd'] in ('reachable','unavailable','unknown')
                and isinstance(v['native_roles'],dict) and set(v['native_roles'])=={'hid','lighting','audio','rfid'} and all(x in ('present','missing','code43','ambiguous','unknown') for x in v['native_roles'].values()))
    return False


def receipt_payload(m,c,kind,publisher_epoch,sequence,sampled_wall_ms,elapsed_ms,observation):
    if (kind not in CHANNELS or not challenge_valid(c,m,sampled_wall_ms) or not epoch(publisher_epoch) or not integer(sequence,1)
            or not integer(elapsed_ms,0,12000) or sampled_wall_ms-elapsed_ms<c['issued_wall_ms'] or not observation_valid(kind,observation)):
        raise ValueError('payload')
    return dict(v=1,channel_id=m['channel_id'],challenge_nonce=c['nonce'],observer_epoch=c['observer_epoch'],kind=kind,publisher_epoch=publisher_epoch,
                sequence=sequence,sampled_wall_ms=sampled_wall_ms,elapsed_ms=elapsed_ms,observation=observation)


def verify_receipt(m,c,kind,envelope,wall):
    try:
        if kind not in CHANNELS or not challenge_valid(c,m,wall) or not isinstance(envelope,dict) or set(envelope)!={'payload','signature'}:return None
        p=envelope['payload']
        if not isinstance(p,dict) or type(p.get('v')) is not int or p!=receipt_payload(m,c,kind,p['publisher_epoch'],p['sequence'],p['sampled_wall_ms'],p['elapsed_ms'],p['observation']) or not 0<=wall-p['sampled_wall_ms']<=RECEIPT_MS:return None
        if not rsa_verify(canon(p),envelope['signature'],m['public_keys'][kind]):return None
        return p
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):return None


class Channels:
    def __init__(self,m,*,observer_epoch=None):
        if not valid_manifest(m):raise ValueError('manifest')
        self.m=m;self.epoch=observer_epoch or uuid.uuid4().hex;self.current=None;self.lanes={};self.wall=None;self.mono=None
    def refresh(self,wall,mono,*,nonce=None):
        if not integer(wall,1,MAX_INT-CHALLENGE_MS) or not integer(mono):raise ValueError('clock')
        # A new observer epoch/nonce or discontinuity invalidates all older
        # responses; nothing can cross reboot, restart or clock domain change.
        jump=self.wall is not None and (mono<self.mono or wall<self.wall or abs((wall-self.wall)-(mono-self.mono))>CLOCK_STEP_MS)
        changed=jump or not challenge_valid(self.current,self.m,wall)
        if changed:
            self.current=make_challenge(self.m,self.epoch,wall,nonce);self.lanes={}
        self.wall,self.mono=wall,mono
        return changed
    def accept(self,kind,envelope,wall):
        if kind not in CHANNELS:return ('unknown',None,None)
        if self.m['public_keys'][kind] is None:return ('unenrolled',None,None)
        if envelope is None:return ('missing_or_unreadable',None,None)
        p=verify_receipt(self.m,self.current,kind,envelope,wall)
        if p is None:return ('invalid_or_stale',None,None)
        prev=self.lanes.get(kind);sig=sha(canon(p));publisher=p['publisher_epoch'];seq=p['sequence'];sample=p['sampled_wall_ms'];retired=set() if prev is None else prev['retired'].copy()
        if prev is not None:
            if publisher in retired:return ('previous',None,None)
            if publisher==prev['publisher']:
                if seq<prev['seq'] or sample<prev['sample'] or (seq==prev['seq'] and sig!=prev['digest']):return ('replayed',None,None)
                if seq==prev['seq']:return ('cached',p['observation'],wall-sample)
                if sample<=prev['sample']:return ('replayed',None,None)
            else:
                if sample<=prev['sample'] or len(retired)>=16:return ('previous',None,None)
                retired.add(prev['publisher'])
        self.lanes[kind]=dict(publisher=publisher,seq=seq,sample=sample,digest=sig,retired=retired)
        return ('fresh',p['observation'],wall-sample)


def decode(raw):
    if not isinstance(raw,bytes):raise ValueError('missing')
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):return raw.decode('utf-16')
    if b'\0' in raw:return raw.decode('utf-16-le')
    try:return raw.decode('utf-8-sig')
    except UnicodeError:return raw.decode('oem')


def boot_xml_valid(raw,expected):
    try:
        if not isinstance(raw,bytes) or not 1<=len(raw)<=MAX_XML or sha(raw)!=expected:return False
        s=decode(raw)
        if '<!DOCTYPE' in s.upper() or '<!ENTITY' in s.upper():return False
        r=ET.fromstring(s);q={'t':NS};action=r.find('t:Actions',q)
        return (action is not None and len(action)==1 and ntpath.basename((action.findtext('t:Exec/t:Command','',q)).strip('"')).casefold()=='wsl.exe'
                and r.findtext('t:Principals/t:Principal/t:LogonType','',q)=='S4U' and r.findtext('t:Settings/t:MultipleInstancesPolicy','',q)=='IgnoreNew')
    except (ValueError,UnicodeError,LookupError,ET.ParseError,AttributeError):return False


TASK_PS=r'''$ErrorActionPreference='Stop'
try{$s=New-Object -ComObject 'Schedule.Service';$s.Connect();$t=$s.GetFolder('\').GetTask('MISHKA-Clinical-Boot');[Console]::Write([int]$t.State)}catch{exit 3}'''


def read_boot(expected,*,run=qrun,base=None):
    base=system32() if base is None else base
    sch=ntpath.join(base,'schtasks.exe');ps=ntpath.join(base,'WindowsPowerShell','v1.0','powershell.exe')
    a=run([sch,'/query','/tn',BOOT,'/xml'],timeout=3)
    if a is None:return 'unknown'
    if not boot_xml_valid(a,expected):return 'mismatch'
    raw=run([ps,'-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode(TASK_PS.encode('utf-16-le')).decode('ascii')],timeout=3)
    try:value=TASK_STATES.get(int(decode(raw).strip()),'unknown')
    except (ValueError,UnicodeError,LookupError):value='unknown'
    if value!='unknown':
        b=run([sch,'/query','/tn',BOOT,'/xml'],timeout=3)
        if not boot_xml_valid(b,expected):return 'unknown' if b is None else 'mismatch'
    return value


def read_scm():
    """Numeric QueryServiceStatusEx only; no SERVICE_START/STOP or control handle."""
    unknown=dict(state='unknown',checkpoint=None,wait_hint_ms=None)
    if os.name!='nt':return unknown
    class S(ctypes.Structure):_fields_=[(x,W.DWORD) for x in ('type','state','accept','exit','specific','checkpoint','wait','pid','flags')]
    a=ctypes.WinDLL('advapi32',use_last_error=True)
    a.OpenSCManagerW.argtypes=[W.LPCWSTR,W.LPCWSTR,W.DWORD];a.OpenSCManagerW.restype=W.HANDLE
    a.OpenServiceW.argtypes=[W.HANDLE,W.LPCWSTR,W.DWORD];a.OpenServiceW.restype=W.HANDLE
    a.QueryServiceStatusEx.argtypes=[W.HANDLE,W.DWORD,ctypes.c_void_p,W.DWORD,ctypes.POINTER(W.DWORD)];a.QueryServiceStatusEx.restype=W.BOOL
    a.CloseServiceHandle.argtypes=[W.HANDLE];a.CloseServiceHandle.restype=W.BOOL
    manager=a.OpenSCManagerW(None,None,1)
    if not manager:return unknown
    try:
        service=a.OpenServiceW(manager,'WslService',4)
        if not service:return unknown
        try:
            s=S();n=W.DWORD()
            if not a.QueryServiceStatusEx(service,0,ctypes.byref(s),ctypes.sizeof(s),ctypes.byref(n)) or s.state not in SERVICE_STATES:return unknown
            return dict(state=SERVICE_STATES[s.state],checkpoint=s.checkpoint,wait_hint_ms=s.wait)
        finally:a.CloseServiceHandle(service)
    finally:a.CloseServiceHandle(manager)


def child_sample(expected,owner):
    if not digest(expected):raise ValueError('boot_sha')
    if token_reason(native_token(),owner)!='standard_batch':raise ValueError('token')
    # All actual native calls run inside a child with the parent's absolute deadline.
    return dict(boot_task=read_boot(expected),scm=read_scm())


def native_sample(m,*,run=qrun):
    unknown=dict(boot_task='unknown',scm=dict(state='unknown',checkpoint=None,wait_hint_ms=None))
    raw=run([m['python'],'-I','-S','-B',child(m,'source',SOURCE),'native-sample','--boot-sha256',m['boot_sha256'],'--observer-sid',m['observer_sid']],timeout=12,limit=4096)
    try:
        v=parse_json(raw,4096);s=v['scm']
        if (set(v)=={'boot_task','scm'} and v['boot_task'] in tuple(TASK_STATES.values())+('unknown','mismatch') and isinstance(s,dict) and set(s)=={'state','checkpoint','wait_hint_ms'}
                and ((s['state']=='unknown' and s['checkpoint'] is None and s['wait_hint_ms'] is None) or (s['state'] in SERVICE_STATES.values() and integer(s['checkpoint'],0,0xffffffff) and integer(s['wait_hint_ms'],0,0xffffffff)))):return v
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):pass
    return unknown


def read_envelope(m,kind):
    if kind not in CHANNELS:return None
    path=child(m,'inbox',kind+'.json')
    try:
        # Every actual dynamic input must be regular, local, admin/core-owned
        # with observer read-only. Check before AND after bounded file read.
        pairs=[(child(m,'inbox'),'inbox'),(path,'receipt_file')]
        if not check_acls(m,pairs):return None
        raw=file_bytes(path)
        if not check_acls(m,pairs):return None
        return parse_json(raw)
    except (OSError,ValueError,TypeError,RecursionError):return None


def safe_status(seq,wall,mono,native,guest,native_owner,*,native_age_ms=0,mode='observe_only'):
    if mode not in ('observe_only','simulate'):raise ValueError('mode')
    def summary(v):return dict(status=v[0],age_ms=v[2],observation=v[1])
    # Neither a fresh owner receipt nor an affirmative API value opens the
    # clinical admission fence or confers readiness. Account tokens/keys/paths
    # and raw scheduler or device strings never appear here.
    return dict(v=1,mode=mode,sequence=seq,sampled_wall_ms=wall,sampled_monotonic_ms=mono,
                observer='standard_batch' if mode=='observe_only' else 'synthetic',native=native,native_age_ms=native_age_ms,
                guest=summary(guest),owner_native=summary(native_owner),readiness='not_attested',actual_recovery_executor=False)


def output_checked(m,kind,name,value):
    directory=child(m,kind);target=child(m,kind,name);pairs=[(directory,kind)]
    p=Path(target)
    if p.exists() or p.is_symlink():pairs.append((target,kind+'_file'))
    if not check_acls(m,pairs):raise ValueError('output_acl')
    atomic(directory,name,value)
    if not check_acls(m,[(directory,kind),(target,kind+'_file')]):raise ValueError('output_acl')


class Lock:
    def __init__(self,m):self.m=m;self.f=None
    def __enter__(self):
        import msvcrt
        p=child(self.m,'state','observer.lock');directory=child(self.m,'state')
        if not check_acls(self.m,[(directory,'state')]):raise ValueError('lock_acl')
        if Path(p).exists() or Path(p).is_symlink():
            info=Path(p).lstat()
            if not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400 or not 0<=info.st_size<=1:raise ValueError('lock_file')
        self.f=open(p,'a+b')
        try:
            if not check_acls(self.m,[(p,'state_file')]):raise ValueError('lock_acl')
            self.f.seek(0);msvcrt.locking(self.f.fileno(),msvcrt.LK_NBLCK,1)
            self.f.seek(0,2)
            if self.f.tell()==0:self.f.write(b'0');self.f.flush();os.fsync(self.f.fileno())
            if self.f.tell()!=1:raise ValueError('lock_size')
            self.f.seek(0)
            return self
        except BaseException:self.f.close();self.f=None;raise
    def __exit__(self,*_):
        import msvcrt
        if self.f:
            try:self.f.seek(0);msvcrt.locking(self.f.fileno(),msvcrt.LK_UNLCK,1)
            finally:self.f.close();self.f=None


def watch(m,*,once=False):
    if os.name!='nt':raise OSError('windows_required')
    lanes=Channels(m);seq=0
    with Lock(m):
        while True:
            start=now_mono();w=now_wall()
            if lanes.refresh(w,start):output_checked(m,'request',CHALLENGE,lanes.current)
            # Native probe may time out. Heartbeat and receipt readback stay independent.
            n=native_sample(m);native_mono=now_mono();receipts={k:read_envelope(m,k) for k in CHANNELS};w=now_wall();mono=now_mono()
            # Clock jump DURING a native query invalidates its evidence and all
            # prior receipts before status is serialized.
            if lanes.refresh(w,mono):
                output_checked(m,'request',CHALLENGE,lanes.current);n=dict(boot_task='unknown',scm=dict(state='unknown',checkpoint=None,wait_hint_ms=None))
                receipts={k:None for k in CHANNELS};native_mono=mono
            native_age=max(0,mono-native_mono)
            if native_age>30000:n=dict(boot_task='unknown',scm=dict(state='unknown',checkpoint=None,wait_hint_ms=None))
            rows={k:lanes.accept(k,receipts[k],w) for k in CHANNELS};seq+=1
            output_checked(m,'state',STATUS,safe_status(seq,w,mono,n,rows['guest'],rows['owner_native'],native_age_ms=native_age))
            if once:return
            time.sleep(max(1,(PERIOD_MS-(now_mono()-start))/1000))


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command')
    for name in ('plan','run'):
        a=sub.add_parser(name);a.add_argument('--manifest',required=True,type=Path);a.add_argument('--manifest-sha256',required=True)
        if name=='run':a.add_argument('--once',action='store_true')
    a=sub.add_parser('native-sample',help=argparse.SUPPRESS);a.add_argument('--boot-sha256',required=True);a.add_argument('--observer-sid',required=True)
    a=p.parse_args(argv)
    if not a.command:p.print_help();return 0
    try:
        if a.command=='native-sample':sys.stdout.buffer.write(canon(child_sample(a.boot_sha256,a.observer_sid)));return 0
        raw=file_bytes(a.manifest);m=parse_json(raw)
        if not valid_manifest(m) or not digest(a.manifest_sha256) or sha(raw)!=a.manifest_sha256 or raw!=canon(m):raise ValueError('manifest')
        if a.command=='plan':sys.stdout.buffer.write(task_xml(m));return 0
        reason=startup_preflight(m,a.manifest,a.manifest_sha256)
        if reason!='standard_batch':
            print('Standard observer launch denied: '+reason,file=sys.stderr);return 22 if reason=='token_elevated' else 23
        watch(m,once=a.once);return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,subprocess.SubprocessError):
        print('Standard observer unavailable; no native action executed.',file=sys.stderr);return 24


if __name__=='__main__':raise SystemExit(main())
