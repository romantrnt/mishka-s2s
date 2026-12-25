"""Native, scoped browser app window lease for the local engineering observer.

Only an explicitly launched, PID-and-creation-time-bound dedicated browser process
with the actual same Windows token and exact app arguments is eligible. Never read
unrelated window titles or close/terminate a browser process.
"""
from __future__ import annotations

import json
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


def norm(value):
    return ntpath.normcase(ntpath.normpath(value))


def observer_title(value):
    return any(value==title or any(value==title+" - "+suffix for suffix in SUFFIX) for title in TITLE)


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


def inspect(req,api,now):
    exe,profile,epoch,lease=req["exe"],req["profile"],req["epoch"],req.get("lease")
    if not owned(lease,exe,profile,api):
        # A live same-identity process with unknown/mismatched private scope is
        # not evidence that the observer closed. Refuse a new opening as well.
        if matching_identity(lease,exe,profile,api):
            return dict(action="unverified-scope",lease=lease)
        if isinstance(lease,dict) and lease.get("marker")==MARKER and not lease.get("confirmed"):
            return dict(action="untracked",lease=lease)
        return dict(action="launch")
    pid=lease["pid"];windows=api.windows(pid,lease["creation"],exe,profile)
    matches=[h for h,title in windows if observer_title(title)]
    if lease.get("epoch")==epoch:
        if matches:
            focused=api.restore(matches[0],pid,lease["creation"],exe,profile)
            return dict(action="restored",focused=focused,windows=len(matches),lease={**lease,"confirmed":True})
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
    previous=req.get("reuse");known=owned(previous,exe,profile,api)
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
    return dict(action="adopted",lease={**lease,"confirmed":True})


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
            if self.u.IsIconic(hwnd):self.u.ShowWindowAsync(hwnd,9)
            if self.owner(hwnd)!=pid:return False
            focused=bool(self.u.SetForegroundWindow(hwnd))
            if not focused and self.owner(hwnd)==pid:self.u.FlashWindow(hwnd,True)
            return focused
        finally:self.k.CloseHandle(handle)

    def close(self,hwnd,pid,creation,exe,profile):
        handle=self.k.OpenProcess(0x1000,False,pid)
        if not handle:return False
        try:
            if not self.scope_handle(handle,creation,exe,profile) or not self.verify_window(hwnd,pid,creation,exe,profile) or self.owner(hwnd)!=pid:return False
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


def main():
    try:
        req=json.loads(sys.argv[1])
        if not valid_scope(req.get("exe"),req.get("profile"),os.environ.get("LOCALAPPDATA","")) or not isinstance(req.get("epoch"),str) or not 1<=len(req["epoch"])<=128:
            raise ValueError("observer scope")
        if not native_path_scope(req["profile"]):raise ValueError("observer directory is a reparse point")
        api=Windows()
        if req.get("action")=="prepare":result=inspect(req,api,time.time())
        elif req.get("action")=="launch":result=launch(req,api,time.time())
        elif req.get("action")=="probe-adoption":result=probe_adoption(req,api,time.time())
        elif req.get("action")=="adopt":result=adopt(req,api,time.time())
        else:raise ValueError("observer command")
        print(json.dumps(result,ensure_ascii=True,separators=(",",":")),flush=True)
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):
        print('{"action":"unavailable"}',flush=True)

if __name__=="__main__":main()
