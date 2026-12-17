"""Fake recognition on actual native PCM callback: timeout cannot publish text."""
import asyncio
from dataclasses import replace
import time

import pytest

from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.s2s import STTResult
from test_open_chat_floor_pcm import completions, frames, opened, speech, sync_sequence

pytestmark = pytest.mark.asyncio
URGENT = "Мне трудно дышать"
WEATHER = "Мишка, какая сегодня погода?"
_TIMEOUT_S = .09


async def replay(kind, text):
    async with opened(output=False) as (h, stand):
        pipeline = h.app.s2s_audio
        pipeline.config = replace(pipeline.config, stt_timeout_s=_TIMEOUT_S)
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        asr_started = asyncio.Event()
        release = asyncio.Event()
        visits, cancellation_flags, checked, journal_text_seen, updates = [], [], [], [], []
        classify = h.app.safety_classifier.classify
        journal_asr = h.app._journal_asr

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                visits.append(len(chunk.samples))
                asr_started.set()
                if kind == "blocked_loop":
                    # With no await the loop's timer cannot run yet.
                    time.sleep(_TIMEOUT_S + .025)
                    cancellation_flags.append(cancelled())
                else:
                    try:
                        if kind != "early":
                            await release.wait()
                    except asyncio.CancelledError:
                        cancellation_flags.append(cancelled())
                        if kind != "resistant":
                            raise
                return STTResult(text, .99, 0.)

        async def observed_classify(value, **kwargs):
            checked.append(value)
            return await classify(value, **kwargs)

        def observed_journal(sid, result, **kwargs):
            if result.stt is not None and result.stt.text.strip():
                journal_text_seen.append(True)
            return journal_asr(sid, result, **kwargs)

        async def updated(_, data):
            updates.append(data.get("reason"))

        pipeline.recognizer = Recognizer()
        h.app.safety_classifier.classify = observed_classify
        h.app._journal_asr = observed_journal
        h.app.audio_update_hook = updated

        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(asr_started.wait(), 2.)
            if kind == "hangup":
                sync_sequence(h, stand)
                await h.send("HandsetPlaced")
        finally:
            try:
                await asyncio.wait_for(completions(h), 3.)
            finally:
                release.set()
        snapshot = monitor.snapshot()
        return (visits, cancellation_flags, checked, journal_text_seen, updates,
            (snapshot["alert"] or {}).get("kind"))


@pytest.mark.parametrize("kind", ["resistant", "blocked_loop"])
@pytest.mark.parametrize("text", [URGENT, WEATHER])
async def test_expired_transcript_cannot_reach_safety_routing_or_journal(kind, text):
    calls, cancelled, checked, journal, updates, alert = await replay(kind, text)
    assert len(calls) == 1 and calls[0] > 0
    assert (cancelled, checked, journal, alert) == ([True], [], [], None)
    assert not {"urgent_safety", "typed_info_requested", "dialogue_turn"}.intersection(updates)


@pytest.mark.parametrize(("text", "expected", "alert"), [
    (URGENT, "urgent_safety", "urgent_safety"),
    (WEATHER, "typed_info_requested", None),
])
async def test_timely_speech_is_classified_and_routed(text, expected, alert):
    calls, cancelled, checked, journal, updates, actual_alert = await replay("early", text)
    assert len(calls) == 1 and not cancelled
    assert checked == [text] and journal == [True] and updates == [expected]
    assert actual_alert == alert


@pytest.mark.parametrize("kind", ["cooperative", "hangup"])
async def test_cooperative_timeout_or_hangup_does_not_publish_a_transcript(kind):
    calls, cancelled, checked, journal, updates, alert = await replay(kind, URGENT)
    assert len(calls) == 1 and len(cancelled) == 1
    assert not checked and not journal and alert is None
    assert "urgent_safety" not in updates
