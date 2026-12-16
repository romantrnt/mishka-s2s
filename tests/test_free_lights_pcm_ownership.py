"""Reproduce both garage free-lights failures through the owned PCM boundary."""
import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from types import MethodType, SimpleNamespace

import pytest

from app.foundation.s2s import AudioChunk, CachedTTSProvider, SoundDevicePlaybackController
from app.foundation.stand import HardwareIntegrationStand

from test_immersive_game_runtime import GameRuntime


async def enter_free_lights(h):
    await h.key(1)
    for _ in range(8):
        if h.state.scene_menu_phase == "ready":
            break
        if h.app._active_audio.get(h.state.session_id):
            await h.complete()
        elif h.state.scene_menu_phase == "repeat_listen":
            await h.send("SpeechReceived", text="нет")
        else:
            break
    assert h.state.scene_menu_phase == "ready"
    await h.key(1)
    assert h.state.active_game_id == "free_lights"
    assert h.state.active_audio_id == "PHRASE_020"


def source_waiting(h):
    """Stub only the model while leaving validation, ownership and WAV/PCM real."""
    tts = h.app.bounded_s2s.tts
    while isinstance(tts, CachedTTSProvider):
        tts = tts.delegate
    entered, proceed = asyncio.Event(), asyncio.Event()
    async def synthesize(_text, token, cancelled):
        entered.set()
        await proceed.wait()
        return AudioChunk((.125,) * 512, 24000, token)
    tts.synthesize = synthesize
    return entered, proceed


@pytest.fixture
def mock_device(monkeypatch):
    operations = []
    class Stream:
        latency = .035
        def __init__(self, **kwargs): operations.append(("open", kwargs["samplerate"]))
        def start(self): operations.append(("start", 0))
        def write(self, block): operations.append(("write", len(block)))
        def stop(self): operations.append(("stop", 0))
        def abort(self): operations.append(("abort", 0))
        def close(self): operations.append(("close", 0))
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        OutputStream=Stream, query_devices=lambda *_: {"max_output_channels": 1}))
    return operations


def bind_pcm(h, pool):
    stream = SoundDevicePlaybackController(None)
    dummy = SimpleNamespace(application=h.app, playback=stream, _audio_executor=pool,
        _audio_event_sequence=2000, active_session_id=h.state.session_id,
        _physical_output_faulted=lambda: False, _journal_playback_capture=lambda *_a: None,
        _journal_playback_state=lambda *_a: None)
    dummy._pcm_owner_current = MethodType(HardwareIntegrationStand._pcm_owner_current, dummy)
    jobs = []
    h.app.audio.play_pcm_stream_owned = lambda handle, chunks, *, on_cue: jobs.append((handle, chunks, on_cue))
    async def run(index):
        handle, chunks, on_cue = jobs[index]
        await HardwareIntegrationStand._play_pcm_stream_audio(dummy, handle, chunks, on_cue=on_cue)
    return jobs, run, stream


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["control", "before_first_chunk", "during_synthesis",
                                 "retry_before_first_chunk", "pending_exit", "after_hangup"])
async def test_free_lights_instruction_stays_owned_during_ordinary_key_release(stage, mock_device):
    h = GameRuntime()
    task = None
    proceed = None
    jobs = []
    try:
        h.app._schedule_game_prompt_prewarm = lambda *_args: None
        await enter_free_lights(h)
        with ThreadPoolExecutor(max_workers=1) as pool:
            # Preserve the real event consumer and output controller; only the TTS
            # endpoint and the physical PortAudio stream itself are fake.
            jobs, run, stream = bind_pcm(h, pool)
            entered, proceed = source_waiting(h)
            await h.send("ButtonPressed", {"button_id": 3})
            await h.complete()
            assert len(jobs) == 1 and h.state.active_audio_id == "GAME_PROMPT"
            await h.send("ButtonPressed", {"button_id": 4})
            sid = h.state.session_id
            revision = h.app._session_revisions[sid]
            version = h.state.state_version
            lease = h.state.playback_lease
            attempt = 0
            if stage == "retry_before_first_chunk":
                handle, original_chunks, on_cue = jobs[0]
                await original_chunks.aclose()
                async def fails_before_pcm():
                    raise RuntimeError("injected producer failure")
                    yield  # async iterator
                jobs[0] = handle, fails_before_pcm(), on_cue
                await run(0)
                assert stream.last_stream_stats["sample_rate_hz"] == 0
                assert mock_device == [] and len(jobs) == 2
                attempt = 1
            if stage in {"before_first_chunk", "retry_before_first_chunk", "control"}:
                if stage != "control":
                    await h.send("ButtonReleased", {"button_id": 4})
                    await h.send("ButtonReleased", {"button_id": 3})
                proceed.set()
                await run(attempt)
            else:
                task = asyncio.create_task(run(0))
                await asyncio.wait_for(entered.wait(), 3)
                if stage == "after_hangup":
                    await h.send("HandsetPlaced")
                else:
                    if stage == "pending_exit":
                        await h.send("ButtonPressed", {"button_id": 7})
                        assert h.state.game_engine_state.seven_exit_phase == "pending"
                    await h.send("ButtonReleased", {"button_id": 4})
                    await h.send("ButtonReleased", {"button_id": 3})
                    assert h.state.state_version == version
                    assert h.app._session_revisions[sid] == revision
                    assert h.state.playback_lease == lease
                proceed.set()
                await asyncio.wait_for(task, 3)
            if stage == "after_hangup":
                assert sid not in h.app.canonical_runtime.sessions
                assert not any(kind == "write" for kind, _ in mock_device) and len(jobs) == 1
            else:
                assert h.state.mode == "game_active"
                assert h.state.game_audio_stage == "playing"
                assert h.state.playback_lease is None
                assert len(jobs) == 1 + attempt
                assert stream.last_stream_stats["pcm_written_samples"] >= 512
                assert any(kind == "write" and size > 0 for kind, size in mock_device)
                if stage != "control":
                    assert 3 not in h.state.game_engine_state.held
                    assert 4 not in h.state.game_engine_state.held
    finally:
        if proceed:
            proceed.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        for _, chunks, _ in jobs:
            await chunks.aclose()
        await h.close()
