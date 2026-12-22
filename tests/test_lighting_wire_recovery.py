"""Regression tests for stuck digit 2 checks, clear_all pickup fencing, DTR/RTS
assertion, USB re-enumeration framing recovery, and wire-level diagnostics.
"""
from __future__ import annotations

import asyncio
import errno
import fcntl
import logging
import termios

import pytest

from app.foundation.hardware import PosixSerialTransport
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
    LIGHTING_ELEMENT_IDS,
    LightingCommand,
    PhysicalLightingOutput,
    SerialLightingAdapter,
)
from app.foundation.stand import UARTLEDController
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_light_start import eventually, physical
from test_clinical_usb import ports, rig  # noqa: F401
from test_deferred_pickup_lighting import fill_color_phone
from test_lighting_scenario_wire import Wire


def test_clear_all_terminates_active_pickup_wave_and_prevents_stale_relight():
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire, digit_mode="fill_color")
    adapter.open()
    output = PhysicalLightingOutput(adapter)
    now = [10.0]
    led = UARTLEDController(None, output=output, monotonic_now=lambda: now[0], background_scheduler=False)
    try:
        led.exhibition_effects.start_pickup(now=now[0], button=6, home=False)
        output.flush()
        assert led.exhibition_effects.pickup_active
        assert any(output.snapshot().values())

        led.clear_all()
        output.flush()
        assert not led.exhibition_effects.pickup_active
        assert not any(output.snapshot().values())
        diag = adapter.diagnostics()
        assert diag["wire_targets_known"] == len(LIGHTING_ELEMENT_IDS)
        assert all(v == 0 for v in diag["wire_state"].values())

        # Advancing past every pickup stage must never re-light any channel.
        for step in (0.12, 0.24, 0.36, 0.50, 1.00):
            now[0] += step
            led.advance_effects(now[0])
            output.flush()
            assert not any(output.snapshot().values())
            assert all(v == 0 for v in adapter.diagnostics()["wire_state"].values())
    finally:
        output.close()
        adapter.close()


def test_posix_serial_open_asserts_dtr_rts_and_tolerates_pty_enotty(monkeypatch):
    device = NativeTTY()
    calls = []
    real_ioctl = fcntl.ioctl

    def record_ioctl(fd, op, arg, *rest):
        calls.append((op, list(arg) if hasattr(arg, "__iter__") else arg))
        if op == termios.TIOCMBIS:
            return 0
        return real_ioctl(fd, op, arg, *rest)

    transport = PosixSerialTransport(device.path)
    try:
        with monkeypatch.context() as mp:
            mp.setattr(fcntl, "ioctl", record_ioctl)
            transport.open()
            assert transport.modem_lines_asserted is True
            expected_bits = termios.TIOCM_DTR | termios.TIOCM_RTS
            assert any(op == termios.TIOCMBIS and bits == [expected_bits] for op, bits in calls)
        transport.close()

        def fail_enotty(fd, op, arg, *rest):
            if op == termios.TIOCMBIS:
                raise OSError(errno.ENOTTY, "not a modem tty")
            return real_ioctl(fd, op, arg, *rest)

        with monkeypatch.context() as mp:
            mp.setattr(fcntl, "ioctl", fail_enotty)
            transport.open()
            assert transport.modem_lines_asserted is False
    finally:
        transport.close()
        device.close()


@pytest.mark.asyncio
async def test_usb_reenumeration_after_fault_carries_framing_recovery_and_logs_idle_fault(
    rig, ports, monkeypatch, caplog  # noqa: F811
):
    """When USB drops and re-enumerates with a new devnum (usb.bound != new light),
    hotplug recovery still sends the newline framing reset before the dark frame,
    and an idle lighting fault is logged instead of returning silently.
    """
    async with physical(rig, monkeypatch) as (api, owner, device):
        await eventually(api.state.lifecycle.admits_users)
        device.receive()
        device.lines.clear()
        # Simulate a real USB disconnect: old owner's TX fails with EIO while a
        # partial fragment sits in the MCU RX buffer (leaving device dead until replug).
        import os as _os
        real_write = _os.write
        old_output = owner.lighting_output
        with monkeypatch.context() as mp:
            def dead_write(fd, data):
                if owner.lighting_output is old_output:
                    raise OSError(errno.EIO, "synthetic USB disconnect")
                return real_write(fd, data)
            mp.setattr(_os, "write", dead_write)
            with caplog.at_level(logging.WARNING):
                old_output._external_fault({"stage": "serial_read", "cause_type": "OSError", "errno": errno.EIO})
                await eventually(lambda: owner._lighting_fault_future is not None and owner._lighting_fault_future.done())
                # Wait for _recover_dark_once on the dead old owner to finish failing.
                await eventually(lambda: (old_output.diagnostics().get("dark_recovery") or {}).get("status") == "failed")
            assert any(
                "physical lighting fault latched" in rec.message
                and "stage=serial_read" in rec.message
                and "cause=OSError" in rec.message
                and "session_active=False" in rec.message
                for rec in caplog.records
            )
            assert not owner.physical_hardware_ready()

        # Partial fragment still sits in MCU RX buffer across USB re-enumeration.
        device.receive()
        device.lines.clear()
        device.buffer = b"12,1,"
        # Simulate USB re-enumeration assigning a new Linux devnum so bound != new candidate.
        (rig.parents["lighting"] / "devnum").write_text("99\n")
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)

        def received():
            device.receive()
            return len(device.lines) >= 19

        await eventually(received)
        # First line flushes the partial "12,1," fragment; next 18 lines clear channels 0..17 to 0.
        assert device.lines[0] == b"12,1,"
        assert sorted(int(line.split(b",")[0]) for line in device.lines[1:]) == list(range(18))
        assert not device.buffer and not any(device.state.values())
        diag = owner._lighting_diagnostics()
        assert diag["framing_recoveries"] == 1
        assert diag["wire_targets_known"] == 18
        assert all(v == 0 for v in diag["wire_state"].values())
        assert diag["recent_batches"] and diag["recent_batches"][-1]["lit_wire"] == {}


