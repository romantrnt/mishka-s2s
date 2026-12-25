"""Generate/validate a source-pinned, observe-only Windows scheduled-task plan.

No task create/run/end/delete, privilege change, WSL launch, or device action.
The only runtime action is the already sealed read-only host supervisor loop.
"""
from __future__ import annotations

import argparse
import base64
import csv
import ctypes
import hashlib
import io
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
import tempfile
import time
from types import ModuleType
import xml.etree.ElementTree as ET

TASK="MISHKA-Clinical-Healer-Observe"
BOOT="MISHKA-Clinical-Boot"
DESCRIPTION="MISHKA Clinical outer observe-only watchdog; no recovery authority"
NS="http://schemas.microsoft.com/windows/2004/02/mit/task"
FILES={"healer_policy.py":"bfbf5107067f269151b89f78428810ead75311ce4e29b1e73f0427bd1a344b97",
       "healer_probe.py":"053d69cf41f0ef33f6fdf5bc14688f67b9a125683f0842ed468f1f2a83360a16",
       "healer_supervisor.py":"4e2ae1e2f133e0813ca1d0547897caf01be0f317d98ba9e5e91cbfd224974f9b"}
LAUNCHER="healer_windows_launch.py"
MANIFEST="healer-launch-manifest.json"
XML="MISHKA-Clinical-Healer-Observe.xml"
LAUNCH_STATE="healer-launch-state.json"
LOCK="healer-launcher.lock"
MAX=64*1024
RESTART_COUNT=3
RESTART_INTERVAL="PT1M"
PHASES=("starting","running","exited","blocked")
REASONS=("startup_validated","observe_loop_entered","observer_exited","observer_unavailable","duplicate_launcher","invalid_enrollment","invalid_receipt")


def digest(value):return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{64}",value) is not None
def sid(value):return isinstance(value,str) and re.fullmatch(r"S-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}",value) is not None
def sha(data):return hashlib.sha256(data).hexdigest()
def wall():return time.time_ns()//1_000_000


def native_path(value):
    """Absolute canonical local Windows paths only; no expansion/UNC/ADS."""
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z]:\\[^\x00-\x1f\"<>|?*:%]+",value):
        raise ValueError("invalid_native_path")
    if len(value)>512 or "/" in value or "%" in value or value.endswith("\\"):
        raise ValueError("invalid_native_path")
    parts=value[3:].split("\\")
    if any(not x or x in (".","..") or x.endswith((".", " "))
           or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?",x,re.I)
           for x in parts):
        raise ValueError("invalid_native_path")
    if ntpath.normpath(value)!=value:raise ValueError("invalid_native_path")
    return value


def child(root,name):return native_path(ntpath.join(root,name))
def _same(a,b):return ntpath.normcase(a)==ntpath.normcase(b)


def canonical_manifest(root,python,owner,boot_sha,launcher_sha,python_sha,maintenance=False):
    root=native_path(root);python=native_path(python)
    if ntpath.basename(root).casefold()!=".mishka-clinical-healer":raise ValueError("private_root_name")
    if not sid(owner) or not all(digest(x) for x in (boot_sha,launcher_sha,python_sha)) or type(maintenance) is not bool:
        raise ValueError("invalid_enrollment")
    if ntpath.basename(python).lower() not in ("python.exe","pythonw.exe") or "windowsapps" in python.lower():
        raise ValueError("native_python_required")
    return dict(v=1,task=TASK,mode="observe",owner_sid=owner,root=root,
        source_dir=child(root,"source"),state_dir=child(root,"state"),guest_dir=child(root,"guest"),
        plan_dir=child(root,"plan"),python=python,python_sha256=python_sha,
        boot_task=BOOT,boot_task_xml_sha256=boot_sha,launcher_sha256=launcher_sha,
        source_sha256=FILES.copy(),remote_maintenance=maintenance)


def valid_manifest(value):
    try:
        if not isinstance(value,dict):return False
        expect=canonical_manifest(value["root"],value["python"],value["owner_sid"],value["boot_task_xml_sha256"],
            value["launcher_sha256"],value["python_sha256"],value["remote_maintenance"])
        return value==expect
    except (KeyError,ValueError,TypeError):return False


