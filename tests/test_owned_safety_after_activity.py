"""An admitted possible disclosure survives a verified activity transition."""

import pytest

from clinical_menu_guide_helpers import complete, key, playback_started, scene
from test_menu_safety_successor import two_turns


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
@pytest.mark.parametrize("speech,reason", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Позови пожалуйста медсестру мне нужна помощь", "help_requested"),
])
@pytest.mark.parametrize("origin,command,first_reason", [
    ("games", "Один", "game_started"),
    ("story_ready", "Один", "personal_story_ready"),
    ("story_ready", "Мишка, вернись в главное меню", "voice_main_menu"),
])
async def test_owned_pcm_successor_after_any_activity_safety_boundary(origin, command, first_reason, speech, reason, partial):
    async with scene("ready" if origin == "games" else origin) as (h, stand):
        if origin == "games":
            await key(h, stand, 1)
            for _ in range(5):
                if not h.state.active_audio_id:
                    break
                await playback_started(h)
                await complete(h, stand)
        updates, operator = await two_turns(
            h, stand, command, speech, partial=partial, expected_first=first_reason)
        assert updates == [first_reason, reason]
        assert h.state.mode == "safety_stop"
        assert operator["alert"]["kind"] == reason
        assert not operator["alert"]["delivery_confirmed"]
        assert len([i for i in operator["items"] if i["kind"] == "alert_opened"]) == 1



@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
async def test_safety_check_reaches_monitor_while_new_story_prepare_remains_blocked(monkeypatch, partial):
    import asyncio
    from app.foundation.operator_monitor import OperatorMonitor
    from clinical_menu_guide_helpers import STTResult, completions, frames, sync_sequence
    from test_menu_safety_successor import wait_for

    async with scene("story_ready") as (h, stand):
        sync_sequence(h, stand)
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        first_asr, story_entered, release_story = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        class ASR:
            async def transcribe(self, audio, cancelled):
                calls.append(len(audio.samples))
                if len(calls) == 1:
                    await first_asr.wait()
                    return STTResult("Один", .99, 0., False)
                await story_entered.wait()
                return STTResult("Мне трудно дышать", .99, 0., False)

        async def prepare(*args, **kwargs):
            story_entered.set()
            await release_story.wait()
            return None

        monkeypatch.setattr(h.app, "_prepare_personal_story", prepare)
        h.app.s2s_audio.recognizer = ASR()
        try:
            await frames(stand, .2, 12)
            await frames(stand, 0., 18)
            await frames(stand, .27, 6 if partial else 12)
            if not partial:
                await frames(stand, 0., 18)
                assert h.sid in h.app.s2s_audio._background_queued
            first_asr.set()
            await asyncio.wait_for(story_entered.wait(), 2.)
            if partial:
                await frames(stand, .21, 6)
                await frames(stand, 0., 18)
            await wait_for(lambda: bool(monitor.snapshot()["alert"]))
            assert len(calls) == 2 and not release_story.is_set()
            assert h.state.mode == "safety_stop"
            assert monitor.snapshot()["alert"]["kind"] == "urgent_safety"
        finally:
            first_asr.set()
            release_story.set()
            await asyncio.wait_for(completions(h), 5.)


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["back", "hangup", "profile", "echo"])
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
async def test_after_decode_back_cannot_hide_safety_but_revocation_still_applies(monkeypatch, boundary, partial):
    import asyncio
    from app.foundation.operator_monitor import OperatorMonitor
    from clinical_menu_guide_helpers import STTResult, completions, frames, sync_sequence
    from test_menu_safety_successor import wait_for

    async with scene("ready") as (h, stand):
        sync_sequence(h, stand)
        receipt, release, go = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        real_safety = h.app.safety_classifier.classify

        class ASR:
            async def transcribe(self, audio, cancelled):
                calls.append(len(audio.samples))
                if len(calls) == 1:
                    await go.wait()
                    return STTResult("Сказки", .99, 0., False)
                return STTResult("Мне трудно дышать", .99, 0., False)

        async def delayed(text, **kwargs):
            if text == "Мне трудно дышать":
                receipt.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
            return await real_safety(text, **kwargs)

        monkeypatch.setattr(h.app.safety_classifier, "classify", delayed)
        h.app.s2s_audio.recognizer = ASR()
        cleanup = None
        try:
            await frames(stand, .19, 12)
            await frames(stand, 0., 18)
            await frames(stand, .26, 6 if partial else 12)
            if not partial:
                await frames(stand, 0., 18)
            go.set()
            if partial:
                await wait_for(lambda: h.state.mode == "fixed_story_menu" and
                               h.app.physical_safety_prefix(h.sid) is not None)
                await frames(stand, .21, 6)
                await frames(stand, 0., 18)
            await asyncio.wait_for(receipt.wait(), 2.)
            assert len(calls) == 2 and h.state.mode == "fixed_story_menu"
            if boundary == "back":
                generation = h.app.s2s_audio.generations.get(h.sid, 0)
                await key(h, stand, 7)
                assert h.state.mode == "root_menu"
                assert h.app.s2s_audio.generations.get(h.sid, 0) != generation
            elif boundary == "hangup":
                cleanup = asyncio.create_task(h.send("HandsetPlaced"))
                await wait_for(lambda: h.state.handset == "down")
            elif boundary == "profile":
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            else:
                stand.native_echo.resets += 1
        finally:
            go.set()
            release.set()
            if cleanup:
                await asyncio.wait_for(cleanup, 5.)
            await asyncio.wait_for(completions(h), 5.)
        operator = monitor.snapshot()
        assert bool(operator["alert"]) == (boundary == "back")
        if boundary == "back":
            assert h.state.mode == "safety_stop"
            assert operator["alert"]["kind"] == "urgent_safety"
            assert len([i for i in operator["items"] if i["kind"] == "alert_opened"]) == 1
