"""Deferred local operator entry point. Default is static, no socket/device access."""
import argparse
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
PORT = 18025
EXPECTED = Path("/home/clinical-example/mishka-clinical")


def profile():
    sys.path.insert(0,str(ROOT))
    from app.foundation.runtime_env import _parse_env_file
    values = _parse_env_file(ROOT/".env")
    check = {
        "MISHKA_HARDWARE_MODE":"physical", "MISHKA_PORT":str(PORT),
        "MISHKA_VENUE_CONTEXT":"clinical", "MISHKA_USB_BEST_EFFORT":"true",
        "MISHKA_ALLOW_DEGRADED_HARDWARE":"true",
    }
    if (ROOT != EXPECTED or any(values.get(k,"").lower()!=v for k,v in check.items())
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
    roots = [ROOT,ROOT.parent/"mishka",ROOT.parent/"mishka-expo"]
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if ((proc/"cwd").resolve(strict=True) in roots and
                    any(arg.endswith((b"run_stand.py", b"/guard.py", b"/start.sh"))
                        for arg in (proc/"cmdline").read_bytes().split(b"\0"))):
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
    pid=int((ROOT/"physical.pid").read_text())
    proc=Path("/proc")/str(pid)
    if not owner(proc,ROOT) or not listens(proc,PORT):
        raise RuntimeError("clinical_listener_not_proven")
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
    ready_status,ready=get("/ready")
    if h.get("venue_context")!="clinical" or h.get("hardware_mode")!="physical" or not owner(proc,ROOT) or not listens(proc,PORT):
        raise RuntimeError("owner_changed")
    usable=bool(health_status == ready_status == 200 and ready.get("ready") is True
                and h.get("physical_hardware_ready") and h.get("status")=="ready"
                and ready.get("software_runtime_usable") is True)
    print(json.dumps({"clinical_owner":True,"pid":pid,"hardware":bool(h.get("physical_hardware_ready")),
                      "usable":usable,"reader":bool((h.get("identity") or {}).get("reader_ready")),
                      "clinical_production_accepted":False}))
    return 0 if usable else 3


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["plan","run","verify"],nargs="?",default="plan")
    args=parser.parse_args()
    values=profile()
    if args.mode=="plan":
        print("Clinical plan only. Profile readable. No hardware, process or task changes.")
        return 0
    if args.mode=="verify":
        return verify(values)
    exclusive()
    os.chdir(ROOT)
    # Do not inherit overrides from interactive PowerShell or WSLENV.
    env={k:v for k,v in os.environ.items() if k in (
        "HOME","PATH","USER","LANG","WSL_INTEROP","WSL_DISTRO_NAME","LD_LIBRARY_PATH","XDG_RUNTIME_DIR")}
    env["MISHKA_ENV_FILE"]=str(ROOT/".env")
    os.umask(0o077)
    # A non-interactive scheduled WSL action has no console. Keep only
    # the current attempt inside the private runtime directory.
    log = ROOT / "runtime" / "clinical-boot.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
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
        codes = {"clinical_profile_mismatch", "max_dependency_missing", "existing_stand_or_guard",
                 "clinical_listener_not_proven", "owner_changed"}
        print("Clinical check failed", str(exc) if str(exc) in codes else type(exc).__name__, file=sys.stderr)
        sys.exit(2)
