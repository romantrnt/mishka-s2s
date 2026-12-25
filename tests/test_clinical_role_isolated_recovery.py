"""Offline synthetic role loss and PTY; no physical USB/Windows/audio."""
import asyncio
import os
import time
from dataclasses import replace
import pytest

from app.foundation import runtime_env
from app.foundation.lighting import LightingCommand
from test_clinical_light_start import physical, eventually
from test_clinical_usb import rig, ports


@pytest.mark.asyncio
async def test_released_hid_attach_not_starved_by_pending_cleanup_but_live_audio_denied(
        rig, ports, monkeypatch):
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    calls = []
    def attach(*, best_effort, only_ids):
        calls.append(tuple(only_ids))
        return {"attached": only_ids}
    monkeypatch.setattr(runtime_env, "attach_wsl_usb", attach)
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, _):
        await eventually(api.state.lifecycle.admits_users)
        monkeypatch.setenv("WSL_DISTRO_NAME", "Synthetic")
        reader, generation = owner.input_adapter, owner._hid_generation
        capture = ports.opens[-1]
        entered, release = asyncio.Event(), asyncio.Event()
        real_loss = owner._handle_hid_loss
        async def hold_loss(*args):
            entered.set()
            await release.wait()
            return await real_loss(*args)
        monkeypatch.setattr(owner, "_handle_hid_loss", hold_loss)
        for role in ("hid", "audio"):
            parent = rig.parents[role]
            (parent / "idProduct").rename(parent / "gone")
        try:
            assert not api.state.lifecycle.admits_users()
            await asyncio.wait_for(owner._clinical_hardware_once(), timeout=3.)
            assert entered.is_set() and not reader.is_ready()
            pending = owner._clinical_cleanup_task
            assert pending is not None and not pending.done()
            await owner._usb_attach_task
            assert calls == [(rig.usb.roles["hid"],)]
            assert owner._audio_bound and capture.active
            assert not owner._clinical_host_role_released("audio")
            assert owner._lighting_status["state"] == "available"
            assert owner._hid_generation == generation
            assert not owner.physical_hardware_ready()
            with pytest.raises(RuntimeError, match="old-owner cleanup"):
                await owner.start_hardware()
            # A second tick must neither queue another cleanup owner nor
            # run another Windows attach while backoff is active.
            await owner._clinical_hardware_once()
            assert owner._clinical_cleanup_task is pending and not pending.done()
            assert calls == [(rig.usb.roles["hid"],)]
            assert owner._hid_generation == generation
        finally:
            release.set()
            pending = owner._clinical_cleanup_task
            if pending is not None:
                await asyncio.wait_for(asyncio.shield(pending), 3.)
        await owner._clinical_hardware_once()
        if owner._usb_attach_task:
            await owner._usb_attach_task
        assert any(rig.usb.roles["audio"] in call for call in calls)
        assert not capture.active
        assert not api.state.lifecycle.admits_users()  # host result != guest endpoint
        assert all(set(call) <= {rig.usb.roles["hid"], rig.usb.roles["audio"]} for call in calls)
        for role in ("hid", "audio"):
            parent = rig.parents[role]
            (parent / "gone").rename(parent / "idProduct")
            (parent / "devnum").write_text("63" if role == "hid" else "64")
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        assert owner.input_adapter is not reader and owner._hid_generation > generation
        assert ports.opens[-1] is not capture and not capture.active
        assert not owner.application._active_audio
        assert owner._usb_host.snapshot()["state"] == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