def manifest_bytes(m):
    if not valid_manifest(m):raise ValueError("invalid_enrollment")
    return (json.dumps(m,sort_keys=True,separators=(",",":"),ensure_ascii=True)+"\n").encode("ascii")


def arguments(m,manifest_sha):
    if not valid_manifest(m) or not digest(manifest_sha):raise ValueError("invalid_enrollment")
    return subprocess.list2cmdline(["-I","-B",child(m["source_dir"],LAUNCHER),"run",
        "--manifest",child(m["plan_dir"],MANIFEST),"--manifest-sha256",manifest_sha])


def task_xml(m):
    """Exact source-only task XML; explicit S4U, least privilege and bounded retry."""
    raw=manifest_bytes(m)
    ET.register_namespace("",NS)
    def tag(name):return "{"+NS+"}"+name
    root=ET.Element(tag("Task"),version="1.2")
    def add(parent,name,value=None,**attrs):
        node=ET.SubElement(parent,tag(name),attrs)
        if value is not None:node.text=value
        return node
    reg=add(root,"RegistrationInfo");add(reg,"Description",DESCRIPTION);add(reg,"URI","\\"+TASK)
    triggers=add(root,"Triggers")
    # triggerBaseType defaults ExecutionTimeLimit to PT72H independently of
    # Settings. Place its explicit zero before subtype-specific fields (XSD).
    boot=add(triggers,"BootTrigger");add(boot,"Enabled","true");add(boot,"ExecutionTimeLimit","PT0S");add(boot,"Delay","PT20S")
    logon=add(triggers,"LogonTrigger");add(logon,"Enabled","true");add(logon,"ExecutionTimeLimit","PT0S");add(logon,"UserId",m["owner_sid"]);add(logon,"Delay","PT20S")
    principals=add(root,"Principals")
    principal=add(principals,"Principal",id="HealerObserver")
    add(principal,"UserId",m["owner_sid"]);add(principal,"LogonType","S4U");add(principal,"RunLevel","LeastPrivilege")
    settings=add(root,"Settings")
    for name,value in (("MultipleInstancesPolicy","IgnoreNew"),("DisallowStartIfOnBatteries","false"),
        ("StopIfGoingOnBatteries","false"),("AllowHardTerminate","false"),("StartWhenAvailable","true"),
        ("RunOnlyIfNetworkAvailable","false"),("AllowStartOnDemand","true"),("Enabled","true"),
        ("Hidden","false"),("RunOnlyIfIdle","false"),("WakeToRun","false"),("ExecutionTimeLimit","PT0S"),
        ("Priority","7")):add(settings,name,value)
    retry=add(settings,"RestartOnFailure");add(retry,"Interval",RESTART_INTERVAL);add(retry,"Count",str(RESTART_COUNT))
    actions=add(root,"Actions",Context="HealerObserver");exe=add(actions,"Exec")
    add(exe,"Command",m["python"]);add(exe,"Arguments",arguments(m,sha(raw)));add(exe,"WorkingDirectory",m["source_dir"])
    return ET.tostring(root,encoding="utf-16",xml_declaration=True)


def _xml(raw):
    if not isinstance(raw,bytes) or not 1<=len(raw)<=MAX:raise ValueError("invalid_xml")
    if raw[:2] in (b"\xff\xfe",b"\xfe\xff"):text=raw.decode("utf-16")
    elif b"\0" in raw:text=raw.decode("utf-16-le")
    else:text=raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():raise ValueError("invalid_xml")
    return ET.fromstring(text)


def _shape(node):
    """Strict fingerprint; trigger XSD sequences retain their exact order.
    Actual scheduler-added optional/default fields are not assumed authorized.
    """
    children=tuple(_shape(c) for c in node)
    if node.tag not in ("{"+NS+"}BootTrigger","{"+NS+"}LogonTrigger"):
        children=tuple(sorted(children,key=repr))
    return (node.tag,tuple(sorted(node.attrib.items())),(node.text or "").strip(),children)


def identical_plan(raw,m):
    """Validates generated XML exactly. A normalized native export may differ:
    refuse replacement automatically, request review rather than assume identity.
    """
    try:return _shape(_xml(raw))==_shape(_xml(task_xml(m)))
    except (ValueError,ET.ParseError,UnicodeError,TypeError):return False


