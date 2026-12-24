"""Deferred local operator entry point. Default is static, no socket/device access."""
import argparse
import json
import os
from pathlib import Path
import pwd
import stat
import socket
import sys
import urllib.error
import urllib.request

ENTRY = Path(os.path.abspath(__file__))
ROOT = ENTRY.parents[2]
PORT = 18025
ALLOWED_CHECKOUT_NAMES = ("mishka-clinical",)


def _check_checkout():
    """Trust the running WSL identity, not HOME, a symlink or an example path."""
    uid = os.geteuid()
    try:
        home = Path(pwd.getpwuid(uid).pw_dir)
        allowed = {home / name for name in ALLOWED_CHECKOUT_NAMES}
        if (not home.is_absolute() or home == home.parent
                or ROOT not in allowed or ENTRY != ROOT / "deploy/clinical/boot.py"
                or ENTRY.resolve(strict=True) != ENTRY):
            raise RuntimeError("clinical_checkout_mismatch")
        for path, kind in ((home, stat.S_ISDIR), (ROOT, stat.S_ISDIR), (ENTRY, stat.S_ISREG)):
            info = path.stat(follow_symlinks=False)
            if not kind(info.st_mode) or info.st_uid != uid:
                raise RuntimeError("clinical_checkout_mismatch")
    except (KeyError, OSError, ValueError, RuntimeError):
        raise RuntimeError("clinical_checkout_mismatch") from None


def profile():
    _check_checkout()
    sys.path.insert(0,str(ROOT))
    from app.foundation.runtime_env import _parse_env_file
    values = _parse_env_file(ROOT/".env", clinical_private=True)
    check = {
        "MISHKA_HARDWARE_MODE":"physical", "MISHKA_PORT":str(PORT),
        "MISHKA_ALLOW_NONCANONICAL_PORT":"1",
        "MISHKA_VENUE_CONTEXT":"clinical", "MISHKA_USB_BEST_EFFORT":"true",
        "MISHKA_ALLOW_DEGRADED_HARDWARE":"true",
    }
    if (values.get("MISHKA_PROFILE", "mock").lower() not in {"mock", "local_cpu", "local_gpu"}
            or any(values.get(k,"").lower()!=v for k,v in check.items())
            or not values.get("STAND_ACCESS_TOKEN") or (ROOT/".env").stat().st_mode & 0o077):
        raise RuntimeError("clinical_profile_mismatch")
    source = values.get("MISHKA_MAX_CLIENT_SOURCE", "disabled")
    required = {
        "local_demo": ("MISHKA_MAX_CLIENT_BUNDLE",),
        "expo_phone": ("MISHKA_MAX_CLIENT_BUNDLE", "MISHKA_MAX_CA_CERTIFICATE", "MISHKA_MAX_CREDENTIAL_FILE"),
    }
    for key in required.get(source, ()):
        if not Path(values.get(key, "")).is_file():
            raise RuntimeError("max_dependency_missing")
    return values


def owner(proc,root):
    try:
        return ((proc/"cwd").resolve(strict=True)==root
                and str(root/"scripts/run_stand.py").encode() in (proc/"cmdline").read_bytes().split(b"\0"))
    except OSError:
        return False


def exclusive():
    # Historical roots are exclusion guards, never startup/dependency paths.
    roots = {ROOT, ROOT.parent / "mishka-clinical", ROOT.parent / "ag-mishka",
             ROOT.parent / "mishka", ROOT.parent / "mishka-expo"}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            cmdline = (proc/"cmdline").read_bytes().split(b"\0")
            if ((proc/"cwd").resolve(strict=True) in roots and (
                    any(arg.endswith((b"run_stand.py", b"/guard.py", b"/start.sh")) for arg in cmdline)
                    or any(b"run_stand.py" in arg for arg in cmdline))):
                raise RuntimeError("existing_stand_or_guard")
        except OSError:
            continue


def listens(proc,port):
    sockets=set()
    for fd in (proc/"fd").iterdir():
        try:
            sockets.add(os.readlink(fd))
        except OSError:
            pass
    for table in ("tcp","tcp6"):
        for row in (proc/"net"/table).read_text().splitlines()[1:]:
            columns=row.split()
            if (columns[3]=="0A" and int(columns[1].split(":")[1],16)==port
                    and "socket:["+columns[9]+"]" in sockets):
                return True
    return False