async def test_failed_light_terminal_retries_same_owner_then_native_full_dark(protocol, rig, ports, monkeypatch):
    rig.settings = replace(rig.settings, lighting_digit_mode=protocol)
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        old = owner.lighting_output
        serial = owner.lighting_serial
        capture = ports.opens[-1]
        old.set_elements(tuple(LightingCommand(channel,1) for channel in (8,9,10,11)))
        await asyncio.to_thread(old.flush)
        tty.receive()
        assert tty.state[8] and tty.state[10]
        handled = []
        real_handle = owner._handle_lighting_fault
        async def twice_failed(*scope):
            handled.append(scope)
            if len(handled) <= 2:
                raise RuntimeError("synthetic old-owner cleanup failure")
            return await real_handle(*scope)
        monkeypatch.setattr(owner, "_handle_lighting_fault", twice_failed)
        write = os.write
        fd = serial.transport.fd
        def fail(fd_value, payload):
            if fd_value == fd:
                raise TimeoutError("synthetic CDC not draining")
            return write(fd_value, payload)
        monkeypatch.setattr(os, "write", fail)
        try:
            old.clear_all()
            with pytest.raises(ConnectionError):
                await asyncio.to_thread(old.flush)
            await eventually(lambda: owner._lighting_fault_future is not None and owner._lighting_fault_future.done())
            failed = old.diagnostics()
            tty.receive()
            assert failed["fault_latched"] and failed["dark_recovery"]["status"] == "failed"
            assert failed["wire_targets_known"] == 0 and not failed["firmware_acknowledged"]
            assert tty.state[8] and tty.state[10]  # synthetic MCU retains last actual writes
            assert not api.state.lifecycle.admits_users()
            # Force a guest disconnect observation only: the old descriptor
            # is still present, so this exact role must not be offered.
            assert not owner._clinical_host_role_released("lighting")
            await owner._clinical_hardware_once()
            assert len(handled) == 2 and handled[0] == handled[1]
            assert owner._clinical_cleanup_failures == 1
            assert 0 < owner._clinical_cleanup_retry_after - time.monotonic() <= 5.
            task = owner._clinical_cleanup_task
            assert task.done() and task.exception() is not None
            assert owner.lighting_output is old and owner._lighting_fault is handled[0][1]
            assert owner._lighting_fault_future.done() and owner._lighting_fault_future.exception() is not None
            await owner._clinical_hardware_once()
            assert len(handled) == 2 and owner._clinical_cleanup_task is task
            assert not api.state.lifecycle.admits_users()
        finally:
            monkeypatch.setattr(os, "write", write)
            # Advance only this test's retry deadline; the previous real due
            # and same-task assertion prove the backoff.
            owner._clinical_cleanup_retry_after = 0
            await owner._clinical_hardware_once()
        assert len(handled) == 3 and handled[0] == handled[2]
        await eventually(api.state.lifecycle.admits_users)
        tty.receive()
        assert owner.lighting_output is not old and old.diagnostics()["closed"]
        assert owner._lighting_fault is None and owner._lighting_fault_future is None
        assert owner._clinical_cleanup_task is None
        current = owner._lighting_diagnostics()
        assert current["wire_targets_known"] == 18 and not current["firmware_acknowledged"]
        assert not any(tty.state.values()) and not capture.active
        assert not owner.application._active_audio


@pytest.mark.asyncio
async def test_closed_capture_pointer_is_not_a_released_native_owner(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, _):
        await eventually(api.state.lifecycle.admits_users)
        capture = owner.audio_input
        original = capture._stream
        worker = owner._headless_audio_task
        # The real native capture stop clears this pointer before calling
        # blocking driver abort/close. Keep the exact pending stop receipt.
        pending = asyncio.create_task(asyncio.Event().wait())
        try:
            owner._audio_bound = False
            owner._headless_audio_task = None
            capture._stream = None
            owner._capture_stop_task = pending
            assert not owner._clinical_host_role_released("audio")
            assert not api.state.lifecycle.admits_users()
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            owner._capture_stop_task = None
            owner._audio_bound = True
            owner._headless_audio_task = worker
            capture._stream = original


@pytest.mark.asyncio
async def test_failed_light_terminal_cannot_retry_replaced_same_id_visit(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, _):
        await eventually(api.state.lifecycle.admits_users)
        old = owner.lighting_output
        app = owner.application
        sid = owner.active_session_id
        states = app.canonical_runtime.sessions
        before = states.get(sid)
        calls = []
        real_handle = owner._handle_lighting_fault
        async def fail_once(*scope):
            calls.append(scope)
            if len(calls) == 1:
                raise RuntimeError("synthetic old cleanup failure")
            return await real_handle(*scope)
        monkeypatch.setattr(owner, "_handle_lighting_fault", fail_once)
        owner._on_lighting_fault(old, {})
        await eventually(lambda: owner._lighting_fault_future.done())
        changed = app.canonical_runtime._new_state(sid, None)
        states[sid] = changed
        try:
            await owner._clinical_hardware_once()
            assert len(calls) == 1  # same stable ID is not the same owner
            assert states[sid] is changed and owner.lighting_output is old
            assert owner._lighting_fault is not None and not api.state.lifecycle.admits_users()
            assert owner._clinical_cleanup_failures == 1
        finally:
            if before is None:
                states.pop(sid, None)
            else:
                states[sid] = before
            owner._clinical_cleanup_retry_after = 0
            await owner._clinical_hardware_once()
        assert len(calls) == 2 and calls[0] == calls[1]
        await eventually(api.state.lifecycle.admits_users)


