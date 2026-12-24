"""Numeric native observations, never a playback policy or an audio recorder."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import ModuleSpec
import logging
import math
import re
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation import s2s


@pytest.fixture
def native(monkeypatch):
    state = SimpleNamespace(underflow=True, streams=[], actual_latency=.08)
    class Stream:
        def __init__(self, **kwargs):
            self.writes=[];self.options=kwargs;state.streams.append(self)
        @property
        def latency(self):
            if isinstance(state.actual_latency,Exception):raise state.actual_latency
            return state.actual_latency
        def start(self): pass
        def write(self, values):
            self.writes.append(np.array(values, copy=True).reshape(-1))
            return state.underflow
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(
        __spec__=ModuleSpec('sounddevice', loader=None), OutputStream=Stream,
        query_devices=lambda *args: {'max_output_channels': 1}))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *args, **kwargs: None)
    return state


async def one_frame(token=1):
    yield s2s.AudioChunk((.05,) * 256 + (0.,) * 256, 8000, token)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['completed','failed','cancelled'])
async def test_native_io_timing_separates_executor_operation_and_loop_resume(monkeypatch,outcome):
    loop=asyncio.get_running_loop();clock=[10.]
    monkeypatch.setattr(s2s,'time',SimpleNamespace(perf_counter=lambda:clock[0]))
    pool=ThreadPoolExecutor(max_workers=1)
    queued=asyncio.Event();started=asyncio.Event()
    worker_occupied=threading.Event();release_worker=threading.Event()
    release_operation=threading.Event();worker_done=threading.Event()
    def occupy():
        worker_occupied.set();assert release_worker.wait(2)
    blocker=pool.submit(occupy)
    assert worker_occupied.wait(2)
    async def to_thread(operation):
        def run():
            try:return operation()
            finally:worker_done.set()
        future=loop.run_in_executor(pool,run)
        queued.set()
        return await future
    monkeypatch.setattr(asyncio,'to_thread',to_thread)
    def operation():
        loop.call_soon_threadsafe(started.set)
        assert release_operation.wait(2)
        if outcome=='failed':raise RuntimeError('synthetic native failure')
        return 7
    stats={'io_dispatch_max_ms':0.,'io_operation_max_ms':0.,'io_resume_max_ms':0.}
    c=s2s.SoundDevicePlaybackController()
    task=asyncio.create_task(c._run_io(operation,stream_stats=stats))
    try:
        await asyncio.wait_for(queued.wait(),1)
        clock[0]=10.025;release_worker.set()
        await asyncio.wait_for(started.wait(),1)
        if outcome=='cancelled':
            task.cancel();await asyncio.sleep(0)
            assert not task.done()  # Still owns native work through cancellation.
        clock[0]=10.075;release_operation.set()
        # Intentionally hold this loop until the worker has finished its timestamp.
        assert worker_done.wait(2)
        clock[0]=10.115
        if outcome=='cancelled':
            with pytest.raises(asyncio.CancelledError):await task
        elif outcome=='failed':
            with pytest.raises(RuntimeError,match='synthetic native failure'):await task
        else:assert await task==7
        assert stats==pytest.approx({'io_dispatch_max_ms':25.,'io_operation_max_ms':50.,'io_resume_max_ms':40.})
        assert c._io_future is None
    finally:
        release_worker.set();release_operation.set()
        if not task.done():task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        blocker.result(timeout=2);pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_native_stream_io_maxima_are_numeric_and_fresh_without_instrumenting_plain_io(native,monkeypatch):
    clock=[10.]
    def tick():clock[0]+=.001;return clock[0]
    monkeypatch.setattr(s2s,'time',SimpleNamespace(perf_counter=tick))
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    assert (await c.play_stream(one_frame())).completed
    assert all(c.last_stream_stats[key]>0 for key in ('io_dispatch_max_ms','io_operation_max_ms','io_resume_max_ms'))
    assert not (await c.play_stream(one_frame(),owner_current=lambda:False)).completed
    assert all(c.last_stream_stats[key]==0 for key in ('io_dispatch_max_ms','io_operation_max_ms','io_resume_max_ms'))
    snapshot=dict(c.last_stream_stats)
    def forbidden():raise AssertionError('plain IO must not collect stream timing')
    monkeypatch.setattr(s2s,'time',SimpleNamespace(perf_counter=forbidden))
    assert await c._run_io(lambda:7)==7 and c.last_stream_stats==snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize('gain',[None,.5,s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN])
async def test_c21_device_latency_is_shared_by_all_lanes_and_observes_actual_value(native,gain):
    c=s2s.SoundDevicePlaybackController(generated_gain=gain);c.active_token=1
    result=await c.play_stream(one_frame())
    expected=.1 if gain==c.C21_GENERATED_GAIN else None
    assert result.completed and native.streams[-1].options.get('latency')==expected
    assert c.last_stream_stats['requested_latency_ms']==(100 if expected else 0)
    assert c.last_stream_stats['actual_latency_ms']==80  # Device report may differ from request.
    audio=s2s.AudioChunk((.05,)*512,8000,1)
    await c.play(audio)
    assert native.streams[-1].options.get('latency') == expected
    await c.play_recorded_pcm(audio,lambda:True)
    assert native.streams[-1].options.get('latency') == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('device_latency',[None,float('nan'),-.1,True,RuntimeError('PRIVATE_LATENCY_CANARY')])
async def test_unavailable_or_invalid_native_latency_never_changes_playback(native,device_latency):
    native.actual_latency=device_latency
    c=s2s.SoundDevicePlaybackController(generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    c.active_token=1
    assert (await c.play_stream(one_frame())).completed
    assert c.last_stream_stats['requested_latency_ms']==100 and c.last_stream_stats['actual_latency_ms']==0


@pytest.mark.asyncio
async def test_underflow_bool_is_observed_without_changing_pcm_or_completion(native, caplog):
    caplog.set_level(logging.INFO, logger=s2s.logger.name)
    c=s2s.SoundDevicePlaybackController(leading_silence_ms=60, trailing_silence_ms=50,
        generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    c.active_token=1
    result=await c.play_stream(one_frame())
    first=np.concatenate(native.streams[-1].writes)
    stats=dict(c.last_stream_stats)
    from app.foundation.desk_telemetry import native_stream
    projected = native_stream(c, s2s.time.monotonic())
    assert projected['age_s'] >= 0 and projected['underflow_writes'] == 3
    assert projected['actual_latency_ms'] == 80 and projected['chunks_written'] == 1
    assert result.completed and result.written_samples==512
    assert stats['underflow_writes']==3 and stats['device_written_samples']==480+512+400
    assert stats['pcm_written_samples']==512 and stats['sample_rate_hz']==8000
    assert stats['stream_started']==stats['completed']==stats['chunks_written']==1
    native.underflow=False
    fresh=await c.play_stream(one_frame())
    assert fresh==result and np.array_equal(np.concatenate(native.streams[-1].writes), first)
    assert c.last_stream_stats['stream_index']==2 and c.last_stream_stats['underflow_writes']==0
    assert all(type(v) in (int,float) and math.isfinite(v) for v in c.last_stream_stats.values())
    exposed=c.readiness()['last_stream_stats']
    assert exposed==c.last_stream_stats and exposed is not c.last_stream_stats
    exposed['underflow_writes']=999
    assert c.last_stream_stats['underflow_writes']==0
    rows=[record.getMessage() for record in caplog.records
          if record.getMessage().startswith('playback_stream_diagnostics ')]
    assert len(rows)==2
    assert all(re.fullmatch(r'playback_stream_diagnostics (?:[a-z_]+=[0-9.]+ ?)+', row) for row in rows)
    assert 'underflow_writes=3' in rows[0] and 'underflow_writes=0' in rows[1]


@pytest.mark.asyncio
async def test_producer_wait_is_separate_from_underflow_and_excludes_first_and_eof(native, monkeypatch):
    native.underflow=False
    clock=[10.]
    monkeypatch.setattr(s2s, 'time', SimpleNamespace(perf_counter=lambda:clock[0]))
    async def frames():
        clock[0]+=2  # First audio arrives before the OutputStream exists.
        async for audio in one_frame(): yield audio
        clock[0]+=.25
        async for audio in one_frame(): yield audio
        clock[0]+=3  # EOF drain is not an interval between audio chunks.
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    result=await c.play_stream(frames())
    assert result.completed and result.written_samples==1024
    assert c.last_stream_stats['producer_wait_max_ms']==250
    assert c.last_stream_stats['stream_elapsed_ms']==3250
    assert c.last_stream_stats['underflow_writes']==0


@pytest.mark.asyncio
async def test_stale_owner_resets_stats_without_opening_a_device(native, caplog):
    caplog.set_level(logging.INFO, logger=s2s.logger.name)
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    await c.play_stream(one_frame())
    old=dict(c.last_stream_stats);opened=len(native.streams)
    result=await c.play_stream(one_frame(),owner_current=lambda:False)
    assert not result.completed and result.written_samples==0 and len(native.streams)==opened
    assert c.last_stream_stats['stream_index']==old['stream_index']+1
    assert c.last_stream_stats['stream_started']==c.last_stream_stats['completed']==0
    assert c.last_stream_stats['underflow_writes']==c.last_stream_stats['device_written_samples']==0
    assert c.last_stream_stats['producer_wait_max_ms']==0
    assert len([r for r in caplog.records if r.getMessage().startswith('playback_stream_diagnostics ')])==2


@pytest.mark.asyncio
@pytest.mark.parametrize('gain',[None,s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN])
async def test_cancelled_and_queued_streams_cannot_reuse_or_overwrite_active_stats(native, monkeypatch, caplog,gain):
    caplog.set_level(logging.INFO, logger=s2s.logger.name)
    clock=[10.]
    monkeypatch.setattr(s2s, 'time', SimpleNamespace(perf_counter=lambda:clock[0]))
    waiting=asyncio.Event()
    source_closed=asyncio.Event()
    async def held():
        try:
            async for audio in one_frame():yield audio
            waiting.set()
            await asyncio.Event().wait()
        finally:
            source_closed.set()
    c=s2s.SoundDevicePlaybackController(generated_gain=gain);c.active_token=1
    active=asyncio.create_task(c.play_stream(held()));queued=None
    try:
        await asyncio.wait_for(waiting.wait(),1)
        stats=c.last_stream_stats
        queued=asyncio.create_task(c.play_stream(one_frame()))
        await asyncio.sleep(0)
        assert c.last_stream_stats is stats and stats['stream_index']==1
        queued.cancel();await asyncio.gather(queued,return_exceptions=True)
        clock[0]+=.5
        active.cancel()
        with pytest.raises(asyncio.CancelledError):await active
        assert source_closed.is_set()
        assert stats['completed']==0 and stats['pcm_written_samples']==512
        assert stats['underflow_writes']==1 and stats['producer_wait_max_ms']==500
        native.underflow=False
        assert (await c.play_stream(one_frame())).completed
        assert c.last_stream_stats is not stats and c.last_stream_stats['stream_index']==2
        assert c.last_stream_stats['underflow_writes']==c.last_stream_stats['producer_wait_max_ms']==0
        rows=[r.getMessage() for r in caplog.records if r.getMessage().startswith('playback_stream_diagnostics ')]
        assert len(rows)==2 and 'completed=0' in rows[0] and 'completed=1' in rows[1]
    finally:
        for task in (active,queued):
            if task is not None and not task.done():task.cancel()
        await asyncio.gather(*(t for t in (active,queued) if t is not None),return_exceptions=True)


@pytest.mark.asyncio
async def test_owner_revocation_preserves_direct_source_aclose_boundary(native):
    owner=[True]
    closed=asyncio.Event()
    async def frames():
        try:
            async for audio in one_frame():yield audio
            pytest.fail('revoked owner must not request another frame')
        finally:
            closed.set()
    source=frames()
    async def revoke(*args):owner[0]=False
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    try:
        result=await c.play_stream(source,on_chunk=revoke,owner_current=lambda:owner[0])
        assert not result.completed and not native.streams
    finally:
        # Source ownership remains with the caller, as before numeric observations.
        await source.aclose()
    assert closed.is_set()


@pytest.mark.asyncio
async def test_stream_log_is_bounded_numeric_only_even_when_producer_fails(native, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=s2s.logger.name)
    clock=[10.]
    monkeypatch.setattr(s2s, 'time', SimpleNamespace(perf_counter=lambda:clock[0]))
    async def frames():
        async for audio in one_frame():yield audio
        clock[0]+=172_800
        raise RuntimeError('PRIVATE_TRANSCRIPT_CANARY')
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    c._stream_stats_sequence=2**65
    with pytest.raises(RuntimeError,match='local playback unavailable'):
        await c.play_stream(frames())
    rows=[r.getMessage() for r in caplog.records if r.getMessage().startswith('playback_stream_diagnostics ')]
    assert len(rows)==1 and 'PRIVATE_TRANSCRIPT_CANARY' not in caplog.text
    fields=dict(part.split('=') for part in rows[0].split()[1:])
    assert int(fields['stream_index'])==2**63-1
    assert float(fields['producer_wait_max_ms'])==float(fields['stream_elapsed_ms'])==86_400_000
    assert all(math.isfinite(float(value)) and float(value)>=0 for value in fields.values())
    assert fields['completed']=='0'


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['completed','stale','cancelled'])
async def test_logger_failure_never_changes_playback_result_or_cancellation(native, monkeypatch, outcome):
    def broken(*args,**kwargs):raise RuntimeError('logger unavailable')
    monkeypatch.setattr(s2s.logger,'info',broken)
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    if outcome=='cancelled':
        waiting=asyncio.Event()
        async def frames():
            async for audio in one_frame():yield audio
            waiting.set();await asyncio.Event().wait()
        task=asyncio.create_task(c.play_stream(frames()))
        try:
            await asyncio.wait_for(waiting.wait(),1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            assert c.last_stream_stats['completed']==0
        finally:
            if not task.done():task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    else:
        result=await c.play_stream(one_frame(),owner_current=lambda:outcome=='completed')
        assert result.completed==(outcome=='completed')
        assert result.written_samples==(512 if outcome=='completed' else 0)


def test_existing_ready_endpoint_exposes_only_the_numeric_stream_snapshot(native):
    from fastapi.testclient import TestClient
    from app.foundation import api
    from app.foundation.config import Settings
    c=s2s.SoundDevicePlaybackController();c.active_token=1
    asyncio.run(c.play_stream(one_frame()))
    app,*_=api.build_application(settings=Settings(profile='mock'),background_scheduler=False)
    async def readiness():
        return {'ready':True,'components':{'playback':c.readiness()}}
    app.runtime_manager.readiness=readiness
    client=TestClient(api.create_app(app))
    try:
        value=client.get('/ready').json()['dependencies']['s2s']['components']['playback']['last_stream_stats']
        assert value==c.last_stream_stats
        assert all(type(v) in (int,float) for v in value.values())
    finally:
        client.close();asyncio.run(app.shutdown_identity())
