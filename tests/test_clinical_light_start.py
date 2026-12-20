"""Real PTY writes with a synthetic Clinical hub. No hardware, identity or notifications."""
import asyncio
import fcntl
import os
import select
import termios
import threading
from contextlib import asynccontextmanager

import pytest

from app.foundation import lighting, stand
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_usb import ports, rig


async def eventually(test, timeout=3):
    async with asyncio.timeout(timeout):
        while not test():
            await asyncio.sleep(.01)


@asynccontextmanager
async def physical(rig, monkeypatch, *, late=False, monitor=False):
    """The synthetic USB fixture owns the endpoint. Only its output goes to our PTY."""
    device = NativeTTY()
    rig.audio()
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "clinical")
    parent = rig.parents["lighting"]
    if late:
        (parent / "idProduct").rename(parent / "gone")

    def serial(_path, **kwargs):
        return lighting.SerialLightingAdapter(device.path, **kwargs)

    def check(role, candidate, fd):
        assert role == "lighting" and candidate == rig.usb.require(role)
        assert os.path.samestat(os.fstat(fd), os.fstat(device.slave))

    monkeypatch.setattr(rig.usb, "check_fd", check)
    monkeypatch.setattr(stand, "SerialLightingAdapter", serial)
    monkeypatch.setattr(stand, "PhysicalLightingOutput", lighting.PhysicalLightingOutput)
    api = stand.create_stand_app(rig.settings)
    owner = api.state.stand
    owner.background_scheduler = monitor

    async def warmup():
        return {"ok": True, "e2e": {"ok": True}}

    owner.application.runtime_manager.warmup = warmup
    try:
        async with api.router.lifespan_context(api):
            await eventually(lambda: api.state.lifecycle.snapshot()["state"] == "READY")
            if late:
                assert not api.state.lifecycle.admits_users()
                (parent / "gone").rename(parent / "idProduct")
            yield api, owner, device
    finally:
        device.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
async def test_no_admission_on_sixteen_of_eighteen_lines(rig, ports, monkeypatch, late):
    block, release = threading.Event(), threading.Event()
    real_write = os.write
    dark = []

    def slow_line(fd, data):
        wire = bytes(data)
        if wire.endswith(b",0,0\n"):
            if len(dark) == 16:
                block.set()
                assert release.wait(4)
            dark.append(wire)
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", slow_line)
    async with physical(rig, monkeypatch, late=late) as (api, owner, device):
        attempt = asyncio.create_task(owner._clinical_hardware_once()) if late else None
        try:
            await eventually(block.is_set)
            assert owner.lighting_serial.diagnostics()["sent_commands"] == 16
            assert owner._lighting_diagnostics()["written_batches"] == 0
            assert not owner.physical_hardware_ready()
            assert not api.state.lifecycle.admits_users()
            assert owner.health_snapshot()["lighting"]["status"] == "unavailable"
            assert (await owner.inject_physical({"type": "SpaceReleased"}))["reason"] == "runtime_unavailable"
        finally:
            release.set()
            if attempt:
                await attempt
        await eventually(owner.physical_hardware_ready)
        assert api.state.lifecycle.admits_users()
        device.receive()
        assert sorted(int(line.split(b",")[0]) for line in device.lines) == list(range(18))
        assert not any(device.state.values())
        assert not owner._lighting_diagnostics()["firmware_acknowledged"]


@pytest.mark.asyncio
async def test_no_admission_while_all_lines_are_queued_in_kernel(rig, ports, monkeypatch):
    real_ioctl = fcntl.ioctl
    hold, queried = threading.Event(), threading.Event()
    hold.set()

    def buffered(fd, operation, buf, *args):
        if operation == termios.TIOCOUTQ and hold.is_set():
            queried.set()
            buf[0] = 16
            return 0
        return real_ioctl(fd, operation, buf, *args)

    monkeypatch.setattr(fcntl, "ioctl", buffered)
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        # Inject after application startup. The test waits on the last line,
        # not the speed of loading the synthetic content manifest.
        attempt = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await eventually(lambda: owner.lighting_serial is not None
                             and owner.lighting_serial.diagnostics()["sent_commands"] == 18)
            assert not api.state.lifecycle.admits_users()
            assert not owner.physical_hardware_ready()
            await eventually(queried.is_set)
        finally:
            hold.clear()
            await attempt
        await eventually(api.state.lifecycle.admits_users)
        assert not owner._lighting_diagnostics()["firmware_acknowledged"]


