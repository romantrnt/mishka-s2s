"""Embedded launcher tests use local HTTP/fake bootstrap, never real hardware."""
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def launcher():
    source = (ROOT / 'scripts/mishka-autostart.cmd').read_text()
    namespace = {'__name__': 'launcher_test'}
    exec(compile(source.split('\n# PYTHON\n', 1)[1], 'mishka-autostart.cmd', 'exec'), namespace)
    return SimpleNamespace(**namespace)


@contextmanager
def http_ready(body, status=200, headers=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers.get('x-stand-token')))
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body.encode())
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


READY = '{"ready":true,"lifecycle":{"state":"READY"},"physical_hardware_ready":true}'


def hold_owner(root):
    (root / 'runtime').mkdir()
    lock = (root / 'runtime/stand.lock').open('wb')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return lock


def test_repeat_launch_performs_clean_restart_after_stopping_existing_owner(launcher, tmp_path, capsys, monkeypatch):
    stopped = []
    monkeypatch.setitem(launcher.launch.__globals__, 'stop_stand_instances', lambda r, p: stopped.append((r, p)) or True)
    monkeypatch.setitem(launcher.launch.__globals__, 'port_in_use', lambda p: False)
    monkeypatch.setitem(launcher.launch.__globals__, 'owner_running', lambda r: True)
    monkeypatch.setitem(launcher.launch.__globals__, 'ready_status', lambda p, t: (True, 'READY'))
    calls = []
    child = SimpleNamespace(poll=lambda: None, wait=lambda: calls.append('wait') or 0)
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda command, **kwargs: calls.append((command, kwargs['cwd'])) or child)
    assert launcher.launch(tmp_path, 18024, 'synthetic-token', timeout=1) == 0
    assert stopped == [(tmp_path, 18024)]
    assert calls == [(['./start.sh'], tmp_path), 'wait']
    output = capsys.readouterr().out
    assert 'READY.' in output and 'synthetic-token' not in output


def test_stand_cmdline_matching_excludes_mishka_stable_and_bak(launcher):
    assert launcher._is_stand_root_cmdline(
        ['/home/server/mishka/.venv/bin/python', '-u', '/home/server/mishka/scripts/run_stand.py'],
        '/home/server/mishka',
    )
    assert not launcher._is_stand_root_cmdline(
        ['/home/server/mishka-stable/.venv/bin/python', '-u', '/home/server/mishka-stable/scripts/run_stand.py'],
        '/home/server/mishka',
    )
    assert not launcher._is_stand_root_cmdline(
        ['/home/server/mishka-bak/.venv/bin/python', '-u', '/home/server/mishka-bak/scripts/run_stand.py'],
        '/home/server/mishka',
    )


@pytest.mark.parametrize('body,status,reason', [
    ('{"ready":true,"lifecycle":{"state":"READY"},"physical_hardware_ready":false}', 200, 'initializing_models_and_hardware'),
    ('{"ready":true,"lifecycle":{"state":"DEGRADED"},"physical_hardware_ready":true}', 200, 'runtime_degraded'),
    (READY, 503, 'initializing_models_and_hardware'),
    ('PRIVATE-TEXT', 200, 'waiting_for_local_http'),
    ('[]', 200, 'invalid_local_readiness'),
    ('{"lifecycle":[]}', 200, 'invalid_local_readiness'),
    ('PRIVATE-TEXT', 401, 'authentication_failed'),
])
def test_readiness_is_strict_and_returns_only_bounded_reason(launcher, body, status, reason, capsys):
    with http_ready(body, status) as (port, calls):
        assert launcher.ready_status(port, 'synthetic-token') == (False, reason)
        assert calls == [('/ready', 'synthetic-token')]
    assert 'PRIVATE' not in capsys.readouterr().out


def test_readiness_never_redirects_token_or_trusts_redirected_ready(launcher, capsys):
    with http_ready(READY) as (destination, destination_calls):
        with http_ready(READY, 302, {
            'Location': f'http://localhost:{destination}/unexpected',
        }) as (origin, origin_calls):
            ready, reason = launcher.ready_status(origin, 'synthetic-token')
    assert ready is False
    assert reason == 'initializing_models_and_hardware'
    assert origin_calls == [('/ready', 'synthetic-token')]
    assert destination_calls == []
    assert 'synthetic-token' not in capsys.readouterr().out