def _reparse(info):return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0)&0x400)


def _regular(path,*,max_bytes=MAX):
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or _reparse(info) or info.st_nlink!=1 or info.st_size>max_bytes:
        raise ValueError("unsafe_file")
    return info


def read_bytes(path,max_bytes=MAX):
    info=_regular(path,max_bytes=max_bytes)
    fd=os.open(path,os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0))
    with os.fdopen(fd,"rb") as f:
        if not os.path.samestat(info,os.fstat(f.fileno())):raise ValueError("replaced_file")
        raw=f.read(max_bytes+1)
    if len(raw)>max_bytes:raise ValueError("oversized_file")
    return raw


def unique_json(raw):
    def pairs(xs):
        result={}
        for k,v in xs:
            if k in result:raise ValueError("duplicate_field")
            result[k]=v
        return result
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError("nonfinite")))


def atomic_write(path,raw,*,create_only=False):
    if len(raw)>MAX:raise ValueError("oversized_file")
    try:
        old=read_bytes(path)
        if create_only:
            if old!=raw:raise ValueError("existing_plan_differs")
            return
    except FileNotFoundError:pass
    fd,tmp=tempfile.mkstemp(prefix=".healer-launch-",suffix=".next",dir=path.parent)
    try:
        if os.name!="nt":os.fchmod(fd,0o600)
        with os.fdopen(fd,"wb") as file:file.write(raw);file.flush();os.fsync(file.fileno())
        # Existing plan cannot be replaced by a differing file.
        if create_only:
            try:os.link(tmp,path)
            except FileExistsError:
                if read_bytes(path)!=raw:raise ValueError("existing_plan_differs")
        else:os.replace(tmp,path)
        if os.name!="nt":
            d=os.open(path.parent,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
            try:os.fsync(d)
            finally:os.close(d)
    finally:
        try:os.unlink(tmp)
        except FileNotFoundError:pass


def qrun(argv,*,env=None,timeout=5):
    """All production call sites are fixed read-only native commands."""
    try:
        p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         timeout=timeout,check=False,env=env)
        return p.stdout if p.returncode==0 and len(p.stdout)<=MAX else None
    except (OSError,subprocess.SubprocessError):return None


def _text(raw):
    if not isinstance(raw,bytes):raise ValueError("native_query_failed")
    if raw[:2] in (b"\xff\xfe",b"\xfe\xff"):return raw.decode("utf-16")
    if b"\0" in raw:return raw.decode("utf-16-le")
    try:return raw.decode("utf-8-sig")
    except UnicodeError:return raw.decode("oem")


