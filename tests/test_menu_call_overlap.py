"""PCM segmentation must not discard an owned direct call in front of a question."""
import asyncio
import pytest
from app.foundation.operator_monitor import OperatorMonitor
from clinical_menu_guide_helpers import (
    STTResult, completions, frames, key, playback_started, scene, sync_sequence,
)


async def queued_turn(h, stand, first, last, *, partial=False, confidence=.99):
    sync_sequence(h, stand)
    calls, updates = [], []
    hold, entered = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            calls.append(len(audio.samples))
            entered.set()
            await hold.wait()
            score = confidence if len(calls) == 1 else .99
            return STTResult(first if len(calls) == 1 else last, score, 0., score < .5)

    async def updated(sid, result):
        updates.append(result["reason"])

    h.app.s2s_audio.recognizer = Recognizer()
    h.app.audio_update_hook = updated
    try:
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await frames(stand, .25, 6 if partial else 12)
        if not partial:
            await frames(stand, 0., 18)
            assert h.sid in h.app.s2s_audio._background_queued
        assert entered.is_set() and len(calls) == 1
    finally:
        hold.set()
        await asyncio.wait_for(completions(h), 5)
    if partial:
        await frames(stand, .25, 6)
        await frames(stand, 0., 18)
        await asyncio.wait_for(completions(h), 5)
    assert len(calls) == 2
    return updates


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["tour", "ready", "story"])
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
@pytest.mark.parametrize("first,last", [
    ("Мишка", "Что такое новая сказка?"),
    ("Мишка", "Что делает пятёрка?"),
    ("Мишка, ты меня слышишь?", "Про шестёрку"),
    ("Эй, Мишка!", "Что будет, если я нажму на четвёрку?"),
    ("Мишка", "Мишка!"),
])
async def test_direct_call_can_own_follow_up_but_not_preempt_speech(where, partial, first, last):
    async with scene(where) as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        n = len(h.render.texts)
        result = await queued_turn(h, stand, first, last, partial=partial)
        assert result == ["menu_guide_yields_to_speech", "story_menu_guide"]
        assert h.state.active_audio_id == "STORY_GUIDE"
        assert stand._pcm_owner_current(h.played[-1], None)
        assert len(h.render.texts) == n + 1
        assert monitor.snapshot()["alert"] is None
        if last == "Мишка!":
            assert "Я здесь" in h.render.texts[-1]
        if last == "Что делает пятёрка?":
            assert ("историю" if where == "story" else "выслушаю") in h.render.texts[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["tour", "story"])
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
@pytest.mark.parametrize("first,last,confidence", [
    ("Здравствуйте, Семён Геннадьевич", "Про пятёрку", .99),
    ("Мишка", "Про пятёрку", .12),
    ("Мишка, для чего кнопка пять?", "Что будет, если я нажму на шестёрку?", .99),
    ("Мишка, ты меня слышишь?", "Мама, а что делает пятёрка?", .99),
    ("Мишка", "Мама, привет, у тебя всё хорошо?", .99),
])
async def test_unaddressed_queued_audio_never_takes_over(where, partial, first, last, confidence):
    async with scene(where) as (h, stand):
        previous = h.state.playback_lease
        result = await queued_turn(h, stand, first, last, partial=partial, confidence=confidence)
        assert "story_menu_guide" not in result
        assert previous == h.state.playback_lease


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["tour", "story"])
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
@pytest.mark.parametrize("phrase,reason", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Всё, Мишка, пока, мне нужна помощь", "help_requested"),
    ("Мишка, что делает пятёрка? Мне нужна помощь", "help_requested"),
])
async def test_newer_request_always_wins(phrase, reason, where, partial):
    async with scene(where) as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        updates = await queued_turn(h, stand, "Мишка, ты меня слышишь?", phrase, partial=partial)
        assert updates == ["menu_guide_yields_to_speech", reason]
        assert h.state.mode == "safety_stop" and h.state.active_audio_id == "PHRASE_091"
        snap = monitor.snapshot()
        assert snap["alert"] and not snap["alert"]["adult_acknowledged"]
        assert len([i for i in snap["items"] if i["kind"] == "alert_opened"]) == 1
