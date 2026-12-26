"""One exact existing physical Boot, parent-owned terminal audio restart.

No new native scheduler, parallel stand, forced kill, general crash restart or
USB action. Linux subreaper detects any surviving old descendants; inherited
stand.lock remains held by the same parent and each child. Only an explicit
owner-bound immutable audio recovery intent plus terminal exit75 authorizes a
new child. Return code15 / ordinary signal / unknown crash never retries.
"""
from __future__ import annotations
import ctypes,fcntl,logging,os,signal,socket,stat,subprocess
from pathlib import Path
from .audio_terminal_restart import FAILURE_EXIT,Journal,owner_identity

PARENT="MISHKA_AUDIO_SUPERVISOR_OWNER"
LOCK="MISHKA_AUDIO_SUPERVISOR_LOCK_FD"
LOG=logging.getLogger("mishka")

def _lock_matches(root,fd):
    try:
        p=root/"runtime/stand.lock"; a=os.fstat(fd);z=p.lstat()
        return (stat.S_ISREG(a.st_mode) and not p.is_symlink() and os.path.samestat(a,z)
                and a.st_uid==os.geteuid() and a.st_nlink==1)
    except (OSError,ValueError,TypeError):return False

def _set_subreaper():
    try:
        libc=ctypes.CDLL(None,use_errno=True);fn=libc.prctl
        fn.argtypes=[ctypes.c_int,ctypes.c_ulong,ctypes.c_ulong,ctypes.c_ulong,ctypes.c_ulong];fn.restype=ctypes.c_int
        # PR_SET_CHILD_SUBREAPER: local process-only status, not kernel config.
        return fn(36,1,0,0,0)==0
    except (AttributeError,OSError):return False

def parent_qualified(root,environ=None):
    """Current same parent and actual inherited native lock, not env alone."""
    e=os.environ if environ is None else environ; root=Path(root)
    try:
        pp=os.getppid();proc=Path('/proc')/str(pp);fd=int(e[LOCK]);actual=owner_identity(pp)
        cmd=(proc/'cmdline').read_bytes().split(b'\0')
        expected=[os.fsencode(root/'.venv/bin/python'),b'-',os.fsencode(root),b'']
        return (actual==e[PARENT] and cmd==expected and (proc/'cwd').resolve(strict=True)==root
                and _lock_matches(root,fd) and os.path.samestat(os.fstat(fd),(proc/'fd'/str(fd)).stat()))
    except (OSError,ValueError,KeyError,TypeError):return False

def can_supervise(root,fd,env):
    """Fail closed to the original ordinary launcher if unsupported."""
    root=Path(root)
    if (env.get('MISHKA_BENCH_RESTART_ADMISSION_REQUIRED')!='1'
        or env.get('MISHKA_HARDWARE_MODE','').strip().lower()!='physical'
        or env.get('MISHKA_ENV_FILE')!=str(root/'.env') or Path.cwd().resolve()!=root
        or not _lock_matches(root,fd)):return False
    try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:return False
    return _set_subreaper()

def _children_terminal():
    # The exact direct child has already been waited/reaped. Orphaned old
    # grandchildren are now ours (subreaper); never replace while any live.
    while True:
        try:pid,_=os.waitpid(-1,os.WNOHANG)
        except ChildProcessError:return True
        if pid==0:return False

def _port_free(host,port):
    try:
        family=socket.AF_INET6 if ':' in host else socket.AF_INET
        with socket.socket(family) as probe:
            probe.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);probe.bind((host,port))
        return True
    except OSError:return False

def _terminal_intent(journal,owner,last_seq):
    try:
        rows,_=journal.load(); z=rows[-1] if rows else None
        if owner and z is not None and z['kind']=='intent' and z['owner']==owner and z['seq']>last_seq:return z
    except (OSError,ValueError,TypeError,KeyError):pass
    return None

def supervise(root,python,fd,env,host,port):
    """Called only after exact original lock/port/USB setup, no device actions.

    The one active child gets exactly the existing run_stand.py argv and lock.
    A later distinct incident may be eligible only after its own durable new
    healthy owner rearm and 10-minute cooldown, as validated by Journal.load.
    """
    root=Path(root); journal=Journal(root/'runtime'); child=None; stopping=None; last_seq=0
    owned_env=dict(env);owned_env[PARENT]=owner_identity();owned_env[LOCK]=str(fd)
    def request_stop(sig,_frame):
        nonlocal stopping
        stopping=sig
        if child is not None and child.poll() is None:
            try:child.send_signal(sig)
            except ProcessLookupError:pass
    old={s:signal.signal(s,request_stop) for s in (signal.SIGTERM,signal.SIGINT)}
    try:
        while stopping is None:
            if not _lock_matches(root,fd) or not _port_free(host,port):return 3
            if stopping is not None:return int(stopping)
            child=subprocess.Popen([python,'-u',str(root/'scripts/run_stand.py')],cwd=root,env=owned_env,pass_fds=(fd,))
            try:owner=owner_identity(child.pid)
            except (OSError,ValueError):owner=None
            try:(root/'physical.pid').write_text(str(child.pid)+'\n')
            except OSError:
                # Exact child already running, do not spawn another behind it.
                owner=None
            if stopping is not None and child.poll() is None:child.send_signal(stopping)
            rc=child.wait();child=None
            # No ordinary TERM, cancellation, arbitrary failure, or stale
            # matching of a prior process may authorize restart.
            if stopping is not None:return int(stopping)
            if rc!=FAILURE_EXIT:return -rc if rc<0 else rc
            z=_terminal_intent(journal,owner,last_seq)
            if z is None or not _children_terminal() or not _lock_matches(root,fd) or not _port_free(host,port):
                LOG.error('Audio terminal child restart blocked: durable scope or child retirement unverified')
                return FAILURE_EXIT
            last_seq=z['seq'];LOG.warning('One reserved terminal audio child retired; normal local replacement')
    finally:
        for sig,handler in old.items():signal.signal(sig,handler)
    return int(stopping or 0)
