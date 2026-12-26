#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo 'Missing .venv/bin/python; install the documented runtime first.' >&2
  exit 2
fi

# Load the same strict dotenv before exec: native CUDA and Python imports need
# their environment at interpreter startup. Never source secrets as shell code.
exec "$ROOT/.venv/bin/python" - "$ROOT" <<'PY'
import fcntl
import os
from pathlib import Path
import socket
import sys

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from app.foundation.runtime_env import _load_runtime_env, attach_wsl_usb, resolve_port

os.environ.setdefault("MISHKA_ENV_FILE", str(root / ".env"))
_load_runtime_env()
port = resolve_port()
os.environ.setdefault("MISHKA_ROOT", str(root))
os.environ.setdefault("MISHKA_CACHE_ROOT", str(root / "runtime/cache"))
os.environ.setdefault("PYTHONUNBUFFERED", "1")
if Path("/mnt/wslg/PulseServer").is_socket():
    os.environ.setdefault("PULSE_SERVER", "unix:/mnt/wslg/PulseServer")
if Path("/usr/lib/wsl/lib").is_dir():
    os.environ["PATH"] = os.environ.get("PATH", "") + ":/usr/lib/wsl/lib"
libs = [str(p) for p in (root / ".venv/lib").glob("python*/site-packages/nvidia/*/lib")]
libs += [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(dict.fromkeys(libs))

# Keep one owner through exec; an unrelated listener also blocks startup before
# models or devices open. SO_REUSEADDR permits a clean restart after TIME_WAIT.
state = root / "runtime"
state.mkdir(exist_ok=True)
fd = os.open(state / "stand.lock", os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    host = os.environ.get("MISHKA_HOST", "0.0.0.0")
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
except OSError:
    raise SystemExit("Stand already running or configured port unavailable; nothing started.")
best_effort_usb = os.getenv("MISHKA_USB_BEST_EFFORT", "").strip().lower() in {"1", "true", "yes"}
try:
    usb_report = attach_wsl_usb(best_effort=best_effort_usb)
    if best_effort_usb and any(usb_report.get(k) for k in ("missing", "ambiguous", "not_shared", "error")):
        print(
            "USB best-effort attach notice: "
            f"missing={usb_report.get('missing')} not_shared={usb_report.get('not_shared')} error={usb_report.get('error')}",
            file=sys.stderr,
        )
except RuntimeError as exc:
    raise SystemExit(str(exc)) from None
os.set_inheritable(fd, True)
(root / "physical.pid").write_text(str(os.getpid()) + "\n")
python = str(root / ".venv/bin/python")
# Only after the process lock, bind probe, USB configuration and PID publication.
# A local operator may open the observer automatically; no viewer can block headless boot.
if os.isatty(1) and os.environ.get("WSL_INTEROP"):
    try:
        from scripts.desk_interactive import open_for_local_start
        open_for_local_start(root)
    except (ImportError, OSError):
        pass
# Only the explicit exact physical Bench profile uses a local parent. The
# installed Windows failure-retry policy is not relied on; actual return15
# did not schedule a retry after the configured interval. No other launch
# changes. The same lock is retained even across a positively terminal child.
# Never inherit a stale marker from an interactive environment.
os.environ.pop("MISHKA_AUDIO_SUPERVISOR_OWNER", None);os.environ.pop("MISHKA_AUDIO_SUPERVISOR_LOCK_FD", None)
if os.getenv("MISHKA_BENCH_RESTART_ADMISSION_REQUIRED") == "1" and os.getenv("MISHKA_HARDWARE_MODE", "").strip().lower() == "physical":
    from app.foundation.audio_boot_supervisor import can_supervise, supervise
    if can_supervise(root, fd, os.environ):
        raise SystemExit(supervise(root, python, fd, os.environ, host, port))
os.execve(python, [python, "-u", str(root / "scripts/run_stand.py")], os.environ)
PY