ACL_SCRIPT=r"""
$ErrorActionPreference='Stop'
try {
 $path=[Environment]::GetEnvironmentVariable('MISHKA_HEALER_ACL_PATH')
 $want=[Environment]::GetEnvironmentVariable('MISHKA_HEALER_ACL_SID')
 $token=[System.Security.Principal.WindowsIdentity]::GetCurrent()
 if($token.User.Value -cne $want){exit 2}
 $item=Get-Item -LiteralPath $path -Force
 if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){exit 2}
 $acl=Get-Acl -LiteralPath $path
 if($acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -cne $want){exit 2}
 $owners=@($want,'S-1-5-18','S-1-5-32-544')
 $rules=$acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])
 $full=$false
 foreach($r in $rules){
   if($r.AccessControlType -eq 'Allow'){
     if($owners -notcontains $r.IdentityReference.Value){exit 2}
     if($r.IdentityReference.Value -eq $want -and
       (($r.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::Modify) -eq [System.Security.AccessControl.FileSystemRights]::Modify)){$full=$true}
   }
 }
 if(-not $full){exit 2}
 [Console]::Write('private')
}catch{exit 3}
"""
# Existing profile is a path anchor, not our new private receipt directory.
# Inspect raw DACL common ACE masks, including inherited ACEs. Return only
# closed booleans/enum/masks, never the existing owner's or outsider's SID.
ANCHOR_ACL_SCRIPT=r"""
$ErrorActionPreference='Stop'
try {
 $path=[Environment]::GetEnvironmentVariable('MISHKA_HEALER_ACL_PATH')
 $want=[Environment]::GetEnvironmentVariable('MISHKA_HEALER_ACL_SID')
 $kind=[Environment]::GetEnvironmentVariable('MISHKA_HEALER_ANCHOR_KIND')
 if(@('profile','ancestor','drive_root') -notcontains $kind){exit 2}
 if($kind -eq 'drive_root' -and [IO.Path]::GetPathRoot($path) -cne $path){exit 2}
 $token=[System.Security.Principal.WindowsIdentity]::GetCurrent()
 if($token.User.Value -cne $want){exit 2}
 $item=Get-Item -LiteralPath $path -Force
 if(-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){exit 2}
 $acl=Get-Acl -LiteralPath $path
 $raw=[System.Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(),0)
 if($null -eq $raw.DiscretionaryAcl -or
    -not ($raw.ControlFlags -band [System.Security.AccessControl.ControlFlags]::DiscretionaryAclPresent)){exit 2}
 $owners=@($want,'S-1-5-18','S-1-5-32-544')
 if($kind -eq 'drive_root'){
   $ti=[System.Security.Principal.NTAccount]::new('NT SERVICE','TrustedInstaller')
   $owners+=($ti.Translate([System.Security.Principal.SecurityIdentifier]).Value)
 }
 if($null -eq $raw.Owner -or $raw.DiscretionaryAcl.Count -gt 256){exit 2}
 $rules=@()
 foreach($ace in $raw.DiscretionaryAcl){
   if($ace -isnot [System.Security.AccessControl.CommonAce] -or $ace.IsCallback -or $null -eq $ace.SecurityIdentifier){exit 2}
   $access=switch($ace.AceQualifier.ToString()){ 'AccessAllowed'{'allow'} 'AccessDenied'{'deny'} default{exit 2} }
   $mask=[uint32](([int64]$ace.AccessMask) -band 4294967295L)
   $rules+=@{trusted=($owners -contains $ace.SecurityIdentifier.Value);access=$access;flags=[int]$ace.AceFlags;mask=$mask}
 }
 [Console]::Write((@{v=1;kind=$kind;owner_trusted=($owners -contains $raw.Owner.Value);
    directory=$true;reparse=$false;dacl_present=$true;rules=@($rules)}|ConvertTo-Json -Compress -Depth 4))
}catch{exit 3}
"""
# Specific read/list/execute/traverse and Synchronize only; all generic and
# unknown bits are denied rather than guessed. ACE flags: inherited 0x10,
# inherit-only 0x08; applicable direct and inherited rules both scrutinized.
ANCHOR_READ_MASK=0x00000001|0x00000008|0x00000020|0x00000080|0x00020000|0x00100000


def parent_anchor_report_valid(report,kind="profile"):
    if (kind not in ("profile","ancestor","drive_root") or not isinstance(report,dict)
            or set(report)!={"v","kind","owner_trusted","directory","reparse","dacl_present","rules"}
            or type(report["v"]) is not int or report["v"]!=1 or report["kind"]!=kind or report["owner_trusted"] is not True or report["directory"] is not True
            or report["reparse"] is not False or report["dacl_present"] is not True):return False
    # Fixed drive root may allow creating a sibling directory, which cannot
    # replace the known existing profile path. Never allow create-file or
    # delete/delete-child/change ACL/owner/generic mutation rights.
    allowed=ANCHOR_READ_MASK|(0x4 if kind=="drive_root" else 0)
    rules=report["rules"]
    if not isinstance(rules,list) or not 1<=len(rules)<=256:return False
    for ace in rules:
        if (not isinstance(ace,dict) or set(ace)!={"trusted","access","flags","mask"}
                or type(ace["trusted"]) is not bool or ace["access"] not in ("allow","deny")
                or type(ace["flags"]) is not int or not 0<=ace["flags"]<=31
                or type(ace["mask"]) is not int or not 0<=ace["mask"]<=0xffffffff
                or ace["flags"]&12 and not ace["flags"]&3):return False
        # Inherit-only ACE cannot mutate this existing directory. Every
        # actual child has its own strict independent ACL check.
        if ace["access"]=="allow" and not ace["trusted"] and not ace["flags"]&8:
            if ace["mask"] & ~allowed:return False
    return True