@pytest.mark.asyncio
async def test_late_old_cleanup_failure_gets_backoff_once(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, _):
        await eventually(api.state.lifecycle.admits_users)
        release = asyncio.Event()
        entered = asyncio.Event()
        old = owner.lighting_output
        real = owner._handle_lighting_fault
        calls = []
        async def cleanup(*scope):
            calls.append(scope)
            if len(calls) == 1:
                raise RuntimeError("synthetic initial error")
            if len(calls) == 2:
                entered.set()
                await release.wait()
                raise RuntimeError("synthetic delayed retry error")
            return await real(*scope)
        monkeypatch.setattr(owner, "_handle_lighting_fault", cleanup)
        owner._on_lighting_fault(old, {})
        await eventually(lambda: owner._lighting_fault_future.done())
        try:
            await owner._clinical_hardware_once()
            assert entered.is_set() and len(calls)==2
            task = owner._clinical_cleanup_task
            assert not task.done() and owner._clinical_cleanup_failures==0
            release.set()
            await eventually(task.done)
            await owner._clinical_hardware_once()
            deadline = owner._clinical_cleanup_retry_after
            assert owner._clinical_cleanup_failures==1 and 0 < deadline-time.monotonic() <= 5.
            await owner._clinical_hardware_once()
            assert owner._clinical_cleanup_task is task and len(calls)==2
            assert owner._clinical_cleanup_retry_after == deadline
            assert not api.state.lifecycle.admits_users()
        finally:
            release.set()
            owner._clinical_cleanup_retry_after=0
            await owner._clinical_hardware_once()
        assert len(calls)==3
        await eventually(api.state.lifecycle.admits_users)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
async def test_absent_lighting_attach_only_after_sole_writer_and_fd_retired(protocol, rig, ports, monkeypatch):
    rig.settings = replace(rig.settings, lighting_digit_mode=protocol)
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        old, serial = owner.lighting_output, owner.lighting_serial
        old.set_elements(tuple(LightingCommand(channel,1) for channel in (8,9,10,11)))
        await asyncio.to_thread(old.flush)
        tty.receive()
        calls = []
        def attach(*, best_effort, only_ids):
            status = old.diagnostics()
            assert serial.transport.fd is None
            assert status["closed"] and not status["in_flight"] and not status["pending_batches"]
            calls.append(tuple(only_ids))
            return {"attached":only_ids}
        monkeypatch.setattr(runtime_env,"attach_wsl_usb",attach)
        monkeypatch.setenv("WSL_DISTRO_NAME","Synthetic")
        parent, link = rig.parents["lighting"], rig.links["lighting"]
        original_target = os.readlink(link)
        (parent/"idProduct").rename(parent/"gone")
        link.unlink()
        missing = [role for role in owner._usb.roles if owner._usb.inspect(role) is None]
        assert "lighting" in missing
        assert serial.transport.fd is not None
        owner._observe_clinical_host_attach(missing)
        assert not calls and owner._usb_attach_task is None
        native_write, fd = os.write, serial.transport.fd
        def fail(fd_value, payload):
            if fd_value==fd:
                raise TimeoutError("synthetic disconnected CDC")
            return native_write(fd_value,payload)
        monkeypatch.setattr(os,"write",fail)
        try:
            await owner._clinical_hardware_once()
            assert serial.transport.fd is None and old.diagnostics()["closed"]
            assert not api.state.lifecycle.admits_users()
            await owner._usb_attach_task
            assert calls == [(rig.usb.roles["lighting"],)]
            assert owner.lighting_output is old
        finally:
            monkeypatch.setattr(os,"write",native_write)
            (parent/"gone").rename(parent/"idProduct")
            (parent/"devnum").write_text("65")
            link.symlink_to(original_target)
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        tty.receive()
        assert owner.lighting_output is not old and not any(tty.state.values())
        assert owner._lighting_diagnostics()["wire_targets_known"] == 18
        assert not owner._lighting_diagnostics()["firmware_acknowledged"]


@pytest.mark.asyncio
async def test_waiting_native_stop_cannot_retry_new_same_id_visit(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, monitor=False) as (api, owner, _):
        await eventually(api.state.lifecycle.admits_users)
        old = owner.lighting_output
        app = owner.application
        sid = owner.active_session_id
        states = app.canonical_runtime.sessions
        before = states.get(sid)
        real = owner._handle_lighting_fault
        calls = []
        async def fail_once(*scope):
            calls.append(scope)
            if len(calls)==1:
                raise RuntimeError("synthetic previous owner")
            return await real(*scope)
        monkeypatch.setattr(owner,"_handle_lighting_fault",fail_once)
        owner._on_lighting_fault(old,{})
        await eventually(lambda:owner._lighting_fault_future.done())
        release=asyncio.Event()
        owner._lighting_device_stop_task=asyncio.create_task(release.wait())
        try:
            await owner._clinical_hardware_once()
            pending = owner._clinical_cleanup_task
            assert pending is not None and not pending.done() and len(calls)==1
            changed=app.canonical_runtime._new_state(sid,None)
            states[sid]=changed
            release.set()
            await eventually(pending.done)
            await owner._clinical_hardware_once()
            assert len(calls)==1 and states[sid] is changed
            assert owner.lighting_output is old and not api.state.lifecycle.admits_users()
            assert owner._clinical_cleanup_failures==1
        finally:
            release.set()
            if before is None:
                states.pop(sid,None)
            else:
                states[sid]=before
            owner._clinical_cleanup_retry_after=0
            await owner._clinical_hardware_once()
        assert len(calls)==2 and calls[0]==calls[1]
        await eventually(api.state.lifecycle.admits_users)
