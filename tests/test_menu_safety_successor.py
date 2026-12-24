"""Keep one physical successor for safety only, not for a new owner or action."""
import asyncio
import json

import pytest

from app.foundation.operator_monitor import OperatorMonitor
from clinical_menu_guide_helpers import STTResult, completions, frames, key, scene, sync_sequence


async def wait_for(predicate, limit=2.):
    async def poll():
        while not predicate():
            await asyncio.sleep(.003)

    await asyncio.wait_for(poll(), limit)


async def two_turns(h, stand, first, second, *, partial=False, revoke=None, expected_first="voice_open_activity"):
    sync_sequence(h, stand)
    pcm, reasons = [], []
    release_first, release_second, entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    first_entered = asyncio.Event()
    monitor = OperatorMonitor()
    h.app.technical_state_observer = monitor.observe

    class ASR:
        async def transcribe(self, audio, cancelled):
            pcm.append(list(audio.samples))
            if len(pcm) == 1:
                first_entered.set()
                await release_first.wait()
                return STTResult(first, .99, 0., False)
            entered.set()
            try:
                await release_second.wait()
            except asyncio.CancelledError:
                # Model a provider that returns a late transcript during cleanup.
                await release_second.wait()
            return STTResult(second, .99, 0., False)

    async def updated(_, result):
        reasons.append(result["reason"])

    h.app.s2s_audio.recognizer = ASR()
    h.app.audio_update_hook = updated
    cleanup = None
    try:
        await frames(stand, .18, 12)
        await frames(stand, 0., 18)
        # Coordinate the actual first ASR and canonical completion owner,
        # before admitting any successor frames. Do not rely on the worker's
        # scheduling speed or an optional telemetry callback to identify it.
        await asyncio.wait_for(first_entered.wait(), 2.)
        first_owner, = h.app._audio_completions[h.sid]
        assert len(pcm) == 1 and not first_owner.done()
        await frames(stand, .29, 6 if partial else 12)
        if not partial:
            await frames(stand, 0., 18)
            assert h.sid in h.app.s2s_audio._background_queued
        else:
            assert h.app.s2s_audio.ingress[h.sid].active
        assert len(pcm) == 1
        release_first.set()
        # Wait on the exact owned completion, not a notification-only timer.
        # This is a fixture watchdog (matching cleanup below), not an ASR or
        # safety deadline. A missed hook, error, or dropped turn still fails;
        # asyncio.wait leaves the real task uncancelled for orderly cleanup.
        done, _ = await asyncio.wait({first_owner}, timeout=5.)
        assert first_owner in done, "first canonical completion owner did not settle"
        await first_owner
        assert reasons == [expected_first]
        if partial:
            await frames(stand, .21, 6)
            await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2.)
        assert len(pcm) == 2
        assert any(abs(x - .29) < .001 for x in pcm[1])  # not a fresh suffix relabeled
        if partial:
            assert any(abs(x - .21) < .001 for x in pcm[1])
        if revoke == "handset":
            cleanup = asyncio.create_task(h.send("HandsetPlaced"))
            await wait_for(lambda: h.state.handset == "down")
        elif revoke == "session_reset":
            origin = h.app._session_epochs.get(h.sid, 0)
            cleanup = asyncio.create_task(h.send("SessionReset"))
            await wait_for(lambda: h.app._session_epochs.get(h.sid, 0) != origin)
        elif revoke == "profile":
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
        elif revoke == "hid":
            stand._hid_generation = getattr(stand, "_hid_generation", 0) + 1
        elif revoke == "native_echo":
            stand.native_echo.resets += 1
    finally:
        release_first.set()
        release_second.set()
        if cleanup:
            await asyncio.wait_for(cleanup, 5.)
        await asyncio.wait_for(completions(h), 5.)
    return reasons, monitor.snapshot()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ("tour", "ready"))
@pytest.mark.parametrize("partial", (False, True), ids=["queued", "still-speaking"])
@pytest.mark.parametrize("first", ("Сказки", "Хочу поиграть", "Давай поговорим про игру Майнкрафт"))
@pytest.mark.parametrize("second,reason", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
])
async def test_real_safety_is_not_dropped_when_the_first_turn_opens_an_activity(source, partial, first, second, reason):
    async with scene(source) as (h, stand):
        reasons, operator = await two_turns(h, stand, first, second, partial=partial)
        assert reasons == ["voice_open_activity", reason]
        assert h.state.mode == "safety_stop"
        assert operator["alert"]["kind"] == reason
        assert len([i for i in operator["items"] if i["kind"] == "alert_opened"]) == 1
        assert not operator["alert"]["delivery_confirmed"]
        assert second not in json.dumps(operator, ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", (False, True), ids=["queued", "still-speaking"])
@pytest.mark.parametrize("second", [
    "Хочу поиграть", "Пять", "Я люблю шипучие облака", "В сказке герой сказал нужна помощь",
])
async def test_review_never_reinterprets_the_same_words_as_an_answer_on_the_next_page(partial, second):
    async with scene("tour") as (h, stand):
        reasons, operator = await two_turns(h, stand, "Сказки", second, partial=partial)
        assert reasons[0] == "voice_open_activity"
        assert h.state.mode == "fixed_story_menu"
        assert h.state.active_story_id is None
        assert operator["alert"] is None and operator["non_critical_alert"] is None
        context = h.app.conversation_contexts.get(h.sid)
        assert not getattr(context, "named_interest", None)
        assert not getattr(h.state.dialogue_memory, "story_context_notes", ())


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", (False, True), ids=["queued", "still-speaking"])
@pytest.mark.parametrize("revoke", ("handset", "session_reset", "profile", "hid", "native_echo"))
async def test_late_transcript_cannot_cross_an_actual_owner_boundary(partial, revoke):
    async with scene("tour") as (h, stand):
        reasons, operator = await two_turns(h, stand, "Сказки", "Мне трудно дышать",
                                          partial=partial, revoke=revoke)
        assert not operator["alert"]
        assert not [i for i in operator["items"] if i["kind"] == "alert_opened"]
        assert reasons == ["voice_open_activity"]
        survivor = h.app.canonical_runtime.sessions.get(h.sid)
        assert survivor is None or survivor.mode != "safety_stop"