async def ready_status(api, check=None):
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test",
                                 headers={"x-stand-token": api.state.stand.settings.stand_access_token}) as client:
        ready = await client.get("/ready")
        health = await client.get("/stand/health")
        assert health.status_code == 200
        if check:
            op = await client.get("/stand/operator")
            assert op.status_code == 200
            assert op.json()["health"]["lighting_check"] == check
            assert "synthetic failure" not in op.text
        assert ready.status_code == 503 and not ready.json()["physical_hardware_ready"]
        assert not ready.json()["software_runtime_usable"]
        assert health.json()["status"] == "degraded" and not health.json()["phone_connected"]
        assert (await client.post("/stand/button", json={"button_id": 6})).status_code == 503
        assert (await client.post("/stand/handset", json={"state": "up"})).status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "queue", "ioctl"])
async def test_late_light_failure_stays_degraded_until_healthy_replacement(rig, ports, monkeypatch, failure):
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        failed = threading.Event()
        writes = []
        native_write = os.write
        native_ioctl = fcntl.ioctl

        def stall(fd, data):
            line = bytes(data)
            if line.endswith(b",0,0\n"):
                writes.append(line)
                if failure == "timeout" and len(writes) >= 17:
                    failed.set()
                    raise TimeoutError("synthetic failure")
            return native_write(fd, data)

        def keep_in_queue(fd, operation, buf, *args):
            if operation == termios.TIOCOUTQ:
                failed.set()
                if failure == "ioctl":
                    raise OSError("synthetic unreadable queue")
                buf[0] = 1
                return 0
            return native_ioctl(fd, operation, buf, *args)

        with monkeypatch.context() as patch:
            patch.setattr(os, "write", stall)
            patch.setattr(fcntl, "ioctl", keep_in_queue)
            await asyncio.wait_for(owner._clinical_hardware_once(), 3.)
            assert failed.is_set()
            assert not api.state.lifecycle.admits_users()
            await ready_status(api, "transport" if failure == "ioctl" else "write_timeout")
            old = owner.lighting_output
            failed_count = len(ports.opens)
            await asyncio.wait_for(owner._clinical_hardware_once(), 4.)
            assert owner.lighting_output is not old and old.diagnostics()["closed"]
            assert not owner.physical_hardware_ready()
            assert len(ports.opens) == failed_count and not ports.opens[-1].active
            assert owner._lighting_diagnostics()["dark_recovery_attempts"] == 1
            assert not owner._lighting_diagnostics()["firmware_acknowledged"]
            assert all(b",0,0\n" in line for line in writes)
        await owner._clinical_hardware_once()
        await eventually(lambda: owner._headless_audio_status["state"] == "active")
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        assert owner.physical_hardware_ready()
        current = owner.application.canonical_runtime.sessions.get(owner.active_session_id)
        assert current is None or current.mode == "idle"
        assert not owner.application._active_audio


@pytest.mark.asyncio
async def test_failure_before_lifespan_does_not_kill_operator_panel(rig, ports, monkeypatch):
    real = stand.create_stand_app
    write = os.write
    once = threading.Event()

    def dead_light(fd, data):
        if bytes(data).endswith(b",0,0\n") and not once.is_set():
            once.set()
            raise TimeoutError("synthetic boot timeout")
        return write(fd, data)

    def before_loop(*args, **kw):
        api = real(*args, **kw)
        device = api.state.stand.lighting_output
        assert once.wait(1)
        with pytest.raises(ConnectionError):
            device.flush()
        assert api.state.stand._lighting_fault
        return api

    monkeypatch.setattr(os, "write", dead_light)
    monkeypatch.setattr(stand, "create_stand_app", before_loop)
    async with physical(rig, monkeypatch) as (api, owner, device):
        await ready_status(api)
        assert owner.active_session_id not in owner.application.canonical_runtime.sessions
        await owner._clinical_hardware_once()
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        assert owner.physical_hardware_ready() and not owner.application._active_audio


@pytest.mark.asyncio
async def test_no_usable_interval_between_rebind_and_down_handset_cleanup(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch) as (api, owner, device):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "ButtonPressed", "button_id": 6})
        assert owner.application.canonical_runtime.sessions[owner.active_session_id].handset == "down"
        owner._on_lighting_fault(owner.lighting_output, {})
        await eventually(lambda: owner._lighting_fault_future.done())
        await ready_status(api)
        app = owner.application
        receive = app.receive_async
        entered, release = asyncio.Event(), asyncio.Event()

        async def intercept(event, *args, **kwargs):
            if event.event_type == "SessionReset":
                entered.set()
                await release.wait()
            return await receive(event, *args, **kwargs)

        monkeypatch.setattr(app, "receive_async", intercept)
        restore = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert owner._lighting_diagnostics()["written_batches"] >= 1
            assert not api.state.lifecycle.admits_users()
            await ready_status(api)
            assert (await owner.inject_physical({"type": "SpaceReleased"}))["reason"] == "runtime_unavailable"
        finally:
            release.set()
            await restore
        await eventually(api.state.lifecycle.admits_users)
        assert not app._active_audio