def verify(values):
    # The same port can be held on another interface by a different process.
    current = _story_owner_id()
    pid = current[0]
    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):
            return None
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),LocalOnly)
    def get(path):
        req=urllib.request.Request(f"http://127.0.0.1:{PORT}"+path,
            headers={"x-stand-token":values["STAND_ACCESS_TOKEN"]})
        try:
            response=client.open(req,timeout=8)
        except urllib.error.HTTPError as exc:
            if exc.code != 503:
                raise
            response=exc
        with response:
            return response.status, json.loads(response.read(2_000_000))
    health_status,h=get("/stand/health")
    if (_story_owner_id() != current or h.get("venue_context") != "clinical"
            or h.get("hardware_mode") != "physical"):
        raise RuntimeError("owner_changed")
    ready_status,ready=get("/ready")
    if _story_owner_id() != current:
        raise RuntimeError("owner_changed")
    usable=bool(health_status == ready_status == 200 and ready.get("ready") is True
                and h.get("physical_hardware_ready") and h.get("status")=="ready"
                and ready.get("software_runtime_usable") is True)
    reader = ((h.get("identity") or {}).get("reader_ready") is True
              and ready.get("reader_ready") is True)
    print(json.dumps({"clinical_owner":True,"pid":pid,"hardware":bool(h.get("physical_hardware_ready")),
                      "usable":usable,"reader":reader,
                      "clinical_production_accepted":False}))
    return 0 if usable else 3


STORY_LOOPBACK = "127.0.0.1"
STORY_STATES = {
    "not_configured": {"receipt_unconfigured"},
    "missing": {"receipt_missing"},
    "unreadable": {"receipt_unreadable"},
    "invalid": {"receipt_invalid_or_expired"},
    "unknown": {"unknown"},
    "loaded": {"receipt_invalid_or_expired", "receipt_not_current",
               "backend_unverified", "awaiting_verification",
               "private_pcm_unavailable", "dependency_not_capable", "ready", "unknown"},
}


def _story_namespace(proc):
    namespace = (proc / "ns" / "net").stat()
    return namespace.st_dev, namespace.st_ino


def _story_start_ticks(proc):
    # Linux /proc stat field 22 is process starttime; comm may have spaces
    # or right parentheses.
    fields = (proc / "stat").read_text().rpartition(") ")[2].split()
    return int(fields[19])


def _story_listener(proc):
    """Unique possible listener for the IPv4 diagnostics destination."""
    ipv4_loopback = int.from_bytes(socket.inet_aton(STORY_LOOPBACK), sys.byteorder)
    listeners = []
    for table in ("tcp", "tcp6"):
        with (proc / "net" / table).open() as rows:
            if "local_address" not in next(rows, "").split():
                raise RuntimeError("clinical_listener_not_proven")
            for row in rows:
                columns = row.split()
                if len(columns) < 10:
                    raise RuntimeError("clinical_listener_not_proven")
                if columns[3] != "0A":
                    continue
                address, port = columns[1].split(":")
                if int(port, 16) != PORT:
                    continue
                if table == "tcp6":
                    # procfs does not report IPV6_V6ONLY. Do not guess
                    # whether a same-port IPv6 listener can receive IPv4.
                    raise RuntimeError("clinical_listener_not_proven")
                if len(address) != 8:
                    raise RuntimeError("clinical_listener_not_proven")
                bound = int(address, 16)
                if bound in (0, ipv4_loopback):
                    listeners.append((bound, int(columns[9])))
    if len(listeners) != 1 or listeners[0][1] <= 0:
        raise RuntimeError("clinical_listener_not_proven")
    bound, inode = listeners[0]
    target = f"socket:[{inode}]"
    for fd in (proc / "fd").iterdir():
        try:
            if os.readlink(fd) == target:
                return bound, inode
        except FileNotFoundError:
            # Unrelated descriptors can close while procfs is being read.
            continue
    raise RuntimeError("clinical_listener_not_proven")


def _story_owner_id(proc_root=Path("/proc")):
    """Point-in-time loopback ownership check, not source attestation."""
    pid = int((ROOT / "physical.pid").read_text())
    if pid <= 1:
        raise RuntimeError("clinical_listener_not_proven")
    proc = proc_root / str(pid)
    start_ticks = _story_start_ticks(proc)
    local = proc_root / "self"
    namespace = _story_namespace(local)
    if start_ticks <= 0 or _story_namespace(proc) != namespace or not owner(proc, ROOT):
        raise RuntimeError("clinical_listener_not_proven")
    listener = _story_listener(proc)
    if (_story_start_ticks(proc) != start_ticks or _story_namespace(proc) != namespace
            or _story_namespace(local) != namespace):
        raise RuntimeError("clinical_listener_not_proven")
    return pid, start_ticks, namespace, listener