# No native task XML is logged. Only exact absent/present/unknown marker.
QUERY_SCRIPT=r"""
$ErrorActionPreference='Stop'
try{
 $service=New-Object -ComObject 'Schedule.Service'
 $service.Connect()
 try{$task=$service.GetFolder('\').GetTask('MISHKA-Clinical-Healer-Observe')}
 catch{
  $err=$_.Exception
  while($null -ne $err){
   if($err.HResult -eq -2147024894){[Console]::Write('absent');exit 0}
   $err=$err.InnerException
  }
  exit 2
 }
 $xml=$task.Xml
 [Console]::Write('present:'+[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($xml)))
}catch{exit 3}
"""


class Native:
    def __init__(self,*,run=qrun,system32=None):
        if system32 is None:
            if os.name!="nt":raise OSError("windows_required")
            # Native system path from Windows API, not an arbitrary env override.
            buffer=ctypes.create_unicode_buffer(32768)
            n=ctypes.windll.kernel32.GetSystemDirectoryW(buffer,len(buffer))
            if not 0<n<len(buffer):raise OSError("system_path")
            system32=Path(buffer.value)
        self.system32=Path(system32);self.run=run
        if not self.system32.is_absolute():raise ValueError("system_path")

    def _exe(self,name):return str(self.system32/name)

    def identity(self):
        try:
            raw=self.run([self._exe("whoami.exe"),"/user","/fo","csv","/nh"])
            rows=list(csv.reader(io.StringIO(_text(raw))))
            if len(rows)==1 and len(rows[0])==2 and sid(rows[0][1].strip().upper()):
                return rows[0][1].strip().upper()
        except (ValueError,UnicodeError,LookupError,csv.Error):pass
        raise ValueError("unknown_owner")

    def limited(self):
        if os.name!="nt":return False
        from ctypes import wintypes as W
        token=W.HANDLE();elevated=W.DWORD();length=W.DWORD()
        k=ctypes.windll.kernel32;a=ctypes.windll.advapi32
        a.OpenProcessToken.argtypes=[W.HANDLE,W.DWORD,ctypes.POINTER(W.HANDLE)]
        a.OpenProcessToken.restype=W.BOOL
        a.GetTokenInformation.argtypes=[W.HANDLE,ctypes.c_int,ctypes.c_void_p,W.DWORD,ctypes.POINTER(W.DWORD)]
        a.GetTokenInformation.restype=W.BOOL
        k.GetCurrentProcess.restype=W.HANDLE
        k.CloseHandle.argtypes=[W.HANDLE]
        if not a.OpenProcessToken(k.GetCurrentProcess(),0x0008,ctypes.byref(token)):return False
        try:return bool(a.GetTokenInformation(token,20,ctypes.byref(elevated),ctypes.sizeof(elevated),ctypes.byref(length))
                        and elevated.value==0 and length.value==ctypes.sizeof(elevated))
        finally:k.CloseHandle(token)

    def local_drive(self,value):
        if os.name!="nt":return False
        from ctypes import wintypes as W
        root=ntpath.splitdrive(native_path(value))[0]+"\\"
        op=ctypes.windll.kernel32.GetDriveTypeW
        op.argtypes=[W.LPCWSTR];op.restype=W.UINT
        return op(root)==3 # DRIVE_FIXED; deny mapped, UNC, removable and unknown.

    def _powershell(self,script,env=None):
        code=base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        exe=self._exe("WindowsPowerShell/v1.0/powershell.exe")
        return self.run([exe,"-NoProfile","-NonInteractive","-EncodedCommand",code],env=env,timeout=6)

    def acl(self,path,owner):
        env={**os.environ,"MISHKA_HEALER_ACL_PATH":str(path),"MISHKA_HEALER_ACL_SID":owner}
        raw=self._powershell(ACL_SCRIPT,env)
        try:return _text(raw).strip()=="private"
        except (ValueError,UnicodeError,LookupError):return False

    def parent_anchor(self,path,owner,kind="profile"):
        if kind not in ("profile","ancestor","drive_root"):return False
        env={**os.environ,"MISHKA_HEALER_ACL_PATH":str(path),"MISHKA_HEALER_ACL_SID":owner,"MISHKA_HEALER_ANCHOR_KIND":kind}
        raw=self._powershell(ANCHOR_ACL_SCRIPT,env)
        try:return parent_anchor_report_valid(unique_json(_text(raw)),kind)
        except (ValueError,TypeError,UnicodeError,LookupError,RecursionError):return False

    def profile(self):
        raw=self._powershell("[Console]::Write([Environment]::GetFolderPath('UserProfile'))")
        try:return native_path(_text(raw).strip())
        except (ValueError,UnicodeError,LookupError):raise ValueError("native_profile_unverified") from None

    def native_sha(self,path):
        raw=self.run([self._exe("certutil.exe"),"-hashfile",str(path),"SHA256"],timeout=8)
        try:
            lines=[re.sub(r"\s+","",line).lower() for line in _text(raw).splitlines()]
            values=[x for x in lines if digest(x)]
            return values[0] if len(values)==1 else None
        except (ValueError,UnicodeError,LookupError):return None

    def boot_xml(self):return self.run([self._exe("schtasks.exe"),"/query","/tn",BOOT,"/xml"])

    def observer(self):
        raw=self._powershell(QUERY_SCRIPT)
        try:
            text=_text(raw).strip()
            if text=="absent":return "absent",None
            if text.startswith("present:"):
                decoded=base64.b64decode(text[8:],validate=True)
                if len(decoded)<=MAX:return "present",decoded
        except (ValueError,UnicodeError,LookupError):pass
        return "unknown",None


