"""Native, scoped browser app window lease for the local engineering observer.

Only an explicitly launched, PID-and-creation-time-bound dedicated browser process
with the actual same Windows token and exact app arguments is eligible. Never read
unrelated window titles or close/terminate a browser process.
"""
from __future__ import annotations

import json
import http.client
import hmac
import math
import ntpath
import os
import re
import stat
import subprocess
import sys
import time
from urllib.parse import unquote,urlsplit

MARKER="mishka-observer-window-v1"
TITLE=("Mishka · Engineering","Mishka · Signal desk","Mishka Engineering")
SUFFIX=("Microsoft Edge","Google Chrome")
BROWSER_CLASS="Chrome_WidgetWin_1"
BOOTSTRAP_TITLE="Mishka · Engineering — connecting"
RECOVERY_GRACE=30.
NATIVE_LEASE_MUTEX=r"Local\MishkaServerDesk-WindowOpen-v2"
# Exact Chromium local-error titles for the fixed observer port; never accept
# arbitrary error text, other origins, or unknown normal browser windows.
LOCAL_ERROR_TITLES=("127.0.0.1","127.0.0.1:18136")


def norm(value):
    return ntpath.normcase(ntpath.normpath(value))


def observer_title(value):
    return any(value==title or any(value==title+" - "+suffix for suffix in SUFFIX) for title in TITLE)


def _exact_title(value,choices):
    return any(value==title or any(value==title+" - "+suffix for suffix in SUFFIX) for title in choices)


def bootstrap_title(value):return _exact_title(value,(BOOTSTRAP_TITLE,))


def recoverable_title(value):return observer_title(value) or bootstrap_title(value) or _exact_title(value,LOCAL_ERROR_TITLES)