def verify_story(values, *, previous_pid=None):
    """Opt-in read-only check; not release, receipt rotation or code proof."""
    def report(state, ready=False):
        print(json.dumps({"story_postboot": state, "ready": ready,
                          "source_revision_verified": False,
                          "receipt_rotation_verified": False}))
        return 0 if ready else 3

    try:
        current = _story_owner_id()
    except (OSError, ValueError, IndexError, RuntimeError):
        return report("clinical_listener_not_proven")
    if previous_pid is not None and current[0] == previous_pid:
        return report("previous_owner_still_running")

    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly)
    req = urllib.request.Request(f"http://{STORY_LOOPBACK}:{PORT}/stand/diagnostics",
                                 headers={"x-stand-token": values["STAND_ACCESS_TOKEN"]})
    try:
        with client.open(req, timeout=8) as response:
            if response.status != 200 or response.headers.get("Cache-Control", "").lower() != "no-store":
                return report("feature_status_unavailable")
            body = response.read(2_000_001)
            if len(body) > 2_000_000:
                return report("feature_status_unavailable")
            payload = json.loads(body)
    except urllib.error.HTTPError as exc:
        with exc:
            return report("stand_auth_mismatch" if exc.code in (401, 403) else "feature_status_unavailable")
    except (OSError, ValueError, RecursionError):
        # Never print or include error text, URLs, configuration, or diagnostics body.
        return report("feature_status_unavailable")

    try:
        unchanged = _story_owner_id() == current
    except (OSError, ValueError, IndexError, RuntimeError):
        unchanged = False
    if not unchanged:
        return report("owner_changed")
    if not isinstance(payload, dict):
        return report("feature_status_unavailable")
    health = payload.get("health")
    if not isinstance(health, dict) or health.get("venue_context") != "clinical" or health.get("hardware_mode") != "physical":
        return report("clinical_identity_unproven")
    feature = payload.get("feature_readiness")
    status = feature.get("own_story_6") if isinstance(feature, dict) else None
    if not isinstance(status, dict):
        return report("feature_status_unavailable")
    state, receipt, ready = (status.get("state"), status.get("receipt"), status.get("ready"))
    if (not isinstance(state, str) or not isinstance(receipt, str)
            or state not in STORY_STATES.get(receipt, ())
            or ready is not (state == "ready")):
        return report("feature_status_invalid")
    if ready:
        return report("runtime_ready_revision_unverified", ready=True)
    return report(state)


def _open_boot_log():
    """Lease the private log before changing any bytes; survive the service exec."""
    import fcntl
    directory = ROOT / "runtime"
    fd = directory_fd = None
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        directory_fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        info = os.fstat(directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise RuntimeError("clinical_boot_log_untrusted")
        fd = os.open("clinical-boot.log", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
                     | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise RuntimeError("clinical_boot_log_untrusted")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("clinical_boot_log_busy") from None
        # With one owned open-file description, stdout/stderr inherit the lease.
        # A duplicate boot cannot truncate while that owner is still writing.
        os.ftruncate(fd, 0)
        opened, fd = fd, None
        return opened
    except OSError:
        raise RuntimeError("clinical_boot_log_untrusted") from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory_fd is not None:
            os.close(directory_fd)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["plan","run","verify","verify-story"],nargs="?",default="plan")
    parser.add_argument("--previous-pid", type=int, help="For verify-story: require a different PID, not proof of receipt rotation.")
    args=parser.parse_args()
    if args.previous_pid is not None and (args.mode != "verify-story" or args.previous_pid <= 1):
        parser.error("--previous-pid requires verify-story and a PID greater than 1")
    values=profile()
    if args.mode=="plan":
        print("Clinical plan only. Profile readable. No hardware, process or task changes.")
        return 0
    if args.mode=="verify":
        return verify(values)
    if args.mode=="verify-story":
        return verify_story(values, previous_pid=args.previous_pid)
    exclusive()
    os.chdir(ROOT)
    # Do not inherit overrides from interactive PowerShell or WSLENV.
    env={k:v for k,v in os.environ.items() if k in (
        "PATH","USER","LANG","WSL_INTEROP","WSL_DISTRO_NAME","LD_LIBRARY_PATH","XDG_RUNTIME_DIR")}
    env["HOME"]=str(ROOT.parent)
    env["MISHKA_ENV_FILE"]=str(ROOT/".env")
    os.umask(0o077)
    # A non-interactive scheduled WSL action has no console. Keep only
    # the current attempt inside the private runtime directory.
    fd = _open_boot_log()
    for target in (1, 2):
        os.dup2(fd, target)
    if fd > 2:
        os.close(fd)
    os.execve(str(ROOT/"start.sh"),[str(ROOT/"start.sh")],env)


if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Never echo exception messages, HTTP bodies, paths or tokens.
        codes = {"clinical_checkout_mismatch", "clinical_profile_mismatch", "max_dependency_missing",
                 "existing_stand_or_guard", "clinical_listener_not_proven", "owner_changed",
                 "clinical_boot_log_busy", "clinical_boot_log_untrusted"}
        print("Clinical check failed", str(exc) if str(exc) in codes else type(exc).__name__, file=sys.stderr)
        sys.exit(2)