class Filesystem:
    """Actual local native-path checks. Test seams inject only synthetic paths."""
    def path(self,v):return Path(native_path(v))

    def private(self,v,owner,native):
        p=self.path(v)
        info=p.lstat()
        if _reparse(info) or not stat.S_ISDIR(info.st_mode):return False
        if any(_reparse(parent.lstat()) for parent in p.parents):return False
        return native.acl(p,owner)

    def parent_anchor(self,v,owner,native,kind="profile"):
        if kind=="drive_root":
            if not isinstance(v,str) or not re.fullmatch(r"[A-Za-z]:\\",v):return False
            p=Path(v)
        else:p=self.path(v)
        info=p.lstat()
        if _reparse(info) or not stat.S_ISDIR(info.st_mode):return False
        if any(_reparse(parent.lstat()) for parent in p.parents):return False
        return native.parent_anchor(p,owner,kind)

    def pinned_file(self,v,expected,owner,native,*,private=True,max_bytes=MAX):
        p=self.path(v)
        if any(_reparse(parent.lstat()) for parent in p.parents):return None
        raw=read_bytes(p,max_bytes=max_bytes)
        if sha(raw)!=expected or native.native_sha(p)!=expected:return None
        if private and not native.acl(p,owner):return None
        return raw


class LauncherLock:
    def __init__(self,state):self.state=state;self.fd=None
    def __enter__(self):
        p=self.state/LOCK
        try:_regular(p)
        except FileNotFoundError:pass
        fd=os.open(p,os.O_RDWR|os.O_CREAT|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0),0o600)
        try:
            if not os.path.samestat(os.fstat(fd),_regular(p)):raise ValueError("unsafe_lock")
            if os.name=="nt":
                import msvcrt
                os.lseek(fd,0,os.SEEK_SET);msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.fd=fd;return self
        except BaseException:os.close(fd);raise
    def __exit__(self,*_):
        if self.fd is not None:os.close(self.fd);self.fd=None


def _valid_launch_receipt(r):
    if not isinstance(r,dict) or set(r)!={"v","mode","phase","reason","wall_ms","recent"} or r["v"]!=1 or r["mode"]!="observe":return False
    def good(x):
        return (isinstance(x,dict) and set(x)=={"phase","reason","wall_ms"} and x["phase"] in PHASES and x["reason"] in REASONS
                and type(x["wall_ms"]) is int and 0<x["wall_ms"]<(1<<53))
    return (good({k:r[k] for k in ("phase","reason","wall_ms")}) and isinstance(r["recent"],list)
            and 1<=len(r["recent"])<=8 and all(good(x) for x in r["recent"])
            and r["recent"][-1]=={k:r[k] for k in ("phase","reason","wall_ms")})