@pytest.mark.asyncio
async def test_repeated_silent_reentry_and_hangup_always_clear_digit_2_on_wire(tmp_path):
    """Repeat hold-6 -> silent menu -> button 6 -> lift -> hangup -> hold-6 in fill_color
    mode and verify app desired state, actual wire frames, and wire_state diagnostics all
    clear digit 2 (channel 12) and digit 6 (channel 2) with zero stale overwrites.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        adapter = h.stand.lighting_output.adapter
        # Check initial silent ROOT_MENU right after first hold-6.
        for cycle in range(4):
            diag = adapter.diagnostics()
            assert h.state.mode == "menu_ready" and h.state.silent_mode
            assert h.app.led.output.snapshot()["12"] == 0
            assert diag["wire_state"]["12"] == 0, f"cycle {cycle}: digit 2 stuck on wire"
            assert diag["wire_state"]["2"] == 0, f"cycle {cycle}: digit 6 stuck on wire"
            assert diag["wire_state"]["13"] == 1, f"cycle {cycle}: fill 2 should be lit in ROOT_MENU"
            # Verify recent_batches recorded step 6 lighting 12 and ROOT_MENU clearing 12.
            assert diag["recent_batches"][-1]["lit_wire"].get("12") is None

            # Trigger deferred pickup on button 6, then hang up mid-wave (alternate timings).
            await tap(6)
            await edge(0, False)
            await advance(0.10 if cycle % 2 == 0 else 0.40)
            await edge(0, True)
            assert h.state is None
            diag_dark = adapter.diagnostics()
            assert all(v == 0 for v in diag_dark["wire_state"].values()), (
                f"cycle {cycle}: residual wire state after hangup: {diag_dark['wire_state']}"
            )
            assert all(v == 0 for v in h.app.led.output.snapshot().values())

            # Re-enter silent menu via full hold-6 (steps 1..6 light digit 2 = 12, then ROOT_MENU clears it).
            await tap(6, 5.2)
            await advance(0.82)


@pytest.mark.asyncio
async def test_silent_hold_commit_applies_root_menu_before_async_audio_stop(tmp_path):
    """Even if a delayed audio_stop would be preempted by a concurrent event,
    silent_hold_6_started applies ROOT_MENU synchronously first so step 6's
    lit digit 2 (channel 12) cannot remain stuck on the wire.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        # Return to dark idle first.
        await edge(0, False)
        await edge(0, True)
        assert all(v == 0 for v in h.stand.lighting_output.adapter.diagnostics()["wire_state"].values())

        entered = asyncio.Event()
        release = asyncio.Event()
        orig_cancel = h.app.bounded_s2s.cancel_session

        async def slow_cancel(*args, **kwargs):
            entered.set()
            await release.wait()
            return await orig_cancel(*args, **kwargs)

        h.app.bounded_s2s.cancel_session = slow_cancel
        await edge(6, True)
        # Advance through steps 1..6 (step 6 lights channel 12 = digit 2).
        await advance(1.05)
        assert h.stand.lighting_output.adapter.diagnostics()["wire_state"]["12"] == 1

        # Trigger step 7 (silent_hold_6_started) while audio_stop is paused.
        commit = asyncio.create_task(advance(0.25))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            h.stand.lighting_output.flush()
            # ROOT_MENU MUST already have cleared channel 12 BEFORE audio_stop finishes!
            assert h.stand.lighting_output.adapter.diagnostics()["wire_state"]["12"] == 0
            assert h.app.led.output.snapshot()["12"] == 0
        finally:
            release.set()
            await asyncio.wait_for(commit, 3)
        await edge(6, False)
        assert h.state.mode == "menu_ready"
        assert h.stand.lighting_output.adapter.diagnostics()["wire_state"]["12"] == 0
