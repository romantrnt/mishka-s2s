"""Actual playback controller with a bounded synthetic DAC and held native writes."""
import asyncio
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation import s2s


def install_native(monkeypatch, stream):
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=lambda **kw: stream))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *a, **kw: None)


async def frames(count=1, size=18000):
    for _ in range(count):
        yield s2s.AudioChunk((.05,) * size, 48000, 1)


@pytest.mark.asyncio
async def test_ready_pcm_keeps_filling_dac_during_event_loop_stall(monkeypatch):
    loop = asyncio.get_running_loop()
    stalled = threading.Event()
    def stall():
        stalled.set()
        time.sleep(.22)  # Release the GIL, but withhold main-loop dispatch.
    class Stream:
        latency = 5120 / 48000  # Actual C21 native run's 106.667 ms FIFO.
        until = None
        writes = 0
        def start(self): pass
        def write(self, values):
            now = time.perf_counter()
            underflow = self.until is not None and now > self.until + .02
            if not self.writes:
                loop.call_soon_threadsafe(loop.call_later, .075, stall)
            self.writes += 1
            self.until = max(now, self.until or now) + len(values) / 48000
            time.sleep(max(0, self.until - self.latency - time.perf_counter()))
            return underflow
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
    stream = Stream()
    install_native(monkeypatch, stream)
    player = s2s.SoundDevicePlaybackController(generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    player.active_token = 1
    result = await player.play_stream(frames(size=96000))
    stats = player.last_stream_stats
    assert stalled.is_set() and result.completed and result.written_samples == 96144
    assert stream.writes == 17 and stats['device_written_samples'] == 96144
    assert stats['underflow_writes'] == 0
    assert stats['chunks_written'] == stats['completed'] == 1
    assert stats['io_operation_max_ms'] > 5 * stats['io_write_max_ms'] > 0
    print('synthetic_dac underflows=%d writes=%d samples=%d operation_ms=%.3f write_ms=%.3f' % (
        stats['underflow_writes'], stream.writes, result.written_samples,
        stats['io_operation_max_ms'], stats['io_write_max_ms']))


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['cancel', 'cancel_twice', 'owner', 'token', 'hardware', 'stop', 'stop_cancel', 'stop_cancel_twice', 'error'])
async def test_held_write_keeps_ownership_and_exact_checkpoint_until_drained(monkeypatch, outcome):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    writing = threading.Event()
    owner, hardware = [True], [True]
    events, writes, references, callbacks = [], [], [], []
    class Stream:
        latency, time = .1, 100.
        def start(self): events.append('start')
        def write(self, values):
            assert np.array_equal(values, references[-1])
            writes.append(values.copy())
            writing.set()
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2)
            writing.clear()
            if outcome == 'error': raise OSError('synthetic write failure')
            return False
        def stop(self):
            assert not writing.is_set()
            events.append('stop')
        def abort(self):
            assert not writing.is_set()
            events.append('abort')
        def close(self):
            assert not writing.is_set()
            events.append('close')
    class Echo:
        def render(self, values, rate, when):
            assert rate == 48000 and when == 100.1
            references.append(values.copy())
        def reset(self, reason): events.append('reset')
        def stop_render(self, when): events.append('trim')
    install_native(monkeypatch, Stream())
    player = s2s.SoundDevicePlaybackController(generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    player.active_token = 1
    player.native_echo = Echo()
    player.hardware_current = lambda: hardware[0]
    main_thread = threading.get_ident()
    async def notify(index, audio):
        assert threading.get_ident() == main_thread
        callbacks.append(index)
    task = asyncio.create_task(player.play_stream(frames(count=2), on_chunk=notify, owner_current=lambda: owner[0]))
    stopping = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        held_future = player._io_future
        if outcome.startswith('cancel'):
            task.cancel()
            await asyncio.sleep(0)
            if outcome == 'cancel_twice':
                task.cancel()
                for _ in range(5): await asyncio.sleep(0)
            assert not task.done() and player._io_future is held_future
            assert events == ['start'] and player._stream is not None
        elif outcome == 'owner': owner[0] = False
        elif outcome == 'token': player.active_token = 2
        elif outcome == 'hardware': hardware[0] = False
        elif outcome.startswith('stop'):
            stopping = asyncio.create_task(player.stop())
            await asyncio.sleep(0)
            if outcome != 'stop':
                stopping.cancel()
                await asyncio.sleep(0)
                if outcome == 'stop_cancel_twice':
                    stopping.cancel()
                for _ in range(5): await asyncio.sleep(0)
            assert not stopping.done() and events == ['start'] and player._io_future is held_future
        release.set()
        if outcome.startswith('cancel'):
            with pytest.raises(asyncio.CancelledError): await task
        elif outcome == 'error':
            with pytest.raises(RuntimeError, match='local playback unavailable'): await task
        else:
            result = await task
            assert not result.completed and result.written_samples == 6000
        if stopping is not None: await stopping
        assert len(writes) == len(references) == 1 and callbacks == [0]
        assert player._stream is None and player._io_future is None
        assert events[-1] == 'close' and events.count('close') == 1 and not player.last_playback_completed
        stats = player.last_stream_stats
        assert stats['pcm_written_samples'] == stats['device_written_samples'] == (0 if outcome == 'error' else 6000)
        assert stats['chunks_written'] == stats['completed'] == 0
    finally:
        release.set()
        if not task.done(): task.cancel()
        await asyncio.gather(task, *([stopping] if stopping is not None else []), return_exceptions=True)