def valid_scope(exe,profile,local_appdata=None):
    if not isinstance(exe,str) or not isinstance(profile,str):return False
    drive,tail=ntpath.splitdrive(norm(exe))
    allowed={norm(r"\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
             norm(r"\Program Files\Microsoft\Edge\Application\msedge.exe"),
             norm(r"\Program Files\Google\Chrome\Application\chrome.exe")}
    return (bool(drive) and tail in allowed
            and norm(profile).endswith(norm(r"\MishkaServerDesk\Browser")) and ntpath.isabs(profile)
            and (local_appdata is None or bool(local_appdata) and norm(profile)==norm(ntpath.join(local_appdata,"MishkaServerDesk","Browser"))))


def authorized_uri(uri,profile):
    try:
        p=urlsplit(uri)
        if p.scheme!="file" or p.netloc or p.query or p.fragment:return False
        path=unquote(p.path)
        if len(path)>2 and path[0]=="/" and path[2]==":":path=path[1:]
        path=norm(path)
        root=norm(ntpath.join(ntpath.dirname(profile),"launch"))
        return (ntpath.dirname(path)==root and re.fullmatch(r"open-[a-z0-9_]{8}\.html",ntpath.basename(path)) is not None)
    except (TypeError,ValueError):
        return False


def matches_app_arguments(args,exe,profile,*,verified_image=False):
    if not isinstance(args,list) or not args or not all(isinstance(a,str) for a in args):return False
    if norm(args[0])!=norm(exe):
        # WSL interop can supply literal "msedge.exe" instead of an absolute
        # argv[0]. This is only an alias for an already proven native image:
        # exact leaf, no path syntax, no other browser or relative directory.
        leaf=ntpath.basename(exe).casefold()
        if not (verified_image and leaf in {"msedge.exe","chrome.exe"} and args[0].casefold()==leaf):
            return False
    def select(flag):
        values=[]
        for arg in args[1:]:
            name,sep,value=arg.partition("=")
            if name.casefold()==flag:
                if not sep or not value:return []
                values.append(value)
        return values
    profiles,apps=select("--user-data-dir"),select("--app")
    child=any(arg.partition("=")[0].casefold()=="--type" for arg in args[1:])
    return (not child and len(profiles)==len(apps)==1 and norm(profiles[0])==norm(profile)
            and authorized_uri(apps[0],profile))


def valid_lease(lease,exe,profile,*,pending_allowed=True):
    """Closed persisted lease schema; unresolved zero-pair never claims PID ownership."""
    required={'marker','pid','creation','exe','profile','epoch','launched','confirmed'}
    if not isinstance(lease,dict) or not required<=lease.keys() or set(lease)-required-{'acknowledged','pending'}:return False
    if 'acknowledged' in lease and type(lease['acknowledged']) is not bool:return False
    if lease['marker']!=MARKER or not all(isinstance(lease[k],str) for k in ('exe','profile','epoch')):return False
    if norm(lease['exe'])!=norm(exe) or norm(lease['profile'])!=norm(profile) or not 1<=len(lease['epoch'])<=128:return False
    if type(lease['confirmed']) is not bool or not all(type(lease[k]) is int and 0<=lease[k]<2**64 for k in ('pid','creation')):return False
    if not (0<lease['pid']<2**32 and lease['creation']>0 or lease['pid']==lease['creation']==0 and not lease['confirmed']):return False
    if type(lease['launched']) not in (int,float) or not math.isfinite(lease['launched']) or lease['launched']<=0:return False
    if 'pending' not in lease:return True
    marker=lease['pending']
    if (not pending_allowed or lease['confirmed'] or 'acknowledged' in lease
            or not isinstance(marker,dict) or set(marker)!={'attempt','prior'} or not isinstance(marker['attempt'],str)
            or re.fullmatch(r'[0-9a-f]{32}',marker['attempt']) is None):return False
    prior=marker['prior']
    return prior is None or valid_lease(prior,exe,profile,pending_allowed=False) and prior['pid']>0

def recovery_prior(lease,exe,profile,epoch,now):
    """Prior actual authenticated client only, never infer a confirmed state."""
    if not valid_lease(lease,exe,profile) or lease['confirmed'] or not 0<=now-lease['launched'] or now-lease['launched']<RECOVERY_GRACE:return None
    prior=lease.get('pending',{}).get('prior') if 'pending' in lease else lease if lease['pid']>0 else None
    if prior is None or prior['pid']<=0 or prior.get('acknowledged') is not True:return None
    return prior

def recovery_vacancy(req,api,now):
    prior=recovery_prior(req.get('lease'),req['exe'],req['profile'],req['epoch'],now)
    if prior is None:return False
    vacant=getattr(api,'recovery_profile_vacant',None)
    if vacant is None:return False
    # Positive absence of the exact old PID, not different birth, inaccessible
    # identity, an empty HWND list, or a stale broker receipt.
    tracked=req['lease']['pid']
    def absent():
        return api.identity(prior['pid']) is None and (not tracked or tracked==prior['pid'] or api.identity(tracked) is None)
    if not absent() or vacant(prior,req['exe'],req['profile']) is not True:return False
    return absent()

def matching_identity(lease,exe,profile,api):
    if not isinstance(lease,dict) or lease.get("marker")!=MARKER:return False
    pid=lease.get("pid");ctime=lease.get("creation")
    if type(pid) is not int or not 0<pid<2**32 or type(ctime) is not int or not 0<ctime<2**64:return False
    try:
        if norm(lease["exe"])!=norm(exe) or norm(lease["profile"])!=norm(profile) or not isinstance(lease.get("epoch"),str):return False
        info=api.identity(pid)
        return bool(info and info[0]==ctime and norm(info[1])==norm(exe))
    except (KeyError,TypeError,ValueError):
        return False


def owned(lease,exe,profile,api):
    if not matching_identity(lease,exe,profile,api):return False
    try:return bool(api.scope(lease["pid"],lease["creation"],exe,profile))
    except (OSError,ValueError,TypeError):return False


def lease_for(pid,exe,profile,epoch,api,now):
    if type(pid) is not int or not 0<pid<2**32:return None
    info=api.identity(pid)
    if not info or norm(info[1])!=norm(exe) or not api.scope(pid,info[0],exe,profile):return None
    return dict(marker=MARKER,pid=pid,creation=info[0],exe=exe,profile=profile,epoch=epoch,launched=now,confirmed=False)


def acknowledged_identity(lease):
    if lease.get('acknowledged') is True:return True
    prior=lease.get('pending',{}).get('prior')
    return bool(prior and prior.get('acknowledged') is True and prior['pid']==lease.get('pid') and prior['creation']==lease.get('creation'))


def confirmed_receipt(lease):
    # A genuine observed native title establishes this replacement identity.
    # An unconfirmed tracked process retains pending provenance until then;
    # if Chromium reused the same exact process, its old restrictive ack
    # cannot be laundered into a never-confirmed unknown-title candidate.
    result={**{k:v for k,v in lease.items() if k!='pending'},'confirmed':True}
    if acknowledged_identity(lease):result['acknowledged']=True
    return result


def inspect(req,api,now):
    exe,profile,epoch,lease=req["exe"],req["profile"],req["epoch"],req.get("lease")
    intent=req.get("intent","explicit")
    if intent=="confirm":
        # Read-only same-epoch title confirmation after actual browser follow.
        # No restore, close, launch or inferred disappearance on any failure.
        if not owned(lease,exe,profile,api) or lease.get("epoch")!=epoch:return dict(action="unverified-confirmation",lease=lease)
        pid=lease["pid"];session=getattr(api,"session_scope",None)
        if session is not None and not session(pid):return dict(action="unverified-session",lease=lease)
        windows=api.windows(pid,lease["creation"],exe,profile)
        if len(windows)!=1 or not observer_title(windows[0][1]):return dict(action="unverified-confirmation",lease=lease)
        return dict(action="present",windows=1,lease=confirmed_receipt(lease))
    if not owned(lease,exe,profile,api):
        # A live same-identity process with unknown/mismatched private scope is
        # not evidence that the observer closed. Refuse a new opening as well.
        if matching_identity(lease,exe,profile,api):
            return dict(action="unverified-scope",lease=lease)
        if isinstance(lease,dict) and lease.get("marker")==MARKER and not lease.get("confirmed"):
            if intent in ("explicit","automatic","recover") and recovery_vacancy(req,api,now):
                return dict(action="launch",recovery=True)
            return dict(action="untracked",lease=lease)
        return dict(action="launch")
    pid=lease["pid"]
    session=getattr(api,"session_scope",None)
    if session is not None and not session(pid):return dict(action="unverified-session",lease=lease)
    windows=api.windows(pid,lease["creation"],exe,profile)
    matches=[h for h,title in windows if observer_title(title)]
    intent=req.get("intent","explicit")
    if intent not in ("explicit","automatic","recover"):return dict(action="rejected",lease=lease)
    if intent in ("automatic","recover"):
        # Automatic supervision must not restore/focus a healthy window.
        # Recover only a single exact owned app window with our actual title,
        # bootstrap title, or exact fixed loopback Chromium failure title.
        # Multiple/foreign/unknown windows remain fail-closed.
        if windows:
            if len(windows)!=1:return dict(action="unknown-window",lease=lease)
            known_title=recoverable_title(windows[0][1])
            # Migration of one failed, never-confirmed app (including localized
            # Chromium navigation error title). Require broker zero-delivery
            # grace, exact persisted process birth/scope, and native proof that
            # its own private bootstrap file has expired/disappeared. This never
            # closes a prior-confirmed unknown window or any second window.
            lost_bootstrap=(not known_title and intent=="recover" and req.get("allow_unconfirmed_unknown") is True
                and lease.get("confirmed") is False and not acknowledged_identity(lease) and type(lease.get("launched")) in (int,float)
                and 20<=now-lease["launched"])
            if not known_title and not lost_bootstrap:return dict(action="unknown-window",lease=lease)
            if lease.get("epoch")==epoch and intent=="automatic":
                return dict(action="present",windows=1,lease=confirmed_receipt(lease) if lease.get("confirmed") or observer_title(windows[0][1]) else lease)
            hwnd=windows[0][0]
            close_local=getattr(api,"close_unconfirmed_local" if lost_bootstrap else "close_local",None)
            if close_local is None or not close_local(hwnd,pid,lease["creation"],exe,profile):return dict(action="close-refused",lease=lease)
            if not api.wait_closed(pid,[hwnd]):return dict(action="close-pending",lease=lease)
            if matching_identity(lease,exe,profile,api):
                if not owned(lease,exe,profile,api):return dict(action="unverified-scope",lease=lease)
                if api.windows(pid,lease["creation"],exe,profile):return dict(action="unknown-window",lease=lease)
            return dict(action="launch",reuse=confirmed_receipt(lease))
        if not lease.get("confirmed"):
            age=now-lease.get("launched",-1e9) if type(lease.get("launched")) in (float,int) else 1e9
            return dict(action="pending" if 0<=age<15 else "unknown-window",lease=lease)
        return dict(action="launch",reuse=lease)
    if lease.get("epoch")==epoch:
        if matches:
            focused=api.restore(matches[0],pid,lease["creation"],exe,profile)
            return dict(action="restored",focused=focused,windows=len(matches),lease=confirmed_receipt(lease))
        age=now-lease.get("launched",-1e9) if type(lease.get("launched")) in (float,int) else 1e9
        if 0<=age<15:return dict(action="pending",lease=lease)
        if windows or not lease.get("confirmed"):return dict(action="unknown-window",lease=lease)
        return dict(action="launch",reuse=lease)
    if len(matches)!=len(windows) or (not matches and not lease.get("confirmed")):
        return dict(action="unknown-window",lease=lease)
    for hwnd in matches:
        if not api.close(hwnd,pid,lease["creation"],exe,profile):return dict(action="close-refused",lease=lease)
    if matches and not api.wait_closed(pid,matches):
        return dict(action="close-pending",lease=lease)
    if matching_identity(lease,exe,profile,api):
        if not owned(lease,exe,profile,api):return dict(action="unverified-scope",lease=lease)
        if api.windows(pid,lease["creation"],exe,profile):return dict(action="unknown-window",lease=lease)
    return dict(action="launch",reuse=lease)


def launch(req,api,now):
    exe,profile,epoch,uri=req["exe"],req["profile"],req["epoch"],req["uri"]
    if not authorized_uri(uri,profile):return dict(action="rejected")
    interactive=getattr(api,"interactive_session",None)
    if interactive is not None and not interactive():return dict(action="unverified-session")
    if "recover_lease" in req:
        if req.get("reuse") is not None or not recovery_vacancy({**req,"lease":req["recover_lease"]},api,now):
            return dict(action="recovery-unverified")
    previous=req.get("reuse");known=owned(previous,exe,profile,api)
    session=getattr(api,"session_scope",None)
    if known and session is not None and not session(previous["pid"]):return dict(action="unverified-session",lease=previous)
    if not known and matching_identity(previous,exe,profile,api):return dict(action="unverified-scope",lease=previous)
    if known and api.windows(previous["pid"],previous["creation"],exe,profile):
        return dict(action="unknown-window",lease=previous)
    pid=api.spawn(exe,profile,uri)
    candidates=[previous["pid"],pid] if known else [pid]
    lease=None
    for _ in range(24):
        for candidate in candidates:
            current=lease_for(candidate,exe,profile,epoch,api,now)
            if current is None:continue
            if candidate==pid or lease is None:lease=current
            if any(observer_title(title) for _,title in api.windows(candidate,current["creation"],exe,profile)):
                return dict(action="launched",lease={**current,"confirmed":True})
        api.sleep(.2)
    if lease is not None and not owned(lease,exe,profile,api):lease=None
    return dict(action="launched",lease=lease)


def adoption_candidate(req,api,now):
    exe,profile=req["exe"],req["profile"]
    pid,creation=req.get("pid"),req.get("creation")
    before,after=req.get("setup_before"),req.get("setup_after")
    if type(pid) is not int or not 0<pid<2**32 or type(creation) is not int or not 0<creation<2**64:return None
    if (type(before) not in (int,float) or type(after) not in (int,float)
            or not 0<after-before<=900 or not before<=after<=now+1):return None
    birth=creation/10000000-11644473600
    if not before<=birth<=after:return None
    lease=lease_for(pid,exe,profile,"prelease-adopted",api,birth)
    if not lease or lease["creation"]!=creation:return None
    return lease


def probe_adoption(req,api,now):
    """Read only one known setup PID in the actual interactive desktop."""
    lease=adoption_candidate(req,api,now)
    if not lease:return dict(action="rejected")
    pid,creation,exe,profile=(lease[k] for k in ("pid","creation","exe","profile"))
    found=api.windows(pid,creation,exe,profile)
    if len(found)!=1 or not observer_title(found[0][1]):return dict(action="rejected")
    hwnd=found[0][0]
    if not api.verify_window(hwnd,pid,creation,exe,profile):return dict(action="rejected")
    return dict(action="identified",hwnd=hwnd)


def adopt(req,api,now):
    """One explicit recorded-setup migration: no discovery, focus or close."""
    lease=adoption_candidate(req,api,now)
    hwnd=req.get("hwnd")
    if not lease or type(hwnd) is not int or not 0<hwnd<2**64:return dict(action="rejected")
    pid,creation,exe,profile=(lease[k] for k in ("pid","creation","exe","profile"))
    if not any(h==hwnd and observer_title(title) for h,title in api.windows(pid,creation,exe,profile)):return dict(action="rejected")
    if not api.verify_window(hwnd,pid,creation,exe,profile):return dict(action="rejected")
    return dict(action="adopted",lease=confirmed_receipt(lease))


def candidate_kind(leaf):
    leaf=leaf.casefold()
    if leaf in ('msedge.exe','chrome.exe'):return 'browser'
    if re.fullmatch(r'(?:pyw?|python(?:3(?:\.\d+)?)?w?)\.exe',leaf):return 'helper'
    return None

def browser_profile(args,profile):
    """True = dedicated profile/app or ambiguity. Child without explicit flag
    must have an independently observed parent in the complete snapshot."""
    if not isinstance(args,list) or not args or not all(isinstance(s,str) for s in args):return None
    profiles=[];apps=[];child=False
    for i,arg in enumerate(args[1:],1):
        key,sep,value=arg.partition('=')
        key=key.casefold()
        if key=='--type':child=True
        if key not in ('--user-data-dir','--app'):continue
        if not sep:
            if i+1>=len(args) or args[i+1].startswith('--'):return None
            value=args[i+1]
        if not value:return None
        (profiles if key=='--user-data-dir' else apps).append(value)
    if len(profiles)>1 or len(apps)>1:return None
    if any(norm(p)==norm(profile) for p in profiles) or any(authorized_uri(p,profile) for p in apps):return 'conflict'
    return 'child' if child and not profiles else 'other'

def helper_scope(args,profile):
    if not isinstance(args,list) or not args or not all(isinstance(s,str) for s in args):return None
    # Current and historical WSL interop helper request is the bounded JSON
    # argv after stdin "-" (no content or command line leaves this process).
    for i,arg in enumerate(args):
        if i==0 or args[i-1]!='-':continue
        if not arg.startswith('{'):
            if '-I' in args and '-u' in args:return None
            continue
        if len(arg)>8192:return None
        try:item=json.loads(arg)
        except (ValueError,TypeError,RecursionError):return None
        if not isinstance(item,dict):return None
        p=item.get('profile')
        if isinstance(p,str) and norm(p)==norm(profile):return True
        if item.get('action') in ('prepare','launch','adopt','probe-adoption') and not isinstance(p,str):return None
    return False

def snapshot_vacant(rows,facts,own,session,profile,current_request,windows_dir):
    """No process/argv data escapes. Two independently observed snapshots are
    required by the native caller; a missing/unknown fact is never vacancy."""
    if not isinstance(rows,dict) or own not in rows or not 0<session<2**32:return False
    parent=rows[own][1]
    browsers={}
    for pid,(leaf,ppid) in rows.items():
        kind=candidate_kind(leaf)
        if kind is None or pid==own:continue
        f=facts.get(pid)
        if not f or f.get('session') is None or type(f.get('same_sid')) is not bool:return False
        # Foreign owner in another session does not expose argv. Same-owner
        # processes across sessions still must not use this private profile.
        if not f['same_sid']:
            if f['session']==session:return False
            continue
        if not f.get('image') or ntpath.basename(f['image']).casefold()!=leaf.casefold():return False
        args=f.get('args')
        if kind=='helper':
            matched=helper_scope(args,profile)
            if matched is None:return False
            if matched:
                own_launcher=(pid==parent and f['session']==session and leaf.casefold()=='py.exe' and
                    norm(f['image'])==norm(ntpath.join(windows_dir,'py.exe')) and
                    isinstance(current_request,str) and isinstance(args,list) and args[-2:]==['-',current_request])
                if not own_launcher:return False
        else:
            status=browser_profile(args,profile)
            if status is None or status=='conflict':return False
            browsers[pid]=(status,ppid,f.get('created'),f['session'])
    # A child with no explicit different profile must trace its actual live
    # Chromium parent chain, never infer an orphan is harmless.
    for pid,(status,ppid,created,origin_session) in browsers.items():
        if status!='child':continue
        seen={pid}
        while status=='child':
            if ppid in seen or ppid not in browsers:return False
            seen.add(ppid);status,ppid,older,parent_session=browsers[ppid]
            if parent_session!=origin_session:return False
            if type(created) is not int or type(older) is not int or older>created:return False
            created=older
    return True


class Windows:
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c,self.w=c,w
        self.k=c.WinDLL("kernel32",use_last_error=True);self.u=c.WinDLL("user32",use_last_error=True)
        self.adv=c.WinDLL("advapi32",use_last_error=True);self.nt=c.WinDLL("ntdll");self.shell=c.WinDLL("shell32",use_last_error=True)
        self.k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];self.k.OpenProcess.restype=w.HANDLE
        self.k.CloseHandle.argtypes=[w.HANDLE];self.k.CloseHandle.restype=w.BOOL
        self.k.GetProcessTimes.argtypes=[w.HANDLE,*([c.POINTER(w.FILETIME)]*4)];self.k.GetProcessTimes.restype=w.BOOL
        self.k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)];self.k.QueryFullProcessImageNameW.restype=w.BOOL
        self.k.GetCurrentProcess.argtypes=[];self.k.GetCurrentProcess.restype=w.HANDLE
        self.k.GetCurrentProcessId.argtypes=[];self.k.GetCurrentProcessId.restype=w.DWORD
        self.k.CreateMutexW.argtypes=[c.c_void_p,w.BOOL,w.LPCWSTR];self.k.CreateMutexW.restype=w.HANDLE
        self.k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];self.k.WaitForSingleObject.restype=w.DWORD
        self.k.ReleaseMutex.argtypes=[w.HANDLE];self.k.ReleaseMutex.restype=w.BOOL
        class ProcessEntry(c.Structure):
            _fields_=[('dwSize',w.DWORD),('cntUsage',w.DWORD),('th32ProcessID',w.DWORD),
                ('th32DefaultHeapID',c.c_size_t),('th32ModuleID',w.DWORD),('cntThreads',w.DWORD),
                ('th32ParentProcessID',w.DWORD),('pcPriClassBase',w.LONG),('dwFlags',w.DWORD),('szExeFile',w.WCHAR*260)]
        self.process_entry=ProcessEntry
        self.k.CreateToolhelp32Snapshot.argtypes=[w.DWORD,w.DWORD];self.k.CreateToolhelp32Snapshot.restype=w.HANDLE
        for name in ('Process32FirstW','Process32NextW'):
            fn=getattr(self.k,name);fn.argtypes=[w.HANDLE,c.POINTER(ProcessEntry)];fn.restype=w.BOOL

        self.k.GetCurrentThreadId.argtypes=[];self.k.GetCurrentThreadId.restype=w.DWORD
        self.k.ProcessIdToSessionId.argtypes=[w.DWORD,c.POINTER(w.DWORD)];self.k.ProcessIdToSessionId.restype=w.BOOL
        self.k.WTSGetActiveConsoleSessionId.argtypes=[];self.k.WTSGetActiveConsoleSessionId.restype=w.DWORD
        self.u.GetProcessWindowStation.argtypes=[];self.u.GetProcessWindowStation.restype=w.HANDLE
        self.u.GetThreadDesktop.argtypes=[w.DWORD];self.u.GetThreadDesktop.restype=w.HANDLE
        self.u.OpenInputDesktop.argtypes=[w.DWORD,w.BOOL,w.DWORD];self.u.OpenInputDesktop.restype=w.HANDLE
        self.u.CloseDesktop.argtypes=[w.HANDLE];self.u.CloseDesktop.restype=w.BOOL
        self.u.GetUserObjectInformationW.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)];self.u.GetUserObjectInformationW.restype=w.BOOL
        self.k.LocalFree.argtypes=[w.HANDLE];self.k.LocalFree.restype=w.HANDLE
        self.adv.OpenProcessToken.argtypes=[w.HANDLE,w.DWORD,c.POINTER(w.HANDLE)];self.adv.OpenProcessToken.restype=w.BOOL
        self.adv.GetTokenInformation.argtypes=[w.HANDLE,w.DWORD,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)];self.adv.GetTokenInformation.restype=w.BOOL
        self.nt.NtQueryInformationProcess.argtypes=[w.HANDLE,w.ULONG,c.c_void_p,w.ULONG,c.POINTER(w.ULONG)];self.nt.NtQueryInformationProcess.restype=c.c_long
        self.shell.CommandLineToArgvW.argtypes=[w.LPCWSTR,c.POINTER(c.c_int)];self.shell.CommandLineToArgvW.restype=c.POINTER(w.LPWSTR)
        class UnicodeString(c.Structure):
            _fields_=[("Length",w.USHORT),("MaximumLength",w.USHORT),("Buffer",c.c_void_p)]
        self.unicode_string=UnicodeString
        class SidAttributes(c.Structure):
            _fields_=[("Sid",c.c_void_p),("Attributes",w.DWORD)]
        self.sid_attributes=SidAttributes
        self.self_sid=self.token_sid(self.k.GetCurrentProcess())
        self.callback_type=c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
        self.u.EnumWindows.argtypes=[self.callback_type,w.LPARAM];self.u.EnumWindows.restype=w.BOOL
        self.u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)];self.u.GetWindowThreadProcessId.restype=w.DWORD
        for name in ("IsWindow","IsWindowVisible","IsIconic"):
            f=getattr(self.u,name);f.argtypes=[w.HWND];f.restype=w.BOOL
        self.u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,c.c_int];self.u.GetClassNameW.restype=c.c_int
        self.u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,c.c_int];self.u.GetWindowTextW.restype=c.c_int
        self.u.ShowWindowAsync.argtypes=[w.HWND,c.c_int];self.u.ShowWindowAsync.restype=w.BOOL
        self.u.SetForegroundWindow.argtypes=[w.HWND];self.u.SetForegroundWindow.restype=w.BOOL
        self.u.FlashWindow.argtypes=[w.HWND,w.BOOL];self.u.FlashWindow.restype=w.BOOL
        self.u.PostMessageW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM];self.u.PostMessageW.restype=w.BOOL

    def acquire_helper(self):
        handle=self.k.CreateMutexW(None,False,NATIVE_LEASE_MUTEX)
        if not handle:return None
        if self.k.WaitForSingleObject(handle,0) not in (0,0x80):
            self.k.CloseHandle(handle);return None
        return handle

    def release_helper(self,handle):
        try:self.k.ReleaseMutex(handle)
        finally:self.k.CloseHandle(handle)

    def process_snapshot(self):
        """Complete bounded Toolhelp enumeration; no inferred end on error."""
        snap=self.k.CreateToolhelp32Snapshot(2,0)
        if not snap or snap==self.c.c_void_p(-1).value:return None
        try:
            row=self.process_entry();row.dwSize=self.c.sizeof(row)
            if not self.k.Process32FirstW(snap,self.c.byref(row)):return None
            found={}
            while True:
                pid=int(row.th32ProcessID)
                if pid in found or len(found)>=8192:return None
                found[pid]=(row.szExeFile,int(row.th32ParentProcessID))
                self.c.set_last_error(0)
                if not self.k.Process32NextW(snap,self.c.byref(row)):
                    return found if self.c.get_last_error()==18 else None
        finally:self.k.CloseHandle(snap)

    def recovery_process_fact(self,pid,session):
        # Query only a bounded exact browser/helper executable leaf, never
        # unrelated commands; no raw argv returned from the native helper.
        first=self.session_id(pid)
        if first is None:return None
        h=self.k.OpenProcess(0x1000,False,pid)
        if not h:return None
        try:
            info=self.identity_handle(h);sid=self.token_sid(h)
            if not info or sid is None or self.self_sid is None:return None
            same=sid==self.self_sid
            args=self.argv_for_handle(h) if same else None
            if self.session_id(pid)!=first or self.identity_handle(h)!=info:return None
            return dict(session=first,same_sid=same,image=info[1],created=info[0],args=args)
        finally:self.k.CloseHandle(h)

    def recovery_profile_vacant(self,prior,exe,profile):
        if self.self_sid is None or not self.interactive_session():return False
        own=int(self.k.GetCurrentProcessId());scope=self.session_id(own)
        if scope is None or scope<=0:return False
        deadline=time.monotonic()+3.0
        for i in range(2):
            if time.monotonic()>deadline or not self.interactive_session() or self.identity(prior['pid']) is not None:return False
            rows=self.process_snapshot()
            if rows is None:return False
            candidates=[pid for pid,(leaf,_) in rows.items() if pid!=own and candidate_kind(leaf)]
            if len(candidates)>256:return False
            facts={}
            for pid in candidates:
                if time.monotonic()>deadline:return False
                facts[pid]=self.recovery_process_fact(pid,scope)
            if not snapshot_vacant(rows,facts,own,scope,profile,getattr(self,'current_request',None),os.environ.get('WINDIR','')):return False
            if not self.interactive_session() or self.identity(prior['pid']) is not None:return False
            if i==0:self.sleep(.15)
        return time.monotonic()<=deadline and self.interactive_session() and self.identity(prior['pid']) is None

    def session_id(self,pid):
        value=self.w.DWORD()
        return int(value.value) if self.k.ProcessIdToSessionId(pid,self.c.byref(value)) else None

    def object_name(self,handle):
        if not handle:return None
        name=self.c.create_unicode_buffer(256);needed=self.w.DWORD()
        if not self.u.GetUserObjectInformationW(handle,2,name,self.c.sizeof(name),self.c.byref(needed)):return None
        return name.value

    def interactive_session(self):
        own=self.session_id(self.k.GetCurrentProcessId());active=int(self.k.WTSGetActiveConsoleSessionId())
        # A session-0 SSH/native worker cannot enumerate or open the physical
        # desktop. Secure/locked or noninteractive desktops are not equivalent
        # to an empty app window list. Query only, never switch desktop.
        if own is None or own<=0 or active==0xffffffff or own!=active:return False
        if self.object_name(self.u.GetProcessWindowStation())!="WinSta0":return False
        desktop=self.u.GetThreadDesktop(self.k.GetCurrentThreadId())
        if self.object_name(desktop)!="Default":return False
        inp=self.u.OpenInputDesktop(0,False,0x0001) # DESKTOP_READOBJECTS only
        if not inp:return False
        try:return self.object_name(inp)=="Default"
        finally:self.u.CloseDesktop(inp)

    def session_scope(self,pid):
        if not self.interactive_session():return False
        return self.session_id(pid)==self.session_id(self.k.GetCurrentProcessId())

    def identity_handle(self,h):
        c,w=self.c,self.w
        created,exited,kernel,user=[w.FILETIME() for _ in range(4)]
        if not self.k.GetProcessTimes(h,*[c.byref(x) for x in (created,exited,kernel,user)]):raise OSError("process birth unavailable")
        if exited.dwHighDateTime or exited.dwLowDateTime:return None
        name=c.create_unicode_buffer(32768);size=w.DWORD(len(name))
        if not self.k.QueryFullProcessImageNameW(h,0,name,c.byref(size)):raise OSError("process image unavailable")
        return ((int(created.dwHighDateTime)<<32)|int(created.dwLowDateTime),name.value)

    def identity(self,pid):
        h=self.k.OpenProcess(0x1000,False,pid)
        if not h:
            if self.c.get_last_error()==87:return None  # ERROR_INVALID_PARAMETER: absent PID
            raise OSError("process identity unavailable")
        try:return self.identity_handle(h)
        finally:self.k.CloseHandle(h)

    def token_sid(self,process):
        c,w=self.c,self.w;token=w.HANDLE()
        if not self.adv.OpenProcessToken(process,0x0008,c.byref(token)):return None
        try:
            size=w.DWORD();self.adv.GetTokenInformation(token,1,None,0,c.byref(size))
            if not c.sizeof(self.sid_attributes)<=size.value<=4096:return None
            b=c.create_string_buffer(size.value)
            if not self.adv.GetTokenInformation(token,1,b,len(b),c.byref(size)):return None
            ptr=self.sid_attributes.from_buffer_copy(b).Sid;base=c.addressof(b);end=base+len(b)
            if not ptr or not base<=ptr<=end-8:return None
            header=c.string_at(ptr,8);n=header[1]
            if header[0]!=1 or n>15 or ptr+8+4*n>end:return None
            return c.string_at(ptr,8+4*n)
        finally:self.k.CloseHandle(token)

    def argv_for_handle(self,h):
        c,w=self.c,self.w
        raw=c.create_string_buffer(131072);size=w.ULONG()
        # ProcessCommandLineInformation: bounded query of the already verified PID.
        # Fail closed on unavailable/denied; never enumerate other processes.
        status=self.nt.NtQueryInformationProcess(h,60,raw,len(raw),c.byref(size))
        if status!=0:return None
        value=self.unicode_string.from_buffer_copy(raw)
        base=c.addressof(raw);ptr=value.Buffer;length=value.Length
        if not ptr or not 0<length<=65534 or length%2 or value.MaximumLength<length or not base<=ptr<=base+len(raw)-length:return None
        command=c.wstring_at(ptr,length//2);argc=c.c_int()
        args=self.shell.CommandLineToArgvW(command,c.byref(argc))
        if not args:return None
        try:
            if not 1<=argc.value<=1024:return None
            return [args[i] for i in range(argc.value)]
        finally:self.k.LocalFree(c.cast(args,w.HANDLE))

    def scope_handle(self,h,creation,exe,profile):
        info=self.identity_handle(h)
        if not info or info[0]!=creation or norm(info[1])!=norm(exe):return False
        if self.self_sid is None or self.token_sid(h)!=self.self_sid:return False
        return matches_app_arguments(self.argv_for_handle(h),exe,profile,verified_image=True)

    def scope(self,pid,creation,exe,profile):
        h=self.k.OpenProcess(0x1000,False,pid)
        if not h:return False
        try:return self.scope_handle(h,creation,exe,profile)
        finally:self.k.CloseHandle(h)

    def windows(self,pid,creation,exe,profile):
        if not self.session_scope(pid):raise OSError("interactive observer session unavailable")
        # Holding the verified process handle throughout EnumWindows prevents
        # its process object/PID from being recycled under this enumeration.
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:raise OSError("observer window ownership unavailable")
        try:
            if not self.scope_handle(handle,creation,exe,profile):raise OSError("observer window scope no longer valid")
            c,w=self.c,self.w;found=[]
            @self.callback_type
            def visit(hwnd,_):
                owner=w.DWORD();self.u.GetWindowThreadProcessId(hwnd,c.byref(owner))
                if owner.value!=pid:return True
                if not (self.u.IsWindowVisible(hwnd) or self.u.IsIconic(hwnd)):return True
                cls=c.create_unicode_buffer(128);self.u.GetClassNameW(hwnd,cls,len(cls))
                if cls.value!=BROWSER_CLASS:return True
                self.u.GetWindowThreadProcessId(hwnd,c.byref(owner))
                if owner.value!=pid:return True
                title=c.create_unicode_buffer(512);self.u.GetWindowTextW(hwnd,title,len(title))
                found.append((int(hwnd),title.value));return True
            if not self.u.EnumWindows(visit,0):raise OSError("observer window enumeration unavailable")
            return found
        finally:self.k.CloseHandle(handle)

    def owner(self,hwnd):
        owner=self.w.DWORD();self.u.GetWindowThreadProcessId(hwnd,self.c.byref(owner))
        return owner.value

    def verify_window(self,hwnd,pid,creation,exe,profile):
        if self.owner(hwnd)!=pid:return False
        return any(h==hwnd and observer_title(title) for h,title in self.windows(pid,creation,exe,profile))

    def restore(self,hwnd,pid,creation,exe,profile):
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:return False
        try:
            if not self.scope_handle(handle,creation,exe,profile) or not self.verify_window(hwnd,pid,creation,exe,profile) or self.owner(hwnd)!=pid:return False
            if not self.session_scope(pid):return False
            if self.u.IsIconic(hwnd):self.u.ShowWindowAsync(hwnd,9)
            if self.owner(hwnd)!=pid or not self.session_scope(pid):return False
            focused=bool(self.u.SetForegroundWindow(hwnd))
            if not focused and self.owner(hwnd)==pid:self.u.FlashWindow(hwnd,True)
            return focused
        finally:self.k.CloseHandle(handle)

    def close(self,hwnd,pid,creation,exe,profile):
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:return False
        try:
            if not self.scope_handle(handle,creation,exe,profile) or not self.verify_window(hwnd,pid,creation,exe,profile) or self.owner(hwnd)!=pid:return False
            if not self.session_scope(pid):return False
            return bool(self.u.PostMessageW(hwnd,0x0010,0,0))
        finally:self.k.CloseHandle(handle)

    def expired_bootstrap(self,handle,creation,exe,profile):
        if not self.scope_handle(handle,creation,exe,profile):return False
        args=self.argv_for_handle(handle)
        if not isinstance(args,list):return False
        values=[a.partition('=')[2] for a in args[1:] if a.partition('=')[0].casefold()=='--app']
        if len(values)!=1 or not authorized_uri(values[0],profile) or not native_path_scope(profile):return False
        path=unquote(urlsplit(values[0]).path)
        if len(path)>2 and path[0]=='/' and path[2]==':':path=path[1:]
        try:os.lstat(norm(path))
        except FileNotFoundError:return True
        except OSError:return False
        return False

    def close_unconfirmed_local(self,hwnd,pid,creation,exe,profile):
        # Caller proved never-confirmed, zero-delivery grace. Recheck the
        # unique app HWND, exact process/token/file-app scope, and expired
        # bootstrap file while holding that exact process handle. No title
        # guesses, other process enumeration or forced process termination.
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:return False
        try:
            if not self.expired_bootstrap(handle,creation,exe,profile) or self.owner(hwnd)!=pid:return False
            wins=self.windows(pid,creation,exe,profile)
            if len(wins)!=1 or wins[0][0]!=hwnd or self.owner(hwnd)!=pid:return False
            if not self.expired_bootstrap(handle,creation,exe,profile):return False
            if not self.session_scope(pid):return False
            return bool(self.u.PostMessageW(hwnd,0x0010,0,0))
        finally:self.k.CloseHandle(handle)

    def close_local(self,hwnd,pid,creation,exe,profile):
        # Only the single known app/failure window in the already verified
        # private browser process. No process signal, kill, keyboard, arbitrary
        # HWND search or unrelated browser title is permitted.
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:return False
        try:
            if not self.scope_handle(handle,creation,exe,profile) or self.owner(hwnd)!=pid:return False
            wins=self.windows(pid,creation,exe,profile)
            if len(wins)!=1 or wins[0][0]!=hwnd or not recoverable_title(wins[0][1]) or self.owner(hwnd)!=pid:return False
            if not self.session_scope(pid):return False
            return bool(self.u.PostMessageW(hwnd,0x0010,0,0))
        finally:self.k.CloseHandle(handle)

    def wait_closed(self,pid,handles):
        expected=set(handles);end=time.monotonic()+3
        while time.monotonic()<end:
            # Do not read titles after close; test owned HWND existence only.
            if not any(self.u.IsWindow(h) for h in expected):return True
            time.sleep(.15)
        return False

    def spawn(self,exe,profile,uri):
        if not self.interactive_session():raise OSError("interactive observer session unavailable")
        proc=subprocess.Popen([exe,"--user-data-dir="+profile,"--app="+uri,"--start-fullscreen","--no-first-run"],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
        return proc.pid

    @staticmethod
    def sleep(seconds):time.sleep(seconds)


def native_path_scope(profile):
    # Native Windows reparse points (including junctions) are not trusted as
    # a proof of the dedicated physical profile or temporary launch directory.
    root=ntpath.dirname(profile)
    for path in (root,profile,ntpath.join(root,"launch")):
        try:
            if os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:return False
        except FileNotFoundError:pass
    return True


def transport_ready(epoch,port=18136):
    """Native Windows loopback forwarding reaches this exact broker instance.

    This is deliberately unauthenticated 401 + nonsecret epoch only, no data or
    credential in native arguments. WSL separately proves authenticated fresh
    own engineering telemetry. No redirects, proxies, other host or port at
    the production callsite, no service operation.
    """
    if not isinstance(epoch,str) or re.fullmatch(r"[0-9a-f]{32}",epoch) is None:return False
    conn=None
    try:
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=1.5)
        conn.request('GET','/launch-readiness',headers={'Cache-Control':'no-cache'})
        response=conn.getresponse();value=response.getheader('X-Desk-Transport');body=response.read(257)
        return response.status==401 and len(body)<=256 and isinstance(value,str) and hmac.compare_digest(value,epoch)
    except (OSError,ValueError,TypeError,http.client.HTTPException):return False
    finally:
        if conn is not None:conn.close()


def main():
    try:
        req=json.loads(sys.argv[1])
        if not valid_scope(req.get("exe"),req.get("profile"),os.environ.get("LOCALAPPDATA","")) or not isinstance(req.get("epoch"),str) or not 1<=len(req["epoch"])<=128:
            raise ValueError("observer scope")
        if not native_path_scope(req["profile"]):raise ValueError("observer directory is a reparse point")
        api=Windows();api.current_request=sys.argv[1]
        if not api.interactive_session():
            print('{"action":"unverified-session"}',flush=True);return
        guard=api.acquire_helper()
        if guard is None:
            print('{"action":"helper-busy"}',flush=True);return
        try:
            if req.get("action") in ("prepare","launch") and not transport_ready(req["epoch"]):
                print('{"action":"transport-unavailable"}',flush=True);return
            if req.get("action")=="prepare":result=inspect(req,api,time.time())
            elif req.get("action")=="launch":result=launch(req,api,time.time())
            elif req.get("action")=="probe-adoption":result=probe_adoption(req,api,time.time())
            elif req.get("action")=="adopt":result=adopt(req,api,time.time())
            else:raise ValueError("observer command")
            print(json.dumps(result,ensure_ascii=True,separators=(",",":")),flush=True)
        finally:api.release_helper(guard)
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):
        print('{"action":"unavailable"}',flush=True)

if __name__=="__main__":main()