@pytest.mark.asyncio
async def test_recovery_reset_must_drain_its_own_dark_frame(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch) as (api, owner, device):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "ButtonPressed", "button_id": 6})
        owner._on_lighting_fault(owner.lighting_output, {})
        await eventually(lambda: owner._lighting_fault_future.done())
        began, release = threading.Event(), threading.Event()
        syscall = os.write
        dark = []

        old = owner.lighting_output

        def block_final_frame(fd, data):
            if owner.lighting_output is not old and bytes(data).endswith(b",0,0\n"):
                dark.append(bytes(data))
                if len(dark) == 35:
                    began.set()
                    assert release.wait(4)
            return syscall(fd, data)

        monkeypatch.setattr(os, "write", block_final_frame)
        restore = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await eventually(began.is_set)
            await eventually(lambda: owner.active_session_id not in owner.application.canonical_runtime.sessions
                             or owner.application.canonical_runtime.sessions[owner.active_session_id].mode == "idle")
            assert owner._lighting_diagnostics()["sent_commands"] == 34
            assert not owner.physical_hardware_ready()
            await ready_status(api, "checking")
        finally:
            release.set()
            await restore
        await eventually(api.state.lifecycle.admits_users)
        assert len(dark) == 36 and not owner.application._active_audio


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [False, True], ids=["no-bytes", "two-bytes"])
async def test_native_line_boundary_survives_failed_owner_and_recovery(rig, ports, monkeypatch, delivered):
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        write = os.write
        prefix = []

        failed_owner = None

        def corrupt(fd, data):
            if (failed_owner is None or owner.lighting_output is failed_owner) and os.path.samestat(
                    os.fstat(fd), os.fstat(device.slave)):
                if not prefix:
                    # A failed write can leave either a prefix at the peer or
                    # no bytes at all. An accepted write alone does not prove
                    # peer delivery before the failed owner flushes its TTY.
                    prefix.append(bytes(data)[:2] if delivered else b"")
                    if delivered:
                        count = write(fd, prefix[0])
                        assert select.select([device.master], [], [], 1)[0]
                        device.receive()
                        return count
                raise TimeoutError("synthetic prefix")
            return write(fd, data)

        with monkeypatch.context() as patch:
            patch.setattr(os, "write", corrupt)
            await owner._clinical_hardware_once()
            assert owner._lighting_diagnostics()["framing_recovery_pending"]
            assert not api.state.lifecycle.admits_users()
            device.receive()
            assert prefix == ([b"0,"] if delivered else [b""])
            assert not device.lines and device.buffer == prefix[0]
            failed_owner = owner.lighting_output
            await owner._clinical_hardware_once()
        await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        def received_reset():
            device.receive()
            return len(device.lines) >= 19

        await eventually(received_reset)
        assert device.lines[0] == prefix[0]
        assert sorted(int(line.split(b",")[0]) for line in device.lines[1:]) == list(range(18))
        assert not device.buffer and not any(device.state.values())


def test_failed_serial_configuration_releases_the_verified_fd(monkeypatch):
    from app.foundation.hardware import PosixSerialTransport

    device = NativeTTY()
    accepted = []
    transport = PosixSerialTransport(device.path)
    transport.verify_fd = accepted.append
    try:
        def unavailable(*args, **kwargs):
            raise OSError("device just left")

        monkeypatch.setattr(termios, "tcflush", unavailable)
        with pytest.raises(OSError):
            transport.open()
        assert accepted and transport.fd is None
        with pytest.raises(OSError):
            os.fstat(accepted[0])
    finally:
        transport.close()
        device.close()


def test_unverified_endpoint_is_closed_without_tty_commands(monkeypatch):
    from app.foundation.hardware import PosixSerialTransport

    device = NativeTTY()
    touched = []
    transport = PosixSerialTransport(device.path)

    def deny(fd):
        raise OSError("not the selected endpoint")

    transport.verify_fd = deny
    try:
        monkeypatch.setattr(termios, "tcflush", lambda *args: touched.append("flush"))
        with pytest.raises(OSError, match="selected endpoint"):
            transport.open()
        assert transport.fd is None and touched == []
    finally:
        device.close()


