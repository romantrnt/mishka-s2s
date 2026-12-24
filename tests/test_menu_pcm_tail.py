"""Actual menu/native protocol/playback chain, with synthetic worker and device.

Navigation processes the real menu. Generated PCM is a protocol fixture,
not speech or a listening/voice-quality result.
"""
import asyncio
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation.s2s import PassthroughVoiceProvider, SoundDevicePlaybackController
from app.foundation.s2s import AudioChunk
from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
from app.foundation.config import Settings
from test_experimental_voice import configured
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
@pytest.mark.parametrize('drain_failure', [False, True])
async def test_actual_menu_keeps_native_final_frame_and_waits_for_device_drain(configured, monkeypatch, drain_failure):
    provider, _, _ = configured('vox555', inference_timeout_s=3.)
    h = Harness()
    stand = HardwareIntegrationStand(settings=Settings(profile='mock'), background_scheduler=False)
    unused_app = stand.application
    stand.application = h.app
    stand.active_session_id = h.sid
    stand.playback = SoundDevicePlaybackController(generated_gain=1.)
    # Compare every source sample handed to the adapter to the independent DAC
    # fixture. No asserted mapping from menu parts to stream ordinal.
    source_parts = []
    real_stream = stand.playback.play_stream
    async def observe_source(parts, *, on_chunk=None, owner_current=None, on_first_pcm_written=None):
        async def observed():
            async for chunk in parts:
                source_parts.append(np.asarray(chunk.samples, dtype=np.float32).copy())
                yield chunk
        return await real_stream(observed(), on_chunk=on_chunk, owner_current=owner_current,
                                 on_first_pcm_written=on_first_pcm_written)
    stand.playback.play_stream = observe_source
    h.app.bounded_s2s.tts = provider
    h.app.bounded_s2s.voice = PassthroughVoiceProvider()
    h.app.settings = replace(h.app.settings, voice_conversion='off')
    h.app.audio = HeadlessAudioOutput()
    h.app.audio.on_asset_play = stand._headless_asset_play
    h.app.audio.on_pcm_stream_play = stand._headless_pcm_stream_play
    h.app.audio.on_cancel = lambda _token: stand._cancel_response_audio()
    streams = []
    drain_entered, release_drain = threading.Event(), threading.Event()

    class Stream:
        def __init__(self, **kwargs):
            self.rate = kwargs['samplerate']
            self.menu_owner = h.state.active_audio_id == 'MENU_GAME'
            self.values = []
            self.drained = False
            self.aborted = False
            streams.append(self)

        def start(self):
            pass

        def write(self, values):
            self.values.extend(np.asarray(values).ravel().tolist())

        def stop(self):
            # Fresh entry narrates immediately; the recorded repeat question is later.
            if self.menu_owner:
                drain_entered.set()
                assert release_drain.wait(3)
                if drain_failure:
                    raise RuntimeError('synthetic device drain failure')
            self.drained = True

        def abort(self):
            self.aborted = True

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr('app.foundation.s2s._ensure_sounddevice_ready', lambda *args: None)
    try:
        await h.button(1)
        await h.release(1)
        assert await asyncio.to_thread(drain_entered.wait, 2), stand.errors
        assert h.state.mode == 'game_menu'
        assert h.state.scene_menu_phase == 'narrating'
        assert h.state.active_audio_id == 'MENU_GAME'
        assert len(streams) == 1 and streams[0].menu_owner
        game_stream = streams[0]
        generated = game_stream.values
        # The actual menu has seven authored phrases. The synthetic protocol peer
        # delivers twelve distinct 12k-sample frames per phrase. The app applies
        # its segment envelopes before the real DAC; these remain intact.
        assert len(source_parts) >= 7  # Internal reblocking is not a user-visible contract.
        expected = np.concatenate(source_parts)
        assert len(expected) == 7 * 12 * 12000
        chunks = expected.reshape(7, 12, 12000)
        np.testing.assert_array_equal(chunks[:, :, 6000], np.tile(np.arange(1, 13) / 16, (7, 1)))
        prepared = expected.copy()
        fade = int(game_stream.rate * .003)
        if abs(float(prepared[0])) > .002:
            prepared[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
        if abs(float(prepared[-1])) > .002:
            prepared = np.concatenate((prepared, np.linspace(prepared[-1], 0, fade, dtype=np.float32)))
        np.testing.assert_array_equal(np.asarray(generated, dtype=np.float32), prepared)
        assert not game_stream.drained and not game_stream.aborted
        release_drain.set()
        expected_phase = 'ready' if drain_failure else 'repeat_prompt'
        for _ in range(200):
            if h.state.scene_menu_phase == expected_phase:
                break
            await asyncio.sleep(.005)
        assert h.state.scene_menu_phase == expected_phase, stand.errors
        assert game_stream.drained is not drain_failure
        assert not game_stream.aborted
        if drain_failure:
            assert h.state.scene_menu_answers['game_menu'] == 'failed'
            assert not stand.playback.last_playback_completed
        assert provider.jobs_completed == 7 and provider.worker_starts == 1
    finally:
        release_drain.set()
        await provider.close()
        await stand.aclose()
        await unused_app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['drain', 'close'])
async def test_cancellation_during_native_drain_still_closes_before_reuse(monkeypatch, boundary):
    entered, release = threading.Event(), threading.Event()
    closed = []

    class Stream:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
        def write(self, values):
            pass
        def stop(self):
            if boundary == 'drain':
                entered.set()
                assert release.wait(3)
        def abort(self):
            pass
        def close(self):
            if boundary == 'close':
                entered.set()
                assert release.wait(3)
            closed.append(True)

    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr('app.foundation.s2s._ensure_sounddevice_ready', lambda *args: None)
    playback = SoundDevicePlaybackController()
    playback.active_token = 42

    async def chunks():
        yield AudioChunk((.1,) * 800, 8000, 42)

    task = asyncio.create_task(playback.play_stream(chunks()))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done(), 'native drain must retain its owner until actual release'
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled() and closed == [True]
        assert playback._stream is None
        assert not playback.last_playback_completed
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