def test_readiness_ignores_environment_proxy_and_uses_local_server(launcher, monkeypatch, capsys):
    local_body = '{"ready":false,"lifecycle":{"state":"WARMING_UP"}}'
    with http_ready(READY) as (proxy, proxy_calls):
        with http_ready(local_body) as (origin, origin_calls):
            monkeypatch.setenv('http_proxy', f'http://127.0.0.1:{proxy}')
            monkeypatch.setenv('no_proxy', '')
            monkeypatch.setenv('NO_PROXY', '')
            # Do not let an opener cached by another test hide the old defect.
            monkeypatch.setattr(launcher.urllib.request, '_opener', None)
            assert launcher.ready_status(origin, 'synthetic-token') == (
                False, 'initializing_models_and_hardware')
    assert origin_calls == [('/ready', 'synthetic-token')]
    assert proxy_calls == []
    assert 'synthetic-token' not in capsys.readouterr().out


@pytest.mark.parametrize('payload', [
    b'PRIVATE-INVALID-HTTP-STATUS\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\n{}',
])
def test_malformed_or_partial_http_response_fails_without_exposing_response(launcher, payload, capsys):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.settimeout(2)

        def respond():
            connection, _ = listener.accept()
            with connection:
                connection.recv(4096)
                connection.sendall(payload)

        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        try:
            assert launcher.ready_status(listener.getsockname()[1], 'synthetic-token') == (
                False, 'waiting_for_local_http')
        finally:
            thread.join(timeout=3)
    assert not thread.is_alive()
    output = capsys.readouterr()
    assert output.out == output.err == ''


def test_new_launch_waits_for_actual_ready_and_holds_its_child(launcher, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(launcher.launch.__globals__, 'stop_stand_instances', lambda r, p: True)
    monkeypatch.setitem(launcher.launch.__globals__, 'port_in_use', lambda p: False)
    monkeypatch.setitem(launcher.launch.__globals__, 'owner_running', lambda root: True)
    monkeypatch.setitem(launcher.launch.__globals__, 'ready_status', lambda *a: (True, 'READY'))
    calls = []
    child = SimpleNamespace(poll=lambda: None, wait=lambda: calls.append('wait') or 7)
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda command, **kwargs: calls.append((command, kwargs['cwd'])) or child)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    assert launcher.launch(tmp_path, port, 'secret', timeout=1) == 7
    assert calls == [(['./start.sh'], tmp_path), 'wait']
    assert 'keep this window/task open' in capsys.readouterr().out


def test_occupied_port_by_foreign_process_reports_holder_and_never_kills(launcher, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(launcher.launch.__globals__, 'PORT_WAIT_S', 0.1)
    monkeypatch.setitem(launcher.launch.__globals__, 'describe_port_holder', lambda p: 'PID=4242 (foreign-app)')
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: pytest.fail('occupied port'))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        assert launcher.launch(tmp_path, listener.getsockname()[1], '', timeout=1) == 2
    out = capsys.readouterr().out
    assert 'PID=4242 (foreign-app)' in out and 'not killing it' in out


def test_failure_exports_only_current_known_bootstrap_error(launcher, tmp_path, monkeypatch, capsys):
    (tmp_path / 'logs').mkdir()
    log = tmp_path / 'logs/stand.log'
    log.write_text('Required USB device 0000:0000 is missing\nPRIVATE-OLD\n')

    def popen(*args, **kwargs):
        kwargs['stderr'].write(b'PRIVATE-NEW\nRequired USB device 1234:abcd is not shared\n')
        return SimpleNamespace(poll=lambda: 1, returncode=1)

    monkeypatch.setattr(launcher.subprocess, 'Popen', popen)
    assert launcher.launch(tmp_path, 0, 'PRIVATE-TOKEN', timeout=1) == 1
    output = capsys.readouterr().out
    assert '1234:abcd is not shared' in output
    assert '0000:0000' not in output and 'PRIVATE' not in output


def test_timeout_returns_exit_code_3(launcher, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(launcher.launch.__globals__, 'stop_stand_instances', lambda r, p: True)
    monkeypatch.setitem(launcher.launch.__globals__, 'port_in_use', lambda p: False)
    child = SimpleNamespace(poll=lambda: None, wait=lambda: 0)
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: child)
    assert launcher.launch(tmp_path, 0, '', timeout=0) == 3
    assert 'READY timeout' in capsys.readouterr().out


def test_wrong_context_fails_before_profile_and_process(launcher, monkeypatch, capsys):
    monkeypatch.setenv('WSL_DISTRO_NAME', 'Other-Distro')
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: pytest.fail('wrong context'))
    assert launcher.main() == 2
    assert 'requires WSL Ubuntu-24.04 and user server' in capsys.readouterr().out