@pytest.mark.asyncio
async def test_monitored_late_device_recovers_without_manual_admission(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, late=True, monitor=True) as (api, owner, device):
        assert owner._hotplug_task and not owner._hotplug_task.done()
        await eventually(api.state.lifecycle.admits_users, timeout=12)
        assert owner._lighting_diagnostics()["written_batches"] == 1
        assert owner._lighting_diagnostics()["sent_commands"] == 18
        assert owner.health_snapshot()["lighting"]["status"] == "available"
        assert not owner.application._active_audio
        assert not owner.operator.snapshot()["alerts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase,expected", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Позови взрослого", "help_requested"),
    ("Мне страшно", "ambiguous_distress"),
])
async def test_lighting_rebind_does_not_acknowledge_a_visit(rig, ports, monkeypatch, phrase, expected):
    import time
    from app.foundation.domain import Event

    async with physical(rig, monkeypatch) as (api, owner, device):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "SpaceReleased"})
        sid = owner.active_session_id
        app = owner.application
        await app.receive_async(Event("SpeechReceived", sid, 1, time.time(), "fixture", {}, "alert"), phrase)
        key = "non_critical_alert" if expected == "ambiguous_distress" else "alert"
        before = owner.operator.snapshot()[key]
        assert before and before["kind"] == expected
        owner._on_lighting_fault(owner.lighting_output, {})
        await eventually(lambda: owner._lighting_fault_future.done())
        for _ in range(2):
            await owner._clinical_hardware_once()
        await eventually(api.state.lifecycle.admits_users)
        current = app.canonical_runtime.sessions[sid]
        assert current.handset == "up" and current.mode == "safety_stop"
        assert owner.operator.snapshot()[key] == before and not before["adult_acknowledged"]
        assert not app._active_audio
        await owner.inject_physical({"type": "SpacePressed"})
        assert owner.operator.snapshot()[key] is None
        assert not owner.operator.snapshot()["alerts"]


@pytest.mark.asyncio
async def test_superseded_blackout_cannot_release_a_newer_frame(rig, ports, monkeypatch):
    stalled, released = threading.Event(), threading.Event()
    first_check = threading.Event()
    actual = fcntl.ioctl

    def queue(fd, op, buf, *args):
        if op == termios.TIOCOUTQ and not first_check.is_set():
            first_check.set()
            assert released.wait(4)
        elif op == termios.TIOCOUTQ and not stalled.is_set():
            stalled.set()
            assert finished.wait(4)
        return actual(fd, op, buf, *args)

    finished = threading.Event()
    monkeypatch.setattr(fcntl, "ioctl", queue)
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        restore = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await eventually(first_check.is_set)
            owner.lighting_output.clear_all()
            released.set()
            await eventually(stalled.is_set)
            assert owner._lighting_diagnostics()["dropped_batches"] == 1
            assert not api.state.lifecycle.admits_users()
        finally:
            released.set()
            finished.set()
            await restore
        await eventually(api.state.lifecycle.admits_users)
        assert owner._lighting_diagnostics()["written_batches"] == 1
        with monkeypatch.context() as patch:
            calls = []
            patch.setattr(fcntl, "ioctl", lambda *args: calls.append(args[1]))
            owner.lighting_output.set_element(3, 1)
            owner.lighting_output.clear_all()
            await asyncio.to_thread(owner.lighting_output.flush)
            assert termios.TIOCOUTQ not in calls


@pytest.mark.asyncio
async def test_revoked_initial_frame_without_successor_is_retried_by_monitor(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        blocked, resumed = threading.Event(), threading.Event()
        actual = os.write

        def attempt(fd, data):
            if bytes(data).endswith(b",0,0\n") and not blocked.is_set():
                blocked.set()
                assert resumed.wait(4)
            return actual(fd, data)

        monkeypatch.setattr(os, "write", attempt)
        recovery = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await eventually(blocked.is_set)
            out = owner.lighting_output
            out.invalidate_pending()
        finally:
            resumed.set()
            await recovery
        assert not api.state.lifecycle.admits_users()
        assert out.diagnostics()["dropped_batches"] == 1
        await owner._clinical_hardware_once()
        assert owner.lighting_output is out and api.state.lifecycle.admits_users()
        assert out.diagnostics()["written_batches"] == 1
        assert not any(out.snapshot().values())
