"""Exercise the real shell/bootstrap boundary without opening models or devices."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / 'phone'
    (root / '.venv/bin').mkdir(parents=True)
    (root / '.venv/bin/python').symlink_to(sys.executable)
    (root / 'app/foundation').mkdir(parents=True)
    (root / 'scripts').mkdir()
    for name in ['start.sh', 'app/foundation/runtime_env.py', 'app/foundation/guest_guardian.py',
                 'app/foundation/lighting_role_recovery.py', 'app/foundation/clinical_usb.py']:
        shutil.copy2(ROOT / name, root / name)
    (root / 'scripts/run_stand.py').write_text(
        'import json,os,time\n'
        'from pathlib import Path\n'
        'print(json.dumps({k:os.environ.get(k) for k in '
        '["MISHKA_PORT","MISHKA_MIC_GAIN","MISHKA_ROOT","STAND_ACCESS_TOKEN"]}),flush=True)\n'
        'if os.environ.get("HOLD_TEST_OWNER"):time.sleep(30)\n'
    )
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    envfile = root / '.env'
    envfile.write_text(f'MISHKA_PORT={port}\nMISHKA_ALLOW_NONCANONICAL_PORT=1\n'
                       'MISHKA_HOST=127.0.0.1\nMISHKA_MIC_GAIN=1.25\n'
                       'STAND_ACCESS_TOKEN="literal-$(touch should-not-exist)"\n')
    envfile.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('MISHKA_', 'STAND_', 'HOLD_TEST_'))}
    env.pop('PYTHONPATH', None)
    return root, env


def launch(root, env):
    return subprocess.run(['./start.sh'], cwd=root, env=env, text=True,
                          capture_output=True, timeout=10)


def test_plain_start_loads_private_profile_before_exec(checkout):
    root, env = checkout
    result = launch(root, env)
    assert result.returncode == 0, result.stderr
    actual = json.loads(result.stdout)
    assert actual['MISHKA_PORT'] != '8000'
    assert actual['MISHKA_MIC_GAIN'] == '1.25'
    assert actual['MISHKA_ROOT'] == str(root)
    assert actual['STAND_ACCESS_TOKEN'] == 'literal-$(touch should-not-exist)'
    assert not (root / 'should-not-exist').exists()


def test_explicit_process_override_still_wins(checkout):
    root, env = checkout
    env['MISHKA_MIC_GAIN'] = '0.8'
    result = launch(root, env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['MISHKA_MIC_GAIN'] == '0.8'


def test_insecure_secret_profile_fails_before_app(checkout):
    root, env = checkout
    (root / '.env').chmod(0o644)
    result = launch(root, env)
    assert result.returncode != 0
    assert not result.stdout
    assert 'literal-' not in result.stderr
    assert not (root / 'physical.pid').exists()


def test_existing_owner_fails_before_second_app(checkout):
    root, env = checkout
    env['HOLD_TEST_OWNER'] = '1'
    first = subprocess.Popen(['./start.sh'], cwd=root, env=env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert json.loads(first.stdout.readline())['MISHKA_ROOT'] == str(root)
        pid = (root / 'physical.pid').read_text()
        second = launch(root, env)
        assert second.returncode != 0 and not second.stdout
        assert 'already running' in second.stderr
        assert (root / 'physical.pid').read_text() == pid
    finally:
        first.terminate()
        first.communicate(timeout=5)
    # Lock is released when the first owner exits.
    env.pop('HOLD_TEST_OWNER')
    assert launch(root, env).returncode == 0


def test_occupied_port_fails_before_app(checkout):
    root, env = checkout
    values = dict(line.split('=', 1) for line in (root / '.env').read_text().splitlines())
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', int(values['MISHKA_PORT'])))
        sock.listen()
        result = launch(root, env)
    assert result.returncode != 0 and not result.stdout
    assert not (root / 'physical.pid').exists()
