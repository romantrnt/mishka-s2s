"""Actual stand/terminal guard with synthetic raw socket and real PTY only."""
import asyncio
import time

import pytest

from app.foundation import clinical_hidraw
from app.foundation.audio_terminal_restart import AudioTerminalRestart, Journal
from app.foundation.clinical_raw_input import RawHIDInputAdapter
from raw_native_fixture import RawNativeRig, SPACE_REPORT, ZERO_REPORT
from test_clinical_light_start import physical, eventually
from test_clinical_usb import rig, ports
from test_native_audio_retirement import DriverError


@pytest.mark.asyncio
async def test_admitted_raw_hid_terminal_audio_explicitly_denied(rig, ports, monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("MISHKA_BENCH_RESTART_ADMISSION_REQUIRED", "1")
    monkeypatch.setenv("MISHKA_CLINICAL_HID_RAW_REQUIRED", "1")
    native = RawNativeRig(rig, clinical_hidraw)
    runtime = tmp_path / "exact-private-raw-audio-restart"
    runtime.mkdir(mode=0o700)
    exits = []
    observed = []
    controller = AudioTerminalRestart(Journal(runtime), lambda: exits.append("graceful") or True)
    try:
        # Keep the actual failed strict native close visible on graceful test
        # fixture teardown; it is not a successful owner-release receipt.
        with pytest.raises(ExceptionGroup, match="Application cleanup was incomplete") as exc:
            async with physical(rig, monkeypatch, late=True) as (api, owner, tty):
                native.install(monkeypatch)
                owner._audio_terminal_restart = controller
                until = time.monotonic() + 4
                while owner._raw_standby_arm is None and time.monotonic() < until:
                    await owner._clinical_hardware_once()
                    await asyncio.sleep(.035)
                assert owner._raw_standby_arm is not None
                reader = owner.input_adapter
                assert isinstance(reader, RawHIDInputAdapter)
                assert native.get_count == native.open_count == 1
                native.interrupt(SPACE_REPORT)
                await eventually(api.state.lifecycle.admits_users)
                assert reader.admitted_raw_current() and owner.physical_hardware_ready()
                assert reader.diagnostics()["raw_transport"]["report_count"] == 1
                assert reader.diagnostics()["initial_level_sync"]["status"] == "raw_control"
                assert not await owner._observe_audio_terminal_restart()
                old = ports.opens[-1]
                close_calls = []
                def fail_close(ignore_errors=True):
                    close_calls.append(ignore_errors)
                    if not ignore_errors:
                        raise DriverError("synthetic native close")
                old.close = fail_close
                old.active = False
                await owner._clinical_hardware_once()
                g = owner.audio_recovery_guard_snapshot()
                assert g["phase"] == "terminal_close_unverified"
                assert g["known_unprotected"] is True and g["bench_admission_closed"] is True
                assert all(g[k] is False for k in ("active_visit","urgent","alerts","manual","speech",
                    "local_work_pending","audio_io_in_flight","audio_cleanup_pending","audio_released","in_flight"))
                assert g["pending_writes"] == 0
                assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
                assert owner.input_adapter is reader and reader.transport_current()
                assert not reader.admitted_raw_current() and not owner._clinical_host_role_released("audio")
                # A future compatibility method must never be reached via the
                # legacy probe while raw mode owns the only semantic descriptor.
                monkeypatch.setattr(reader, "observe_admission_on_hook",
                                    lambda: observed.append("forbidden"), raising=False)
                assert not await owner._observe_audio_terminal_restart()
                assert owner._audio_restart_raw_denied_incident == g["incident_id"]
                assert not exits and not observed and controller._first is None
                # Actual local raw packet changes during closed admission do
                # not substitute new physical-level proof or generate a visit.
                seq = owner._physical_sequence
                count = reader.diagnostics()["raw_transport"]["report_count"]
                native.interrupt(ZERO_REPORT, SPACE_REPORT)
                await eventually(lambda: reader.diagnostics()["raw_transport"]["report_count"] == count + 2)
                await asyncio.sleep(2.1)
                await owner._clinical_hardware_once()
                assert not await owner._observe_audio_terminal_restart()
                assert not exits and not observed and controller._first is None
                assert owner._physical_sequence == seq
                assert not owner._bench_admission_permitted() and not api.state.lifecycle.admits_users()
                assert all(s.handset == "down" and not s.interaction_open
                           for s in owner.application.canonical_runtime.sessions.values())
                assert g["incident_id"] == owner.audio_recovery_guard_snapshot()["incident_id"]
                assert native.open_count == native.get_count == 1
                assert len(ports.opens) == 1 and close_calls == [False]
                assert controller.journal.load()[0] == []
                reasons = [r for r in caplog.records
                           if r.getMessage() == "Audio terminal restart withheld: raw HID onhook evidence unqualified"]
                assert len(reasons) == 1
        assert exc.value.subgroup(DriverError) is not None
    finally:
        native.dispose()
    assert native.close_count == 1 and not native.evdev_open_attempts
