"""Prepare the first PCM before starting a synthetic native output device."""
import asyncio
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation import s2s


@pytest.fixture
def native(monkeypatch):
    events, writes = [], []
    class Stream:
        def __init__(self, **kwargs): events.append('open')
        def start(self): events.append('start')
        def write(self, values):
            events.append('write'); writes.append(values.copy().reshape(-1)); return False
        def stop(self): events.append('stop')
        def abort(self): events.append('abort')
        def close(self): events.append('close')
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *args: None)
    return events, writes


async def chunks():
    yield s2s.AudioChunk((.05,) * 800, 8000, 1)
    yield s2s.AudioChunk((.05,) * 800, 8000, 1)


@pytest.mark.asyncio
async def test_stream_prepares_before_start_and_preserves_exact_gain_fades_and_seam(native, monkeypatch):
    events, writes = native
    player_gain = s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN
    player = s2s.SoundDevicePlaybackController(generated_gain=player_gain)
    player.active_token = 1
    normalize = player._normalize_pcm
    def prepare(*args, **kwargs):
        events.append('prepare'); return normalize(*args, **kwargs)
    async def on_chunk(index, audio): events.append(f'notify_{index}')
    monkeypatch.setattr(player, '_normalize_pcm', prepare)
    result = await player.play_stream(chunks(), on_chunk=on_chunk)
    assert events[:4] == ['notify_0', 'prepare', 'open', 'start']
    assert events.index('notify_1') > events.index('write') and events.count('prepare') == 2
    actual = np.concatenate(writes)
    expected = np.asarray((.05,) * 1600, dtype=np.float32) * np.float32(player_gain)
    assert np.array_equal(actual[24:1600], expected[24:])
    assert actual[0] == actual[-1] == 0 and actual[799] == actual[800]
    assert result.completed and result.written_samples == 1624


@pytest.mark.asyncio
async def test_owner_revocation_during_stream_prepare_never_opens_device(native, monkeypatch):
    events, writes = native
    player = s2s.SoundDevicePlaybackController(); player.active_token = 1
    current = [True]
    normalize = player._normalize_pcm
    def prepare(*args, **kwargs):
        events.append('prepare'); current[0] = False; return normalize(*args, **kwargs)
    monkeypatch.setattr(player, '_normalize_pcm', prepare)
    result = await player.play_stream(chunks(), owner_current=lambda: current[0])
    assert events == ['prepare'] and not writes
    assert not result.completed and not result.stream_started and result.written_samples == 0


@pytest.mark.asyncio
async def test_cancellation_during_stream_prepare_never_opens_device(native, monkeypatch):
    events, writes = native
    player = s2s.SoundDevicePlaybackController(); player.active_token = 1
    normalize = player._normalize_pcm
    def prepare(*args, **kwargs):
        events.append('prepare'); asyncio.current_task().cancel(); return normalize(*args, **kwargs)
    monkeypatch.setattr(player, '_normalize_pcm', prepare)
    task = asyncio.create_task(player.play_stream(chunks()))
    with pytest.raises(asyncio.CancelledError): await task
    assert events == ['prepare'] and not writes and player._stream is None
    assert not player.last_playback_completed and player.last_stream_stats['stream_started'] == 0
