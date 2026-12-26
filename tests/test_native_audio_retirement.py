"""Exact native ownership path; sounddevice 0.5.6 error semantics, no hardware."""
import asyncio
from types import SimpleNamespace
import pytest
from app.foundation import s2s,stand
class DriverError(RuntimeError):pass
class PortAudio:
    """0.5.6 wrapper: stop/abort/close default ignore native status; close
    clears Python ptr even on nonzero native result."""
    def __init__(self,*,close_fail=False,drain_fail=False):
        self.close_fail=close_fail;self.drain_fail=drain_fail
        self.closed=False;self.active=True;self.native_live=True;self.calls=[]
    def abort(self,ignore_errors=True):
        self.calls.append(('abort',ignore_errors));self.active=False
    def stop(self,ignore_errors=True):
        self.calls.append(('stop',ignore_errors))
        if self.drain_fail:
            if not ignore_errors:raise DriverError('synthetic native stop failed')
        else:self.active=False
    def close(self,ignore_errors=True):
        self.calls.append(('close',ignore_errors));self.closed=True
        if self.close_fail:
            if not ignore_errors:raise DriverError('synthetic native close failed')
        else:self.native_live=False;self.active=False

def pair(capture=None,playback=None,task=None):
    c=capture or s2s.SoundDeviceCaptureController();p=playback or s2s.SoundDevicePlaybackController()
    c.require_frames=True;c.strict_native_retirement=True;p.strict_native_retirement=True
    return SimpleNamespace(audio_input=c,playback=p,_audio_bound=False,
        _headless_audio_task=None,_capture_stop_task=task,_lighting_device_stop_task=None,
        _usb=SimpleNamespace())

def released(x):return stand.HardwareIntegrationStand._clinical_host_role_released(x,'audio')

def test_capture_native_close_error_does_not_authorize_role_attach():
    x=pair();stream=PortAudio(close_fail=True);x.audio_input._stream=stream
    try:x.audio_input.stop()
    except Exception:pass
    assert stream.native_live and stream.closed
    assert not released(x),stream.calls
    old=len(stream.calls)
    try:x.audio_input.stop()
    except Exception:pass
    assert len(stream.calls)==old # native pointer gone: never close again

@pytest.mark.asyncio
async def test_output_native_close_error_does_not_release():
    x=pair();stream=PortAudio(close_fail=True);x.playback._stream=stream
    try:await x.playback.stop()
    except Exception:pass
    assert stream.native_live and stream.closed
    assert not released(x),stream.calls
    old=len(stream.calls)
    try:await x.playback.stop()
    except Exception:pass
    assert len(stream.calls)==old

@pytest.mark.asyncio
async def test_native_drain_error_never_reports_natural_completed():
    x=pair();stream=PortAudio(drain_fail=True);x.playback._stream=stream;x.playback.last_playback_completed=True
    try:await x.playback._close_stream(stream,drain=True)
    except Exception:pass
    assert not x.playback.last_playback_completed,stream.calls
    assert not stream.native_live and released(x)

@pytest.mark.asyncio
async def test_failed_done_capture_task_not_actual_retirement():
    async def fail():raise DriverError('synthetic stop task failed')
    t=asyncio.create_task(fail());await asyncio.gather(t,return_exceptions=True)
    x=pair(task=t);assert not released(x)

@pytest.mark.asyncio
async def test_positive_capture_output_strict_close_released():
    x=pair();c=PortAudio();p=PortAudio()
    x.audio_input._stream=c;x.playback._stream=p
    x.audio_input.stop();await x.playback.stop()
    assert not c.native_live and not p.native_live and released(x)


from test_clinical_usb import rig,ports
from test_clinical_light_start import physical,eventually
from test_bench_restart_admission import BootReader

