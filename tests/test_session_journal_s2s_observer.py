"""Optional private observation of real queues; synthetic PCM, no journal I/O."""
import asyncio
import json

import pytest

from app.foundation.config import Settings
from app.foundation.s2s import (
    AudioChunk, AudioSynthesisQueue, BoundedConversationEngine,
    CancellationController, ConversationContext, MockLLMProvider,
    MockPlaybackController, PipelineMetrics, RVCProvider, S2SConfig,
)
from app.foundation.validation import ValidationDecision


TEXT = "В лесу сидит белка."


class TinyTTS:
    async def synthesize(self, text, token, cancelled):
        return AudioChunk((.1, .2), 16000, token)


class NativeTTS:
    provider_name = "shtorm_ru"

    def __init__(self, fail=False):
        self.fail, self.inputs = fail, []

    async def synthesize_audio_stream(self, text, token, cancelled, *, first_chunk):
        self.inputs.append(text)
        yield AudioChunk((.1, .2), 16000, token)
        if self.fail:
            raise RuntimeError("synthetic native failure")


class Playback(MockPlaybackController):
    def __init__(self):
        super().__init__()
        self.dispatched = []

    async def play(self, audio):
        self.dispatched.append(audio)
        await super().play(audio)


def context():
    return ConversationContext("observer-test", "canonical_product", "support_intake",
        ("__all__",), ("diagnosis",), 10, 120, 2)


def engine(observer=None, *, tts=None, model=None):
    return BoundedConversationEngine(
        model or MockLLMProvider([f"<say>{TEXT}</say>"]), tts or TinyTTS(),
        RVCProvider(), Playback(), settings=Settings(profile="mock", voice_conversion="off"),
        allow_quick_replies=False, output_observer=observer)


@pytest.mark.asyncio
async def test_validated_native_text_is_observed_verbatim_before_provider_preparation(monkeypatch, caplog):
    import app.foundation.s2s as s2s
    observed, tts = [], NativeTTS()
    e = engine(observed.append, tts=tts)
    monkeypatch.setattr(s2s, "prepare_provider_tts_text", lambda provider, text: "provider: " + text)
    result = await e.run_text_turn("Расскажи о лесе.", context())
    assert result.chunks == (TEXT,) and not result.fallback_reason
    assert [item["state"] for item in observed] == ["planned", "dispatch_started", "completed"]
    assert tts.inputs == ["provider: " + TEXT]
    assert all(item["text"] == TEXT and item["kind"] == "output" and item["source"] == "dialogue"
               and item["session_id"] == "observer-test" and item["chunk_index"] == 0 for item in observed)
    assert len({(item["turn_id"], item["token"]) for item in observed}) == 1
    assert TEXT not in caplog.text
    assert TEXT not in json.dumps(list(e.metrics.events), ensure_ascii=False)
    assert TEXT not in json.dumps(list(e.metrics.chunk_traces), ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["semantic", "unsafe"])
async def test_rejected_model_output_never_crosses_observer(blocked):
    observed = []
    raw = "Прими таблетку." if blocked == "unsafe" else TEXT
    e = engine(observed.append, model=MockLLMProvider([f"<say>{raw}</say>"]))
    if blocked == "semantic":
        async def deny(*args, **kwargs):
            return ValidationDecision("block", False, "synthetic_block", 1., "synthetic")
        e.response_validator.validate = deny
    result = await e.run_text_turn("Расскажи о лесе.", context())
    assert result.fallback_reason and not result.chunks
    assert not observed and not e.playback.played


