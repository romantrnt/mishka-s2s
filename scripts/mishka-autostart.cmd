@echo off
setlocal
set "MISHKA_LAUNCHER=%~f0"
powershell.exe -NoLogo -NoProfile -Command "$s=[IO.File]::ReadAllText($env:MISHKA_LAUNCHER); $p=($s -split '(?m)^# POWERSHELL\r?$',2)[1]; & ([scriptblock]::Create(($p -split '(?m)^# PYTHON\r?$',2)[0]))"
set "MISHKA_EXIT=%ERRORLEVEL%"
if not "%MISHKA_EXIT%"=="0" if /I not "%~1"=="--task" pause
exit /b %MISHKA_EXIT%
# POWERSHELL
$ErrorActionPreference = 'Stop'
try {
    $source = [IO.File]::ReadAllText($env:MISHKA_LAUNCHER)
    $python = ($source -split '(?m)^# PYTHON\r?$', 2)[1]
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($python))
    $command = "import base64;exec(base64.b64decode('$encoded'))"
    & "$env:SystemRoot\System32\wsl.exe" -d Ubuntu-24.04 -u server --cd /home/server/mishka -- python3 -u -c $command --mishka-launcher-root=/home/server/mishka
    exit $LASTEXITCODE
} catch {
    Write-Host 'MISHKA: Windows could not start WSL Ubuntu-24.04 as server. Check that distribution and user.'
    exit 2
}
# PYTHON
"""Single-file Windows entry performing a clean restart of /home/server/mishka only."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path('/home/server/mishka')
READY_TIMEOUT_S = 900
STOP_TIMEOUT_S = 15
PORT_WAIT_S = 10
POLL_S = 2

_STAND_SCRIPTS = (
    'scripts/run_stand.py',
    'scripts/experimental_tts_worker.py',
    'scripts/rvc_worker.py',
    'scripts/rvc_trained_worker.py',
    'start.sh',
)


def _read_proc_cmdline(pid):
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return []
    return [part.decode('utf-8', errors='replace') for part in raw.split(b'\x00') if part]


def _read_proc_ppid(pid):
    try:
        stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    rparen = stat.rfind(')')
    if rparen < 0:
        return None
    fields = stat[rparen + 2:].split()
    return int(fields[1]) if len(fields) >= 2 and fields[1].isdigit() else None


def _ancestor_pids(start_pid=None):
    pid = os.getpid() if start_pid is None else start_pid
    seen = set()
    while pid and pid > 1 and pid not in seen:
        seen.add(pid)
        pid = _read_proc_ppid(pid)
    return seen


def _is_stand_root_cmdline(args, root_str):
    if not args:
        return False
    prefix = root_str.rstrip('/') + '/'
    launcher_marker = f'--mishka-launcher-root={root_str.rstrip("/")}'
    if launcher_marker in args:
        return True
    for arg in args:
        if any(arg == prefix + rel or arg.endswith('/' + rel) and arg.startswith(prefix) for rel in _STAND_SCRIPTS):
            return True
    # Match legacy mishka-autostart.cmd bootstrap whose base64 script targets this exact ROOT.
    if len(args) >= 3 and 'python' in Path(args[0]).name and '-c' in args:
        joined = ' '.join(args)
        if f"ROOT = Path('{root_str.rstrip('/')}')" in joined:
            return True
    return False


def find_stand_pids(root):
    """Return all PIDs belonging strictly to this stand root and their descendants."""
    root_str = str(Path(root).resolve())
    protected = _ancestor_pids()
    children_by_ppid = {}
    root_matches = set()

    try:
        entries = [int(p.name) for p in Path('/proc').iterdir() if p.name.isdigit()]
    except OSError:
        return set()

    for pid in entries:
        ppid = _read_proc_ppid(pid)
        if ppid is not None:
            children_by_ppid.setdefault(ppid, []).append(pid)
        if pid in protected:
            continue
        args = _read_proc_cmdline(pid)
        if _is_stand_root_cmdline(args, root_str):
            root_matches.add(pid)

    # Also inspect physical.pid if it still points to a process under this exact root.
    pid_file = Path(root) / 'physical.pid'
    try:
        saved = int(pid_file.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        saved = None
    if saved and saved not in protected and saved in entries:
        args = _read_proc_cmdline(saved)
        if _is_stand_root_cmdline(args, root_str):
            root_matches.add(saved)

    all_pids = set()
    stack = list(root_matches)
    while stack:
        cur = stack.pop()
        if cur in all_pids or cur in protected:
            continue
        all_pids.add(cur)
        for child in children_by_ppid.get(cur, ()):
            if child not in all_pids and child not in protected:
                stack.append(child)
    return all_pids


def _stand_serial_fds(pids):
    held = []
    for pid in pids:
        fd_dir = Path(f'/proc/{pid}/fd')
        try:
            for fd in fd_dir.iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target.startswith(('/dev/ttyACM', '/dev/ttyUSB')):
                    held.append((pid, target))
        except OSError:
            continue
    return held


def owner_running(root):
    try:
        with (root / 'runtime/stand.lock').open('rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def port_in_use(port):
    if not port or port <= 0:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(('127.0.0.1', port)) == 0


def describe_port_holder(port):
    """Best-effort identification of the non-Mishka process holding TCP port."""
    try:
        out = subprocess.check_output(
            ['ss', '-H', '-ltnp', f'sport = :{port}'],
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        ).strip()
        if out:
            match = re.search(r'users:\(\("([^"]+)",pid=(\d+)', out)
            if match:
                name, pid = match.group(1), match.group(2)
                return f'PID={pid} ({name})'
            return out.splitlines()[0][:120]
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        out = subprocess.check_output(
            ['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fp', '-Fc'],
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        ).strip()
        pid = name = None
        for line in out.splitlines():
            if line.startswith('p') and pid is None:
                pid = line[1:]
            elif line.startswith('c') and name is None:
                name = line[1:]
        if pid:
            return f'PID={pid} ({name or "unknown"})'
    except (OSError, subprocess.SubprocessError):
        pass
    return 'unknown process (check ss -ltnp)'


def stop_stand_instances(root, port, timeout_s=STOP_TIMEOUT_S):
    """Stop all instances of THIS stand and their child processes, waiting for lock/port/serial release."""
    pids = find_stand_pids(root)
    if not pids and not owner_running(root):
        return True

    if pids:
        print(f'MISHKA: stopping {len(pids)} existing stand process(es) before clean restart...', flush=True)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    deadline = time.monotonic() + timeout_s
    escalated = False
    while time.monotonic() < deadline:
        remaining = find_stand_pids(root)
        serial_held = _stand_serial_fds(remaining)
        if not remaining and not owner_running(root) and not serial_held and not port_in_use(port):
            return True
        if remaining and not escalated and (deadline - time.monotonic()) < min(4.0, timeout_s * 0.35):
            for pid in remaining:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            escalated = True
        time.sleep(0.25)

    remaining = find_stand_pids(root)
    if remaining:
        for pid in remaining:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.5)
    return not find_stand_pids(root) and not owner_running(root)


def ready_status(port, token):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(f'http://127.0.0.1:{port}/ready',
                                     headers={'x-stand-token': token})
    try:
        try:
            response = opener.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status in (401, 403):
                return False, 'authentication_failed'
            data = json.load(response)
            if not isinstance(data, dict) or not isinstance(data.get('lifecycle'), dict):
                return False, 'invalid_local_readiness'
            if (response.status == 200 and data.get('ready') is True
                    and data.get('lifecycle', {}).get('state') == 'READY'
                    and data.get('physical_hardware_ready') is True):
                return True, 'READY'
            if data.get('lifecycle', {}).get('state') == 'DEGRADED':
                return False, 'runtime_degraded'
            return False, 'initializing_models_and_hardware'
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return False, 'waiting_for_local_http'


def startup_failure(log, offset):
    # Export only known bootstrap errors, never arbitrary application/log content.
    allowed = re.compile(
        r'(?:Required USB device [0-9a-f]{4}:[0-9a-f]{4} is (?:missing|ambiguous|not shared)'
        r'|USB auto-attach (?:unavailable: usbipd\.exe not found|command failed or timed out|received invalid device state)'
        r'|MISHKA_USB_IDS requires unique comma-separated VID:PID values'
        r'|Stand already running or configured port unavailable; nothing started\.'
        r'|Missing \.venv/bin/python; install the documented runtime first\.)')
    try:
        with log.open('rb') as source:
            source.seek(max(offset, log.stat().st_size - 32768))
            lines = source.read(32768).decode('utf-8', errors='replace').splitlines()
        for line in reversed(lines):
            if allowed.fullmatch(line):
                return line
    except OSError:
        pass
    return 'start.sh exited; inspect logs/stand.log locally (no automatic restart).'


def launch(root, port, token, timeout=READY_TIMEOUT_S):
    log = root / 'logs/stand.log'
    if not stop_stand_instances(root, port):
        print('MISHKA: existing stand owner did not release lock cleanly; nothing started.', flush=True)
        return 2

    wait_deadline = time.monotonic() + PORT_WAIT_S
    while port_in_use(port) and time.monotonic() < wait_deadline:
        time.sleep(0.25)
    if port_in_use(port):
        holder = describe_port_holder(port)
        print(f'MISHKA: configured port {port} is occupied by another process ({holder}); not killing it, nothing started.', flush=True)
        return 2

    log.parent.mkdir(exist_ok=True)
    offset = log.stat().st_size if log.exists() else 0
    with log.open('ab', buffering=0) as output:
        child = subprocess.Popen(['./start.sh'], cwd=root, stdout=output, stderr=output)
    print('MISHKA: clean restart launched via start.sh (attaching configured USB/COM devices); waiting up to 15 minutes for real READY.', flush=True)

    deadline = time.monotonic() + timeout
    reason = 'waiting_for_owner'
    while time.monotonic() < deadline:
        owned = owner_running(root)
        if owned:
            ready, reason = ready_status(port, token)
            if ready:
                print('MISHKA: READY. Software and physical hardware admitted; this does not verify receiver audibility.', flush=True)
                if child.poll() is None:
                    print('MISHKA: keep this window/task open while the stand is in use.', flush=True)
                    return child.wait()
                return 0
        if child.poll() is not None and not owned:
            print('MISHKA: ' + startup_failure(log, offset), flush=True)
            return child.returncode or 2
        time.sleep(POLL_S)
    print('MISHKA: READY timeout (' + reason + '). Existing process was left running; inspect logs/stand.log locally.', flush=True)
    return 3


def main():
    if (os.getenv('WSL_DISTRO_NAME') != 'Ubuntu-24.04'
            or pwd.getpwuid(os.getuid()).pw_name != 'server'):
        print('MISHKA: requires WSL Ubuntu-24.04 and user server.', flush=True)
        return 2
    if not os.access(ROOT / 'start.sh', os.X_OK) or not os.access(ROOT / '.venv/bin/python', os.X_OK):
        print('MISHKA: /home/server/mishka/start.sh or .venv/bin/python is missing.', flush=True)
        return 2
    sys.path.insert(0, str(ROOT))
    try:
        from app.foundation.runtime_env import _load_runtime_env, resolve_port
        os.environ.setdefault('MISHKA_ENV_FILE', str(ROOT / '.env'))
        _load_runtime_env()
        port = resolve_port()
    except (OSError, RuntimeError, ImportError, ValueError):
        print('MISHKA: local runtime profile is missing, invalid or insecure; check .env locally.', flush=True)
        return 2
    try:
        return launch(ROOT, port, os.getenv('STAND_ACCESS_TOKEN', ''))
    except OSError:
        print('MISHKA: cannot open runtime/log files or execute start.sh; check local permissions.', flush=True)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