@pytest.mark.asyncio
async def test_real_native_shaped_idle_capture_terminal_guard_and_no_reopen(rig,ports,monkeypatch):
    import httpx
    monkeypatch.setenv("MISHKA_BENCH_RESTART_ADMISSION_REQUIRED","1")
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",BootReader)
    monkeypatch.setattr(BootReader,"down",True);monkeypatch.setattr(BootReader,"verified",True)
    monkeypatch.setattr(BootReader,"wait",None)
    owner=None
    with pytest.raises(ExceptionGroup,match="Application cleanup was incomplete") as exc:
        async with physical(rig,monkeypatch) as (api,owner,tty):
            await owner._clinical_hardware_once()
            await eventually(owner.physical_hardware_ready)
            old=ports.opens[-1];calls=[]
            def fail_close(ignore_errors=True):
                calls.append(ignore_errors)
                if not ignore_errors:raise DriverError("synthetic native close")
            old.close=fail_close;old.active=False
            opens=len(ports.opens)
            await owner._clinical_hardware_once()
            assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
            assert not owner._clinical_host_role_released("audio")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url="http://test") as client:
                url="/stand/audio-recovery-guard"
                assert (await client.get(url)).status_code==401
                h={"x-stand-token":rig.settings.stand_access_token}
                a=await client.get(url,headers=h);assert a.status_code==200,a.text
                ga=a.json()
                assert ga["phase"]=="terminal_close_unverified" and ga["failed_directions"]==["capture"],ga
                assert ga["terminal_close_uncertain"] and ga["known_unprotected"] and ga["bench_admission_closed"],ga
                assert all(ga[k] is False for k in ("audio_released","audio_io_in_flight","audio_cleanup_pending","local_work_pending","in_flight","firmware_acknowledged"))
                assert ga["pending_writes"]==0
                for _ in range(3):await owner._clinical_hardware_once()
                z=(await client.get(url,headers=h)).json()
                assert z["incident_id"]==ga["incident_id"] and z["capture_generation"]==ga["capture_generation"]
                assert z["sampled_mono_us"]>ga["sampled_mono_us"]
                assert len(ports.opens)==opens and calls==[False]
    # Graceful shutdown reports uncertainty rather than claiming release.
    assert owner is not None and exc.value.subgroup(DriverError) is not None


@pytest.mark.asyncio
async def test_strict_close_cancel_retains_actual_worker_result():
    import threading
    x=pair();stream=PortAudio();x.playback._stream=stream
    started,finish=threading.Event(),threading.Event()
    real=stream.close
    def close(ignore_errors=True):
        started.set();assert finish.wait(3)
        real(ignore_errors=ignore_errors)
    stream.close=close
    t=asyncio.create_task(x.playback.stop())
    await eventually(started.is_set)
    t.cancel()
    await asyncio.sleep(.01)
    assert not t.done() and not released(x)
    finish.set()
    with pytest.raises(asyncio.CancelledError):await t
    assert not stream.native_live and x.playback._retirement_unverified is None and released(x)


def test_failed_native_duplex_open_probe_retirement_stops_rebind(rig):
    from test_clinical_usb import SD
    rig.audio();sd=SD();calls=[]
    class Reject(Exception):pass
    def reject(**kwargs):raise Reject("format",-9993)
    def create(**kwargs):
        calls.append("open")
        def close(ignore_errors=True):
            calls.append(("close",ignore_errors))
            if not ignore_errors:raise DriverError("probe close failed")
        return SimpleNamespace(device=kwargs["device"],samplerate=kwargs["samplerate"],
                               channels=kwargs["channels"],dtype=kwargs["dtype"],close=close)
    sd.PortAudioError=Reject;sd.check_input_settings=reject;sd.InputStream=create
    with pytest.raises(DriverError):rig.usb.audio_devices(16000,sd=sd)
    assert rig.usb._audio_probe_retirement_unverified is not None
    with pytest.raises(RuntimeError,match="probe_retirement_unverified"):rig.usb.audio_devices(16000,sd=sd)
    assert calls==["open",("close",False)]
    x=pair();x._usb=rig.usb;assert not released(x)


def test_output_probe_ordinary_metadata_success_requires_real_open_and_close(rig):
    from test_clinical_usb import SD
    rig.audio();sd=SD();calls=[]
    def create(**kw):
        calls.append(("open",kw))
        return SimpleNamespace(device=kw["device"],samplerate=kw["samplerate"],
            channels=kw["channels"],dtype=kw["dtype"],
            close=lambda ignore_errors=True:calls.append(("close",ignore_errors)))
    sd.OutputStream=create
    assert rig.usb.audio_devices(16000,sd=sd)==1
    assert calls==[("open",dict(device=1,channels=1,dtype="float32",samplerate=24000)),("close",False)]
    assert rig.usb.audio_output_probe_current(1)
    (rig.parents["audio"]/"devnum").write_text("30")
    assert not rig.usb.audio_output_probe_current(1)
    (rig.parents["audio"]/"devnum").write_text("3")
    assert not rig.usb.audio_output_probe_current(1) # once observed replaced, no stale receipt
    assert rig.usb.audio_devices(16000,sd=sd)==1 and len(calls)==4
    assert rig.usb.audio_output_probe_current(1)


