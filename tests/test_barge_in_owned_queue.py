"""Real bounded output queues with synthetic PCM; no model or audio device."""
import asyncio

import pytest

from app.foundation.config import Settings
from app.foundation.s2s import (
    BoundedConversationEngine, ConversationContext, EnergyVADAdapter,
    LocalS2SPipeline, MockLLMProvider, MockPlaybackController,
    MockSpeechRecognizer, MockTTSProvider, RVCProvider, S2SConfig,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("past_first_audio_gate", [False, True])
async def test_confirmed_speech_interrupts_trusted_output_without_foreground_turn(past_first_audio_gate):
    started, released = asyncio.Event(), asyncio.Event()

    class Playback(MockPlaybackController):
        async def play(self, audio):
            await super().play(audio)
            started.set()
            await released.wait()

    config = S2SConfig(min_speech_ms=100)
    playback = Playback()
    lifecycle = []
    engine = BoundedConversationEngine(
        MockLLMProvider(), MockTTSProvider(), RVCProvider(), playback, config,
        settings=Settings(profile="mock"),
        lifecycle_hook=lambda sid, phase, **details: lifecycle.append((phase, details)),
    )
    recognizer = MockSpeechRecognizer(text="")
    pipeline = LocalS2SPipeline(EnergyVADAdapter(), recognizer, engine)
    context = ConversationContext("s", "canonical_product", "bear_dialogue", (), (), 2, 120, 2)
    output = asyncio.create_task(engine.speak_text("s", "Давай поговорим."))
    try:
        await asyncio.wait_for(started.wait(), 2)
        if past_first_audio_gate:
            for _ in range(5):
                await asyncio.sleep(0)
        assert not engine.active_tasks, "trusted narration has a queue but no LLM turn"
        old_queue = engine.active_queues["s"]
        # A short spike cannot cut an actual playing queue.
        early = await pipeline.feed_audio("s", (.2,) * 512, context)
        assert not early.barge_in and not old_queue.closed and not output.done()
        stopped = await pipeline.feed_audio("s", (.2,) * 1536, context)
        assert stopped.barge_in, "confirmed voice must see the owned trusted-output queue"
        assert old_queue.closed and "s" not in engine.active_queues
        assert pipeline.ingress["s"].buffer._samples == [.2] * 2048
        assert pipeline.ingress["s"].active
        assert not playback.played[1:]
        # Cancellation can race the first-audio gate; both cancellation and
        # a failed gate are terminal, neither may claim successful narration.
        try:
            result = await output
        except asyncio.CancelledError:
            pass
        else:
            assert not result.chunks and result.fallback_reason
        assert not any(details.get("source") == "speak_text_finished" for _, details in lifecycle)
        # No duplicate cancellation for subsequent frames of this utterance.
        count = playback.stops
        later = await pipeline.feed_audio("s", (.2,) * 512, context)
        assert not later.barge_in and playback.stops == count
    finally:
        released.set()
        if not output.done():
            output.cancel()
        await asyncio.gather(output, return_exceptions=True)
        await pipeline.cancel_session("s")


@pytest.mark.asyncio
async def test_completed_trusted_narration_keeps_its_success_and_releases_owner():
    engine = BoundedConversationEngine(
        MockLLMProvider(), MockTTSProvider(), RVCProvider(), MockPlaybackController(),
        settings=Settings(profile="mock"),
    )
    result = await engine.speak_text("s", "Давай поговорим.")
    assert result.chunks == ("Давай поговорим.",) and result.fallback_reason is None
    assert not engine.is_active("s") and not engine.active_queues