def launch_receipt(directory,phase,reason,*,now=wall):
    if phase not in PHASES or reason not in REASONS:raise ValueError("invalid_receipt")
    try:r=unique_json(read_bytes(directory/LAUNCH_STATE))
    except FileNotFoundError:r=None
    if r is not None and not _valid_launch_receipt(r):raise ValueError("invalid_receipt")
    row=dict(phase=phase,reason=reason,wall_ms=now())
    data={"v":1,"mode":"observe",**row,"recent":((r["recent"] if r else [])+[row])[-8:]}
    atomic_write(directory/LAUNCH_STATE,(json.dumps(data,separators=(",",":"),sort_keys=True)+"\n").encode("ascii"))
    return data


def verify_files(m,native,fs):
    """All executable source bytes verified before any supervisor import."""
    if not valid_manifest(m) or native.identity()!=m["owner_sid"] or not native.limited():
        raise ValueError("invalid_enrollment")
    profile=native.profile()
    if not _same(m["root"],child(profile,".mishka-clinical-healer")):
        raise ValueError("wrong_profile_root")
    if not all(native.local_drive(v) for v in (profile,m["root"],m["source_dir"],m["state_dir"],m["guest_dir"],m["plan_dir"],m["python"])):
        raise ValueError("nonlocal_drive")
    if not fs.parent_anchor(profile,m["owner_sid"],native):
        raise ValueError("profile_acl_unverified")
    drive_root=ntpath.splitdrive(profile)[0]+"\\"
    ancestor=ntpath.dirname(profile)
    # A hostile ancestor's DeleteChild can replace a trusted profile. Check
    # every existing nonroot ancestor; root separately allows only sibling
    # directory creation on the fixed drive (not existing-path control).
    while not _same(ancestor,drive_root):
        if not fs.parent_anchor(ancestor,m["owner_sid"],native,"ancestor"):
            raise ValueError("ancestor_acl_unverified")
        parent=ntpath.dirname(ancestor)
        if parent==ancestor:raise ValueError("invalid_profile_root")
        ancestor=parent
    if not fs.parent_anchor(drive_root,m["owner_sid"],native,"drive_root"):
        raise ValueError("drive_anchor_unverified")
    if not all(fs.private(m[k],m["owner_sid"],native) for k in ("root","source_dir","state_dir","guest_dir","plan_dir")):
        raise ValueError("private_directory_unverified")
    paths=dict(FILES);paths[LAUNCHER]=m["launcher_sha256"]
    verified={}
    for name,expected in paths.items():
        raw=fs.pinned_file(child(m["source_dir"],name),expected,m["owner_sid"],native)
        if raw is None:raise ValueError("source_hash_mismatch")
        verified[name]=raw
    # Native interpreter itself is pinned, but not assumed to be a private user file.
    if fs.pinned_file(m["python"],m["python_sha256"],m["owner_sid"],native,private=False,max_bytes=128*1024*1024) is None:
        raise ValueError("python_hash_mismatch")
    return verified


def sealed_modules(verified,source):
    """Execute the already verified module bytes, not a second disk read or PYTHONPATH."""
    modules={}
    for name in ("healer_policy","healer_probe","healer_supervisor"):
        if name in sys.modules:raise ValueError("unexpected_preloaded_module")
        module=ModuleType(name);module.__file__=child(source,name+".py");module.__package__=""
        sys.modules[name]=module
        try:exec(compile(verified[name+".py"],module.__file__,"exec"),module.__dict__)
        except BaseException:sys.modules.pop(name,None);raise
        modules[name]=module
    return modules["healer_supervisor"],modules["healer_probe"]