def test_connected_output_probe_strict_close_error_blocks_every_new_owner(rig):
    from test_clinical_usb import SD
    rig.audio();sd=SD();calls=[]
    def create(**kw):
        calls.append("open")
        def close(ignore_errors=True):
            calls.append(("close",ignore_errors))
            if not ignore_errors:raise DriverError("native output close")
        return SimpleNamespace(device=kw["device"],samplerate=kw["samplerate"],
            channels=kw["channels"],dtype=kw["dtype"],close=close)
    sd.OutputStream=create
    with pytest.raises(DriverError):rig.usb.audio_devices(16000,sd=sd)
    assert not rig.usb.audio_output_probe_current(1)
    with pytest.raises(RuntimeError,match="probe_retirement_unverified"):rig.usb.audio_devices(16000,sd=sd)
    assert calls==["open",("close",False)] and not rig.usb.live("audio")
    x=pair();x._usb=rig.usb;assert not released(x)


@pytest.mark.asyncio
async def test_present_output_unopenable_denies_actual_ready_then_current_bind_recovery(rig,ports,monkeypatch):
    calls=[];fail=True
    def output(**kw):
        calls.append("open")
        if fail:raise DriverError("present output native open failed")
        return SimpleNamespace(device=kw["device"],samplerate=kw["samplerate"],
            channels=kw["channels"],dtype=kw["dtype"],
            close=lambda ignore_errors=True:calls.append(("close",ignore_errors)))
    ports.OutputStream=output
    async with physical(rig,monkeypatch) as (api,owner,tty):
        await owner._clinical_hardware_once()
        assert owner._usb.inspect("audio") is not None
        assert calls and not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
        assert not owner.health_snapshot()["audio_output_ready"] and not ports.opens
        fail=False
        await owner._clinical_hardware_once()
        await eventually(owner.physical_hardware_ready)
        assert owner.health_snapshot()["audio_output_ready"] and owner._usb.audio_output_probe_current(1)
        n=len(calls)
        for _ in range(3):await owner._clinical_hardware_once()
        assert len(calls)==n # no periodic or extra probe while bound


@pytest.mark.asyncio
async def test_real_native_shaped_terminal_guard_arms_one_existing_monitor_exit(rig,ports,monkeypatch,tmp_path):
    from app.foundation.audio_terminal_restart import AudioTerminalRestart,Journal
    monkeypatch.setenv("MISHKA_BENCH_RESTART_ADMISSION_REQUIRED","1")
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",BootReader)
    monkeypatch.setattr(BootReader,"down",True);monkeypatch.setattr(BootReader,"verified",True)
    monkeypatch.setattr(BootReader,"wait",None)
    runtime=tmp_path/"exact-private-audio-restart";runtime.mkdir(mode=0o700)
    called=[];controller=AudioTerminalRestart(Journal(runtime),lambda: called.append("graceful") or True)
    with pytest.raises(ExceptionGroup,match="Application cleanup was incomplete"):
        async with physical(rig,monkeypatch) as (api,owner,tty):
            owner._audio_terminal_restart=controller
            await owner._clinical_hardware_once()
            await eventually(owner.physical_hardware_ready)
            assert not await owner._observe_audio_terminal_restart() and not called
            old=ports.opens[-1]
            def fail_close(ignore_errors=True):
                if not ignore_errors:raise DriverError("synthetic native close")
            old.close=fail_close;old.active=False
            await owner._clinical_hardware_once();opens=len(ports.opens)
            assert owner.audio_recovery_guard_snapshot()["phase"]=="terminal_close_unverified"
            # Actual raw offhook while admission is closed: canonical remains
            # down/known unprotected but cannot authorize a process exit.
            owner.input_adapter.down=False
            assert owner.audio_recovery_guard_snapshot()["known_unprotected"] is True
            assert not await owner._observe_audio_terminal_restart() and not called
            await asyncio.sleep(2.1)
            assert not await owner._observe_audio_terminal_restart() and not called
            owner.input_adapter.down=True
            before=BootReader.sample_count
            assert not await owner._observe_audio_terminal_restart() and not called
            assert BootReader.sample_count==before+1
            await asyncio.sleep(2.1)
            await owner._clinical_hardware_once()
            assert await owner._observe_audio_terminal_restart() and called==["graceful"]
            assert BootReader.sample_count==before+2
            assert await owner._observe_audio_terminal_restart() and called==["graceful"] and len(ports.opens)==opens
            entries,_=controller.journal.load();assert len(entries)==1 and entries[0]["kind"]=="intent"
