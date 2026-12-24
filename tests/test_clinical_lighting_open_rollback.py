"""Failed light-owner construction must not orphan the native descriptor."""
import threading

import pytest

from app.foundation import lighting, stand
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_light_start import eventually, physical
from test_clinical_usb import ports, rig


def test_native_rx_start_failure_rolls_back_open_descriptor(monkeypatch):
    device = NativeTTY()
    adapter = lighting.SerialLightingAdapter(device.path)
    thread_start = threading.Thread.start
    failed = False

    def start(thread):
        nonlocal failed
        if thread.name == "mishka-lighting-rx-drain" and not failed:
            failed = True
            raise RuntimeError("synthetic OS thread exhaustion")
        return thread_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    try:
        with pytest.raises(RuntimeError, match="synthetic OS thread exhaustion"):
            adapter.open()
        assert failed
        assert not adapter.is_ready()
        assert adapter.transport.fd is None
        # A later retry is genuinely a fresh native owner, not a false ready bit.
        adapter.open()
        assert adapter.is_ready()
        assert adapter.transport.fd is not None
        assert adapter._drain_thread.is_alive()
    finally:
        if adapter._drain_thread is not None and adapter._drain_thread.ident is None:
            adapter._drain_thread = None
        adapter.close()
        device.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("during_boot", [True, False])
async def test_failed_output_factory_closes_serial_then_recovers(rig, ports, monkeypatch, during_boot):
    adapters = []
    output_factory = lighting.PhysicalLightingOutput
    real_init = output_factory.__init__

    def init(self, serial, **kwargs):
        adapters.append(serial)
        if len(adapters) == 1:
            assert serial.is_ready() and serial.transport.fd is not None
            raise RuntimeError("synthetic owner construction failure")
        return real_init(self, serial, **kwargs)

    monkeypatch.setattr(output_factory, "__init__", init)
    try:
        async with physical(rig, monkeypatch, late=not during_boot) as (api, owner, device):
            if not during_boot:
                await owner._clinical_hardware_once()
            assert len(adapters) == 1
            first = adapters[0]
            assert not first.is_ready()
            assert first.transport.fd is None
            assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
            await owner._clinical_hardware_once()
            assert len(adapters) == 2 and adapters[-1].is_ready()
            assert owner.lighting_serial is adapters[-1]
            assert first.transport.fd is None
            await eventually(api.state.lifecycle.admits_users)
            assert not owner.application._active_audio
    finally:
        for adapter in adapters:
            adapter.close()


@pytest.mark.asyncio
async def test_failed_standby_after_output_creation_preserves_writer_owner(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, late=True) as (api, owner, device):
        led = owner.application.led
        reset = led.reset_to_standby
        failed = False

        def fail_once(*args, **kwargs):
            nonlocal failed
            result = reset(*args, **kwargs)
            if not failed:
                failed = True
                # The replacement has already submitted real native PTY writes.
                raise RuntimeError("synthetic late standby failure")
            return result

        monkeypatch.setattr(led, "reset_to_standby", fail_once)
        await owner._clinical_hardware_once()
        first = owner.lighting_output
        serial = first.adapter
        assert failed
        assert owner.lighting_serial is serial
        assert owner._lighting_fault is not None
        assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
        await owner._clinical_hardware_once()
        assert owner.lighting_output is not first
        assert owner.lighting_serial is not serial
        assert serial.transport.fd is None
        assert not serial.is_ready() and first.diagnostics()["closed"]
        await eventually(api.state.lifecycle.admits_users)
        assert not owner.application._active_audio
