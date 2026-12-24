"""Late provider results under scheduler stalls must not gain speech authority."""
import asyncio
import time
from dataclasses import replace

import pytest

from app.foundation.config import Settings
from app.foundation.s2s import (
    BoundedConversationEngine, MockPlaybackController, MockTTSProvider, RVCProvider,
    AudioChunk, S2SConfig, _LLMGenerationBudget,
)
from test_llm_generation_budget import context
from test_owned_menu_native_stream import setup as stream_setup, request_menu, close as close_stream
from test_public_menu_audio import setup as buffered_setup, render as buffered_render


@pytest.mark.asyncio
@pytest.mark.parametrize("completion", ["token", "terminal"])
@pytest.mark.parametrize("delay", ["blocking", "resistant"])
async def test_llm_budget_rejects_late_token_or_eof_even_if_timeout_callback_loses(completion, delay):
    finished = asyncio.Event()
    entered = asyncio.Event()

    class LateProvider:
        async def stream(self, messages, request_id, cancelled):
            try:
                if completion == "terminal":
                    yield "timely"
                entered.set()
                if delay == "blocking":
                    # Simulate sync userland work keeping the asyncio timer from
                    # running. The provider returns after the real budget.
                    time.sleep(.15)
                else:
                    try:
                        await asyncio.sleep(10.)
                    except asyncio.CancelledError:
                        pass  # cancellation-resistant provider returns late
                if completion == "token":
                    yield "late"
            finally:
                finished.set()

    budget = _LLMGenerationBudget(LateProvider(), .10)
    seen = []
    with pytest.raises(TimeoutError):
        async for part in budget.stream([], "synthetic", lambda: False):
            seen.append(part)
    assert entered.is_set() and finished.is_set()
    assert seen == (["timely"] if completion == "terminal" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", ["blocking", "resistant"])
async def test_late_llm_sentence_never_enters_voice_or_commits_turn(delay):
    finished = asyncio.Event()

    class LateProvider:
        async def stream(self, messages, request_id, cancelled):
            try:
                if delay == "blocking":
                    time.sleep(.15)
                else:
                    try:
                        await asyncio.sleep(10.)
                    except asyncio.CancelledError:
                        pass
                yield "<say>Тестовая поздняя реплика.</say>"
            finally:
                finished.set()

    playback = MockPlaybackController()
    engine = BoundedConversationEngine(
        LateProvider(), MockTTSProvider(), RVCProvider(), playback,
        S2SConfig(llm_timeout_s=.10, first_audio_gate_s=.25, max_turn_seconds=1.),
        settings=Settings(profile="mock"))
    result = await engine.run_text_turn("fixture", context())
    assert result.fallback_reason == "voice_generation_timeout"
    assert finished.is_set() and not playback.played
    assert not result.chunks and not engine.active_tasks and not engine.active_queues


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["overall", "generation"])
async def test_owned_menu_stream_overdue_first_pcm_cannot_dispatch_or_fill_cache(budget):
    h, native, cache, sink = stream_setup()
    native.chunks = 1
    native.release.set()
    if budget == "overall":
        h.app.settings = replace(h.app.settings, playback_timeout_s=.75)
    else:
        h.app.audio.owned_render_timeout_s = .75
    completed = asyncio.Event()

    async def delayed(text, token, cancelled, *, first_chunk):
        assert first_chunk and not cancelled()
        native.entered.set()
        try:
            # Even a late result that does not cooperate with the callable
            # cancellation guard must be refused at the application boundary.
            time.sleep(.85)
            completed.set()
            yield AudioChunk((.1, .2), 16000, token)
        finally:
            native.closed_stream.set()

    native.synthesize_audio_stream = delayed
    try:
        result = await request_menu(h)
        await asyncio.sleep(0)
        assert completed.is_set() and native.closed_stream.is_set()
        assert result["reason"] == "scene_menu_audio_failed"
        assert h.state.scene_menu_phase == "ready"
        assert h.state.scene_menu_answers["personal_story_theme"] == "failed"
        assert not sink.tasks and not sink.frames and not h.played and not h.render.texts
        assert cache.snapshot()["entries"] == 0
        assert not h.app._owned_text_jobs
    finally:
        await close_stream(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["tts", "conversion"])
async def test_buffered_owned_render_overdue_result_cannot_return_or_fill_cache(stage):
    h, voice, cache, page = buffered_setup()
    h.app.audio.owned_render_timeout_s = .75
    completed = asyncio.Event()
    if stage == "tts":
        original = voice.synthesize
        async def delayed(*args, **kwargs):
            time.sleep(.85)
            value = await original(*args, **kwargs)
            completed.set()
            return value
        voice.synthesize = delayed
    else:
        original = voice.convert_private
        async def delayed(*args, **kwargs):
            time.sleep(.85)
            value = await original(*args, **kwargs)
            completed.set()
            return value
        voice.convert_private = delayed
    try:
        audio = await buffered_render(h, page)
        await asyncio.sleep(0)
        assert completed.is_set()
        assert audio is None and cache.snapshot()["entries"] == 0
        assert not h.app._owned_text_jobs
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["native", "buffered"])
async def test_cache_encoding_that_crosses_deadline_cannot_publish_new_entry(monkeypatch, route):
    from app.foundation import public_menu_audio
    encode = public_menu_audio.array
    encoded = asyncio.Event()

    def delayed_array(*args, **kwargs):
        if len(args) == 2:
            # A larger native PCM can take CPU time to serialize. Reproduce
            # scheduler stall specifically between validating and publishing.
            time.sleep(.85)
            encoded.set()
        return encode(*args, **kwargs)

    monkeypatch.setattr(public_menu_audio, "array", delayed_array)
    if route == "native":
        h, native, cache, sink = stream_setup()
        native.chunks = 1
        native.release.set()
        h.app.settings = replace(h.app.settings, playback_timeout_s=.75)
        try:
            result = await request_menu(h)
            assert encoded.is_set()
            assert result["reason"] == "scene_menu_audio_failed"
            assert not sink.tasks and not sink.frames and not h.played
            assert cache.snapshot()["entries"] == 0
        finally:
            await close_stream(h, native, sink)
    else:
        h, voice, cache, page = buffered_setup()
        h.app.audio.owned_render_timeout_s = .75
        try:
            assert await buffered_render(h, page) is None
            assert encoded.is_set()
            assert cache.snapshot()["entries"] == 0
        finally:
            await h.close()