def plan(m,native,fs):
    verified=verify_files(m,native,fs)
    # Boot digest and shape verified at enrollment. Future Boot failures must
    # NOT prevent observation at startup; runtime reads current task state.
    # Load only the already verified pure/read-only probe code.
    _,probe=sealed_modules(verified,m["source_dir"])
    raw=native.boot_xml()
    if probe.task_xml_identity(raw)!=m["boot_task_xml_sha256"]:raise ValueError("boot_identity_unverified")
    existing,prior=native.observer()
    if existing=="unknown" or existing=="present" and not identical_plan(prior,m):
        raise ValueError("observer_name_unverified")
    directory=fs.path(m["plan_dir"])
    payload=manifest_bytes(m);xml=task_xml(m)
    if not identical_plan(xml,m):raise ValueError("invalid_generated_xml")
    atomic_write(directory/MANIFEST,payload,create_only=True)
    atomic_write(directory/XML,xml,create_only=True)
    # Prove native Windows sees the same bytes rather than a Store redirect.
    if native.native_sha(directory/MANIFEST)!=sha(payload) or native.native_sha(directory/XML)!=sha(xml):
        raise ValueError("native_plan_unverified")
    return dict(v=1,task=TASK,mode="observe",plan_generated=True,task_installed=False,
                existing_task=existing,manifest_sha256=sha(payload),xml_sha256=sha(xml),
                live_recovery_available=False)


def run_manifest(m,expected,manifest_path,native,fs,*,load=sealed_modules,once=False):
    if not valid_manifest(m) or not digest(expected):raise ValueError("invalid_enrollment")
    if not _same(native_path(manifest_path),child(m["plan_dir"],MANIFEST)):raise ValueError("manifest_path_mismatch")
    actual=fs.path(manifest_path)
    raw=read_bytes(actual)
    if raw!=manifest_bytes(m) or sha(raw)!=expected or native.native_sha(actual)!=expected:
        raise ValueError("manifest_hash_mismatch")
    verified=verify_files(m,native,fs)
    if not native.acl(actual,m["owner_sid"]):raise ValueError("manifest_acl")
    state=fs.path(m["state_dir"])
    # Do NOT query/require Boot task availability before entering the loop.
    # Its loss is exactly a reason to run the independent observer.
    with LauncherLock(state):
        launch_receipt(state,"starting","startup_validated")
        try:
            supervisor,_=load(verified,m["source_dir"])
            launch_receipt(state,"running","observe_loop_entered")
            supervisor.host_watch(state,fs.path(m["guest_dir"]),m["boot_task_xml_sha256"],
                                  once=once,maintenance=m["remote_maintenance"])
            launch_receipt(state,"exited","observer_exited")
        except KeyboardInterrupt:
            launch_receipt(state,"exited","observer_exited")
        except (OSError,ValueError,RuntimeError,KeyError,AttributeError,RecursionError):
            launch_receipt(state,"blocked","observer_unavailable")
            raise


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action")
    make=sub.add_parser("plan",help="write only exact private XML/manifest; never register a task")
    make.add_argument("--root",required=True);make.add_argument("--boot-sha256",required=True)
    make.add_argument("--remote-maintenance",action="store_true")
    run=sub.add_parser("run",help="read-only host supervisor")
    run.add_argument("--manifest",required=True);run.add_argument("--manifest-sha256",required=True)
    run.add_argument("--once",action="store_true")
    a=parser.parse_args(argv)
    if not a.action:parser.print_help();return 0
    try:
        if os.name!="nt":raise OSError("windows_required")
        n=Native();fs=Filesystem()
        if a.action=="plan":
            root=native_path(a.root)
            launcher=Path(__file__).absolute()
            expected=child(child(root,"source"),LAUNCHER)
            if not _same(native_path(str(launcher)),expected):raise ValueError("launcher_location")
            python=native_path(sys.executable)
            launcher_sha=sha(read_bytes(launcher))
            python_sha=n.native_sha(Path(python))
            m=canonical_manifest(root,python,n.identity(),a.boot_sha256,launcher_sha,python_sha,a.remote_maintenance)
            print(json.dumps(plan(m,n,fs),separators=(",",":"),sort_keys=True))
        else:
            path=native_path(a.manifest)
            m=unique_json(read_bytes(Path(path)))
            if not valid_manifest(m) or not _same(native_path(sys.executable),m["python"]):
                raise ValueError("interpreter_mismatch")
            if not _same(native_path(str(Path(__file__).absolute())),child(m["source_dir"],LAUNCHER)):
                raise ValueError("launcher_location")
            run_manifest(m,a.manifest_sha256,path,n,fs,once=a.once)
        return 0
    except KeyboardInterrupt:return 0
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError,RecursionError,ET.ParseError):
        print("Healer observer launcher unavailable; no task or recovery action executed.",file=sys.stderr)
        return 2


if __name__=="__main__":raise SystemExit(main())