@pytest.mark.asyncio
async def test_queued_and_processing_chunks_cancel_once_before_playback():
    entered = asyncio.Event()
    class HeldTTS(TinyTTS):
        async def synthesize(self, *args):
            entered.set()
            await asyncio.Event().wait()
    observed = []
    cancel, config = CancellationController(), S2SConfig()
    q = AudioSynthesisQueue(HeldTTS(), RVCProvider(), MockPlaybackController(), cancel,
        config, PipelineMetrics(), voice_mode="off", output_observer=observed.append)
    token = cancel.start("observer-test")
    await q.start("observer-test", token)
    await q.submit(TEXT)
    await asyncio.wait_for(entered.wait(), 1)
    await q.submit("Вторая синтетическая реплика.")
    await q.abort("observer-test")
    await q.abort("observer-test")
    assert [item["state"] for item in observed if item["chunk_index"] == 0] == ["planned", "cancelled"]
    assert [item["state"] for item in observed if item["chunk_index"] == 1] == ["planned", "cancelled"]
    assert not q.playback.played and not q._observer_texts


@pytest.mark.asyncio
async def test_partial_native_failure_keeps_observed_text_when_final_turn_has_no_chunks():
    observed = []
    e = engine(observed.append, tts=NativeTTS(fail=True))
    result = await e.run_text_turn("Расскажи о лесе.", context())
    assert result.fallback_reason and not result.chunks
    assert e.playback.dispatched
    assert [item["state"] for item in observed] == ["planned", "dispatch_started", "failed"]
    assert all(item["text"] == TEXT for item in observed)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_observer_failure_cannot_break_or_cancel_voice(error):
    observed = []
    def failing(item):
        observed.append(item["state"])
        raise error("synthetic observer failure")
    e = engine(failing)
    result = await e.run_text_turn("Расскажи о лесе.", context())
    assert result.chunks == (TEXT,) and not result.fallback_reason and e.playback.played
    assert observed == ["planned", "dispatch_started", "completed"]


@pytest.mark.asyncio
async def test_queue_captures_observer_and_next_turn_gets_a_distinct_identity():
    entered, release = asyncio.Event(), asyncio.Event()
    async def lifecycle(session_id, phase, **details):
        if phase == "processing":
            entered.set()
            await release.wait()
    old, new = [], []
    e = engine(old.append)
    e.lifecycle_hook = lifecycle
    pending = asyncio.create_task(e.run_text_turn("Расскажи о лесе.", context()))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert not e.active_queues, "Binding precedes the first asynchronous turn boundary"
        e.output_observer = new.append
        release.set()
        await pending
        assert old and not new
        e.llm = MockLLMProvider([f"<say>{TEXT}</say>"])
        await e.run_text_turn("Расскажи о лесе.", context())
        assert new and old[0]["turn_id"] != new[0]["turn_id"]
        assert old[0]["token"] != new[0]["token"]
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_per_turn_observer_overrides_global_and_can_explicitly_disable_it():
    global_events, visit_events = [], []
    e = engine(global_events.append)
    result = await e.run_text_turn("Расскажи о лесе.", context(), output_observer=visit_events.append)
    assert result.chunks == (TEXT,) and visit_events and not global_events
    e.llm = MockLLMProvider([f"<say>{TEXT}</say>"])
    result = await e.run_text_turn("Расскажи о лесе.", context(), output_observer=False)
    assert result.chunks == (TEXT,) and not global_events
    trusted = []
    result = await e.speak_text("observer-test", TEXT, output_observer=trusted.append)
    assert result.chunks == (TEXT,)
    assert [item["state"] for item in trusted] == ["planned", "dispatch_started", "completed"]
    assert not global_events


@pytest.mark.asyncio
async def test_disabled_queue_retains_no_observer_text_state_or_extra_tasks():
    entered, release = asyncio.Event(), asyncio.Event()
    class HeldTTS(TinyTTS):
        async def synthesize(self, *args):
            entered.set()
            await release.wait()
            return await super().synthesize(*args)
    e = engine(tts=HeldTTS())
    pending = asyncio.create_task(e.run_text_turn("Расскажи о лесе.", context()))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        q = e.active_queues["observer-test"]
        assert e.output_observer is None and q._output_observer is None and q._observer_texts is None
        assert not any("observer" in task.get_name() for task in asyncio.all_tasks()
                       if task not in {pending, q.worker, asyncio.current_task()})
        release.set()
        assert (await pending).chunks == (TEXT,)
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
