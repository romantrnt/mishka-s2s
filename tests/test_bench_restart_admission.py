"""Garage-only opt-in admission fence, actual PTY light and HID ioctl seam."""
import asyncio
from dataclasses import replace
import fcntl
import os
import threading
import time

import pytest
from app.foundation import stand
from app.foundation.input_adapters import KeyboardHIDInputAdapter, HookObservation, NormalizedInputEvent
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_light_start import physical, eventually, ready_status
from test_clinical_missing_hangup import SyncedReader
from test_clinical_usb import rig, ports

class BootReader(SyncedReader):
    sample_count=0
    wait=None
    def observe_admission_on_hook(self):
        type(self).sample_count+=1
        if self.wait is not None:
            self.wait[0].set()
            assert self.wait[1].wait(4)
        return HookObservation("onhook" if self.down and self.opened and self.verified else "not_onhook",
                               time.monotonic() if self.down and self.opened and self.verified else None, True)

@pytest.mark.parametrize('digit_mode',['legacy','fill_color'])
@pytest.mark.asyncio
async def test_boot_stays_closed_off_hook_and_actual_new_owner_requires_dark(rig,ports,monkeypatch,digit_mode):
    rig.settings=replace(rig.settings,lighting_digit_mode=digit_mode)
    monkeypatch.setenv('MISHKA_BENCH_RESTART_ADMISSION_REQUIRED','1')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',BootReader)
    monkeypatch.setattr(BootReader,'down',False);monkeypatch.setattr(BootReader,'verified',True)
    monkeypatch.setattr(BootReader,'sample_count',0);monkeypatch.setattr(BootReader,'wait',None)
    async with physical(rig,monkeypatch) as (api,owner,tty):
        await eventually(lambda: not owner._lighting_diagnostics()['initial_dark_pending'])
        assert not api.state.lifecycle.admits_users()
        await owner._clinical_hardware_once()
        assert BootReader.sample_count==1 and not owner._bench_admission_permitted()
        await ready_status(api)
        # Never queue an unadmitted physical lift for later replay.
        gen=owner._hid_generation
        owner._on_physical_input(NormalizedInputEvent('SpaceReleased',{},'hid',time.time()),gen)
        assert owner._physical_pending_count==0
        assert not owner.application.canonical_runtime.sessions
        owner.input_adapter.down=True
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users()
        status=owner.health_snapshot()['bench_restart_admission']
        assert status['required'] and status['open'] and status['dark_host_written']
        assert status['hid_generation']==gen and status['firmware_acknowledged'] is False
        assert status['hook_sample_mono_us']>0
        assert not owner.application.canonical_runtime.sessions
        tty.receive();assert not any(tty.state.values())
        assert len(tty.lines)==18  # exact freshly drained initial current lighting owner
        # New audio owner invalidates the startup receipt even if light fd survives.
        owner._capture_generation+=1
        assert not api.state.lifecycle.admits_users()
        assert not owner.health_snapshot()['bench_restart_admission']['open']
        before=owner._lighting_diagnostics()['written_batches']
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users()
        assert owner._lighting_diagnostics()['written_batches']>before
        assert owner._bench_dark_current()
        assert not owner.application.canonical_runtime.sessions
        # A real newly admitted physical callback now crosses the normal path.
        owner._on_physical_input(NormalizedInputEvent('SpaceReleased',{},'hid',time.time()),gen)
        await eventually(lambda: owner.active_session_id in owner.application.canonical_runtime.sessions)
        assert owner.application.canonical_runtime.sessions[owner.active_session_id].handset=='up'

@pytest.mark.asyncio
async def test_timed_out_current_hook_probe_blocks_new_owner_and_never_uses_stale_result(rig,ports,monkeypatch):
    monkeypatch.setenv('MISHKA_BENCH_RESTART_ADMISSION_REQUIRED','1')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',BootReader)
    monkeypatch.setattr(BootReader,'down',True);monkeypatch.setattr(BootReader,'verified',True)
    monkeypatch.setattr(BootReader,'sample_count',0)
    waiting,released=threading.Event(),threading.Event()
    monkeypatch.setattr(BootReader,'wait',(waiting,released))
    async with physical(rig,monkeypatch) as (api,owner,tty):
        try:
            await owner._clinical_hardware_once()
            assert waiting.is_set() and not owner._bench_hook_released()
            assert not owner._clinical_host_role_released('hid')
            original=owner.input_adapter;gen=owner._hid_generation
            owner._on_physical_input(NormalizedInputEvent('SpaceReleased',{},'hid',time.time()),gen)
            await owner._clinical_hardware_once()
            assert BootReader.sample_count==1 and owner.input_adapter is original
            assert not api.state.lifecycle.admits_users()
            original.down=False
        finally:
            released.set()
            if owner._bench_hook_task is not None:
                await asyncio.wait_for(asyncio.shield(owner._bench_hook_task),2)
        assert owner._bench_hook_released()
        monkeypatch.setattr(BootReader,'wait',None)
        await owner._clinical_hardware_once()
        assert not api.state.lifecycle.admits_users() and BootReader.sample_count==2
        assert not owner.application.canonical_runtime.sessions

@pytest.mark.parametrize('mode,expected',[('stable','onhook'),('repeat','onhook'),('up','not_onhook'),('changed','stale'),('button','not_onhook')])
def test_actual_verified_duplicate_hid_ioctl_after_later_real_placement(mode,expected,monkeypatch):
    tty=NativeTTY(); reader=KeyboardHIDInputAdapter(tty.path,lambda e:pytest.fail('semantic edge from probe'))
    until=threading.Event(); thread=threading.Thread(target=until.wait,daemon=True);thread.start()
    reader._fd=tty.slave;reader._thread=thread;reader._ready=True;reader._closed=False
    reader._initial_level_sync={'status':'synced','space_pressed':False}
    reader._pressed={reader.KEY_SPACE};reader._last_edge[reader.KEY_SPACE]=time.monotonic()
    # Old missed-hangup proof intentionally rejects the later placement.
    assert not reader.confirmed_on_hook()
    checked=[];samples=[];real_ioctl=fcntl.ioctl
    def verify(fd):
        assert fd!=tty.slave and os.path.samestat(os.fstat(fd),os.fstat(tty.slave))
        checked.append(fd)
    reader.verify_fd=verify
    def ioctl(fd,request,buf,*args):
        if request!=reader._ev_iocgkey()[0]:return real_ioctl(fd,request,buf,*args)
        samples.append(fd)
        if mode!='up':buf[reader.KEY_SPACE//8]|=1<<(reader.KEY_SPACE%8)
        if mode=='button':buf[0]|=1<<2
        if mode=='changed':reader._reader_stats['raw_releases']+=1
        if mode=='repeat':reader.feed_key(reader.KEY_SPACE,2)
        return 0
    monkeypatch.setattr(fcntl,'ioctl',ioctl)
    try:
        result=reader.observe_admission_on_hook()
        assert result.status==expected and result.fd_closed
        assert (result.observed_monotonic is not None)==(expected=='onhook')
        assert len(samples)==(2 if mode in {'stable','repeat'} else 1)
        assert len(checked)==len(samples)*2
        with pytest.raises(OSError):os.fstat(samples[0])
    finally:until.set();thread.join();tty.close()
