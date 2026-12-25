"""One actual full18 initial native host drain, not a gratuitous duplicate."""
from dataclasses import replace
import os
import pytest
from app.foundation import stand
from test_bench_restart_admission import BootReader
from test_clinical_light_start import physical, eventually
from test_clinical_usb import rig, ports

@pytest.mark.parametrize('digit_mode',['legacy','fill_color'])
@pytest.mark.asyncio
async def test_initial_current_light_receipt_does_not_send_second_stalled_frame(rig,ports,monkeypatch,digit_mode):
    rig.settings=replace(rig.settings,lighting_digit_mode=digit_mode)
    monkeypatch.setenv('MISHKA_BENCH_RESTART_ADMISSION_REQUIRED','1')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',BootReader)
    monkeypatch.setattr(BootReader,'down',True);monkeypatch.setattr(BootReader,'verified',True)
    monkeypatch.setattr(BootReader,'wait',None);monkeypatch.setattr(BootReader,'sample_count',0)
    writes=[]; limited=True; real_write=os.write
    def write(fd,data):
        wire=bytes(data)
        if wire.endswith(b',0,0\n'):
            if limited and len(writes)>=18:raise TimeoutError('synthetic CDC accepts initial frame only')
            writes.append(wire)
        return real_write(fd,data)
    monkeypatch.setattr(os,'write',write)
    async with physical(rig,monkeypatch) as (api,owner,tty):
        try:
            await eventually(lambda:not owner._lighting_diagnostics()['initial_dark_pending'])
            assert len(writes)==18
            await owner._clinical_hardware_once()
            assert api.state.lifecycle.admits_users()
            assert len(writes)==18 and owner._lighting_fault_generation==0
            assert owner._bench_admission_status()['dark_host_written']
            # Same admitted light output with a genuinely replaced capture
            # generation requires a new actual full18 receipt; never reuse.
            limited=False
            owner._capture_generation+=1
            assert not api.state.lifecycle.admits_users()
            await owner._clinical_hardware_once()
            assert api.state.lifecycle.admits_users() and len(writes)==36
        finally:limited=False
