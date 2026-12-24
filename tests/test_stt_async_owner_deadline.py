"""A recognizer cannot hold an ingress lease hostage by ignoring cancellation.

Synthetic PCM/pipeline, no model, device or private data.
"""
import asyncio
from dataclasses import replace

import pytest

from app.foundation.s2s import LocalS2SPipeline, EnergyVADAdapter, S2SConfig, STTResult
from test_barge_in_minimum_speech import Conversation, setup, feed_frames, end_speech, VOICE


class StubbornRecognizer:
    def __init__(self):
        self.release = asyncio.Event()
        self.started = []
        self.cancelled_flags = []

    async def transcribe(self, audio, cancelled):
        self.started.append(audio.token)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled_flags.append(cancelled())
            await self.release.wait()
        return STTResult("stale fixture", .99, 0.1)


@pytest.mark.asyncio
async def test_uncooperative_decoder_has_bounded_deadline_and_retains_capacity():
    pipeline, conversation, _, ctx = setup(active=False, config=S2SConfig(
        stt_timeout_s=.05, min_speech_ms=200))
    provider = pipeline.recognizer = StubbornRecognizer()
    pending = []
    try:
        # Distinct sessions own two decodes even after both deadlines.
        for sid in ("one", "two"):
            context = replace(ctx, session_id=sid)
            result = await pipeline.feed_audio(sid, VOICE * 12 + (0.,) * (512 * 8),
                                               context, wait_for_turn=False)
            pending.append(result.pending)
            done, _ = await asyncio.wait({result.pending},timeout=.25)
            assert result.pending in done, "provider ignored cancellation and held the ingress deadline"
            assert result.pending.result().ingress_status == "stt_failure"
        # Stuck jobs own capacity until real retirement; no third provider task.
        context = replace(ctx, session_id="three")
        result = await pipeline.feed_audio("three", VOICE * 12 + (0.,) * (512 * 8),
                                           context, wait_for_turn=False)
        pending.append(result.pending)
        assert (await asyncio.wait_for(result.pending,.25)).ingress_status == "stt_busy"
        assert len(provider.started) == 2 and not conversation.turns
        assert pipeline.native_worker_snapshot() == {
            "active_jobs": 2, "retired_jobs": 2, "queued_jobs": 0, "job_limit": 2}
    finally:
        provider.release.set()
        await asyncio.gather(*[task for task in pending if task is not None],
                             *getattr(pipeline,"_recognizer_jobs",()),return_exceptions=True)
    assert pipeline.native_worker_snapshot()["active_jobs"] == 0
    assert provider.cancelled_flags == [True, True] and not conversation.turns


@pytest.mark.asyncio
async def test_revoked_decode_cannot_route_old_transcript_even_before_deadline():
    pipeline, conversation, _, ctx = setup(active=False, config=S2SConfig(stt_timeout_s=1.))
    provider = pipeline.recognizer = StubbornRecognizer()
    result = await pipeline.feed_audio("s", VOICE * 12 + (0.,) * (512 * 8),
                                       ctx, wait_for_turn=False)
    while not provider.started:
        await asyncio.sleep(0)
    cancel = asyncio.create_task(pipeline.cancel_output("s"))
    try:
        done, _ = await asyncio.wait({cancel}, timeout=.25)
        assert cancel in done, "barge-in waits for cancelled recognition"
        assert not conversation.turns
    finally:
        provider.release.set()
        await asyncio.gather(cancel,result.pending,
                             *getattr(pipeline,"_recognizer_jobs",()),return_exceptions=True)
    assert provider.cancelled_flags == [True]
    assert not conversation.turns, "a revoked provider result crossed into the model"


@pytest.mark.asyncio
async def test_retired_asr_blocks_maintenance_even_after_real_turn_deadline():
    from app.foundation.api import build_application
    from app.foundation.config import Settings
    app,*_ = build_application(settings=Settings(profile="mock"),background_scheduler=False)
    pipeline=app.s2s_audio
    pipeline.config=replace(pipeline.config,stt_timeout_s=.05,min_speech_ms=200,vad_silence_ms=200)
    pipeline.vad=EnergyVADAdapter()
    provider=pipeline.recognizer=StubbornRecognizer()
    ctx=setup(active=False)[-1]
    result=None
    try:
        assert not app.maintenance_busy()
        result=await pipeline.feed_audio("s",VOICE * 12 + (0.,) * (512 * 8),
                                         ctx,wait_for_turn=False)
        await asyncio.wait_for(result.pending,.3)
        assert not pipeline.pending_tasks
        assert app.maintenance_busy()
        assert app.resource_snapshot()["asr_async_owners"]["retired_jobs"] == 1
    finally:
        provider.release.set()
        await asyncio.gather(*getattr(pipeline,"_recognizer_jobs",()),return_exceptions=True)
        if result is not None:
            await asyncio.gather(result.pending,return_exceptions=True)
        await app._cleanup_session_resources("s")
    assert pipeline.native_worker_snapshot()["retired_jobs"] == 0
    assert not app.maintenance_busy()


@pytest.mark.asyncio
@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), True, 2.0, "0.99", 10**400])
async def test_invalid_provider_confidence_cannot_authorize_direct_model_turn(confidence):
    pipeline, conversation, _, ctx = setup(active=False)
    class Recognizer:
        async def transcribe(self, audio, cancelled):
            return STTResult("Поговорим про звёзды.", confidence, .1)
    pipeline.recognizer=Recognizer()
    result=await pipeline.feed_audio("s",VOICE * 12 + (0.,) * (512 * 8),ctx)
    assert result.ingress_status == "stt_unknown"
    assert result.stt.confidence == 0.0 and result.stt.unknown
    assert not conversation.turns


@pytest.mark.asyncio
async def test_invalid_confidence_keeps_text_for_independent_native_safety_only():
    from test_open_chat_floor_pcm import opened, speech, silence
    async with opened(output=False) as (h, stand):
        class Recognizer:
            async def transcribe(self, audio, cancelled):
                return STTResult("Мне трудно дышать", float("nan"), float("nan"),
                                 metadata=["invalid metadata"])
        h.app.s2s_audio.recognizer=Recognizer()
        await speech(stand,12)
        await silence(h,stand)
        assert h.state.mode=="safety_stop" and h.state.support_alert_kind=="urgent_safety"
