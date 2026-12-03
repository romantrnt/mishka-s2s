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
    & "$env:SystemRoot\System32\wsl.exe" -d Ubuntu-24.04 -u server --cd /home/server/mishka -- python3 -u -c $command
    exit $LASTEXITCODE
} catch {
    Write-Host 'MISHKA: Windows could not start WSL Ubuntu-24.04 as server. Check that distribution and user.'
    exit 2
}
# PYTHON
"""Single-file Windows entry; start.sh remains the owner of profile and USB setup."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path('/home/server/mishka')
READY_TIMEOUT_S = 900
POLL_S = 2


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
        r'|USB auto-attach (?:unavailable: usbipd.exe not found|command failed or timed out|received invalid device state)'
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
    child = None
    log = root / 'logs/stand.log'
    offset = 0
    if owner_running(root):
        print('MISHKA: existing owner found; checking READY without restarting.', flush=True)
    else:
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                print('MISHKA: configured port is occupied without the stand owner; nothing started.', flush=True)
                return 2
        log.parent.mkdir(exist_ok=True)
        offset = log.stat().st_size if log.exists() else 0
        with log.open('ab', buffering=0) as output:
            child = subprocess.Popen(['./start.sh'], cwd=root, stdout=output, stderr=output)
        print('MISHKA: start.sh launched; waiting up to 15 minutes for real READY.', flush=True)
    deadline = time.monotonic() + timeout
    reason = 'waiting_for_owner'
    while time.monotonic() < deadline:
        owned = owner_running(root)
        if owned:
            ready, reason = ready_status(port, token)
            if ready:
                print('MISHKA: READY. Software and physical hardware admitted; this does not verify receiver audibility.', flush=True)
                if child is not None and child.poll() is None:
                    print('MISHKA: keep this window/task open while the stand is in use.', flush=True)
                    return child.wait()
                return 0
        if child is not None and child.poll() is not None and not owned:
            print('MISHKA: ' + startup_failure(log, offset), flush=True)
            return child.returncode or 2
        if child is None and not owned:
            print('MISHKA: existing stand owner stopped before READY; nothing restarted.', flush=True)
            return 2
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
