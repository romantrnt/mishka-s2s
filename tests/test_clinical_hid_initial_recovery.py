"""Initial level sync failure is a rebind, not an accepted reader or a fake lift."""
import pytest
from app.foundation import stand
from test_clinical_usb import Port, ports, rig
from test_clinical_light_start import physical

@pytest.mark.asyncio
@pytest.mark.parametrize("failed_sync_count",[1,3])
@pytest.mark.parametrize("old_capture_running",[False,True])
async def test_transient_initial_level_failure_reopens_reader_and_recovers_without_usb_replug(
        rig, ports, monkeypatch,old_capture_running,failed_sync_count):
    readers=[]
    class HID(Port):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            self.unverified=len(readers)<failed_sync_count
            readers.append(self)
        def diagnostics(self):
            value=super().diagnostics()
            if self.unverified:
                value.update(physical_ready=False, semantic_input_accepted=False,
                    initial_level_sync={"status":"unavailable","error_code":"initial_level_unavailable"})
            return value
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",HID)
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,_):
        assert len(readers)==1 and readers[0].is_ready()
        assert owner._hid_status["state"]=="initial_level_unavailable"
        # No capture is started before the first verified level baseline.
        assert owner._headless_audio_status["state"]!="active"
        if old_capture_running:
            # Exercise the rebind guard independently of the new startup
            # prevention: simulate a capture already started under old code.
            owner._start_headless_audio_capture()
            assert owner._headless_audio_status["state"]=="active"
        assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
        app=owner.application
        epoch=owner._hid_generation
        assert not app._active_audio
        # The device itself remains present; only the initial level ioctl was
        # temporarily unavailable. The five-second owner must re-open it.
        for i in range(failed_sync_count):
            await owner._clinical_hardware_once()
            assert len(readers)==i+2 and all(not r.opened for r in readers[:-1])
            assert readers[-1].opened
            if i+1<failed_sync_count:
                assert owner._hid_status["state"]=="initial_level_unavailable"
                assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
                assert not app._active_audio
        assert owner._hid_generation==epoch+failed_sync_count
        assert owner._hid_status["state"]=="active"
        assert owner.physical_hardware_ready() and api.state.lifecycle.admits_users()
        assert not app._active_audio
        await owner._clinical_hardware_once()
        assert len(readers)==failed_sync_count+1 and owner._hid_generation==epoch+failed_sync_count
