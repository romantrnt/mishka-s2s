from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from app.foundation import max_client_runtime as runtime


def test_expo_rfid_daily_renewal_uses_moscow_boundary_and_survives_restart(tmp_path):
    before = datetime(2026, 12, 6, 20, 59, tzinfo=timezone.utc)
    after = datetime(2026, 12, 6, 21, 0, tzinfo=timezone.utc)
    clock = [before]
    calls = []
    first = runtime._SyntheticExpoDayRenewal(tmp_path, calls.append, now=lambda: clock[0])
    assert first.run_if_due()
    assert not first.run_if_due()
    second = runtime._SyntheticExpoDayRenewal(tmp_path, calls.append, now=lambda: clock[0])
    assert not second.run_if_due()
    clock[0] = after
    assert second.run_if_due()
    assert not first.run_if_due()
    clock[0] = before
    assert not first.run_if_due()
    assert calls == [before, after]


def test_expo_rfid_daily_renewal_retries_after_failure(tmp_path):
    attempts = []
    def native(now):
        attempts.append(now)
        if len(attempts) == 1:
            raise OSError("database busy")
    renewal = runtime._SyntheticExpoDayRenewal(tmp_path, native)
    with pytest.raises(OSError):
        renewal.run_if_due()
    assert renewal.run_if_due()
    assert not renewal.run_if_due()
    assert len(attempts) == 2


def test_expo_rfid_renewal_is_not_run_on_each_poll_or_in_clinical_mode():
    enabled = dict(max_client_source="local_demo", max_synthetic_data=True,
                   runtime_mode="exhibition", venue_context="exhibition")
    assert runtime._synthetic_expo_renew_enabled(SimpleNamespace(**enabled))
    for overrides in ({"venue_context": "clinical"}, {"runtime_mode": "clinical"},
                      {"max_client_source": "expo_phone"}, {"max_synthetic_data": False}):
        assert not runtime._synthetic_expo_renew_enabled(SimpleNamespace(**(enabled | overrides)))

    calls = []
    renewal = SimpleNamespace(start=lambda: calls.append("start"), close=lambda: calls.append("close"))
    source = SimpleNamespace(start=lambda: True, poll=lambda: "scan", close=lambda: True)
    client = runtime._OwnedDemoClient(source, renewal=renewal)
    assert client.start()
    assert client.poll() == client.poll() == "scan"
    assert client.close()
    assert calls == ["start", "close"]


def test_native_reader_reopens_on_missing_and_replug_without_client_restart():
    import os
    from pathlib import Path
    import subprocess
    import sys
    import textwrap

    vendor = os.environ.get("MISHKA_TEST_MAX_BUNDLE")
    if not vendor:
        pytest.skip("unchanged Max bundle or extracted fixture required")
    assert Path(vendor).exists()
    script = textwrap.dedent(r"""
        import sys
        sys.path.insert(0,sys.argv[1])
        from ubuntu_z2 import UbuntuZ2Capture, UbuntuReaderError
        events, tries, waits = [], [], []
        class Stop:
            done = False
            def is_set(self): return self.done
            def wait(self, seconds): waits.append(seconds)
        stop = Stop()
        capture = UbuntuZ2Capture()
        def find():
            tries.append(len(tries))
            if len(tries) == 1: raise UbuntuReaderError("reader_missing")
            return "/dev/input/event-reference-only"
        def read(path, receive, publish, stop):
            publish("connected")
            if len(tries) == 2: raise OSError("fake unplug")
            receive(b"fixture")
            stop.done = True
        capture._select_device = find
        capture._capture = read
        assert capture(lambda x: events.append(x), events.append, stop) == 0
        assert events == ["reader_missing", "connected", "disconnected", "connected", b"fixture"]
        assert waits == [1.0, 1.0]
    """)
    subprocess.run([sys.executable, "-B", "-c", script, vendor], check=True, timeout=10)


def test_native_renew_day_updates_only_synthetic_dates_and_preserves_acquaintance(tmp_path):
    import os
    import subprocess
    import sys
    import textwrap
    vendor = os.environ.get("MISHKA_TEST_MAX_BUNDLE")
    if not vendor:
        pytest.skip("unchanged Max bundle or extracted fixture required")
    script = textwrap.dedent(r"""
        import sqlite3, sys
        from datetime import datetime, timezone
        from pathlib import Path
        sys.path.insert(0,sys.argv[1])
        from phone_demo_database import DemoDatabase
        from app.foundation.max_client_runtime import _SyntheticExpoDayRenewal
        root = Path(sys.argv[2])
        db = root / "demo.sqlite3"
        key = b"synthetic-check-only".ljust(32,b"-")
        before = datetime(2026,12,6,20,59,tzinfo=timezone.utc)
        now = datetime(2026,12,6,21,0,tzinfo=timezone.utc)
        DemoDatabase(db,key,now=lambda:before).initialize()
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO demo_acquaintance VALUES ('demo-1',4)")
        runner = _SyntheticExpoDayRenewal(root,lambda t:DemoDatabase(db,key,now=lambda:t).renew_day(),now=lambda:now)
        assert runner.run_if_due() and not runner.run_if_due()
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT DISTINCT operational_date FROM demo_bindings").fetchall()==[("2026-12-07",)]
            assert conn.execute("SELECT scans FROM demo_acquaintance").fetchone()==(4,)
    """)
    subprocess.run([sys.executable, "-B", "-c", script, vendor, str(tmp_path)], check=True, timeout=10)
