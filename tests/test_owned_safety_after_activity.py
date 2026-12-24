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
    import numpy as np
    from app.foundation.operator_monitor import OperatorMonitor
    from clinical_menu_guide_helpers import STTResult, completions, frames, sync_sequence
    from test_menu_safety_successor import wait_for

    async with scene("ready") as (h, stand):
        sync_sequence(h, stand)
        receipt, release, go = asyncio.Event(), asyncio.Event(), asyncio.Event()
        first_entered = asyncio.Event()
        calls, reasons = [], []
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        real_safety = h.app.safety_classifier.classify

        class ASR:
            async def transcribe(self, audio, cancelled):
                calls.append(np.array(audio.samples, copy=True))
                if len(calls) == 1:
                    first_entered.set()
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

        async def updated(_, result):
            reasons.append(result["reason"])

        monkeypatch.setattr(h.app.safety_classifier, "classify", delayed)
        h.app.audio_update_hook = updated
        h.app.s2s_audio.recognizer = ASR()
        cleanup = None
        try:
            await frames(stand, .19, 12)
            await frames(stand, 0., 18)
            # The first fake recognizer is held until the second physical
            # utterance has really been admitted. Identify its canonical owner
            # before adding any successor frames, regardless of CPU scheduling.
            await asyncio.wait_for(first_entered.wait(), 5.)
            first_owner, = h.app._audio_completions[h.sid]
            assert not first_owner.done() and len(calls) == 1
            owner = h.app.s2s_audio
            before = owner.generations.get(h.sid, 0)
            await frames(stand, .26, 6 if partial else 12)
            if partial:
                pipeline = owner.ingress[h.sid]
                origin = pipeline._canonical_private_owner
                assert pipeline.active and origin() and origin.capture_current()
            else:
                await frames(stand, 0., 18)
                queued = owner._background_queued[h.sid]
                assert queued._safety_review_owner[3] == "native_voice"
                assert queued._safety_review_owner[2]()
            assert len(calls) == 1 and not receipt.is_set()
            go.set()
            # This is a bounded fixture join, not a 2s product latency
            # assertion. ASR, canonical transition, cleanup and menu render
            # run before the physical prefix becomes current. Observe the
            # exact completion without cancelling it if the watchdog expires.
            done, _ = await asyncio.wait({first_owner}, timeout=5.)
            assert first_owner in done, "first canonical action did not settle"
            await first_owner
            assert reasons == ["voice_open_activity"]
            assert h.state.mode == "fixed_story_menu"
            assert owner.generations.get(h.sid, 0) == before + 1
            if partial:
                prefix = h.app.physical_safety_prefix(h.sid)
                assert owner.ingress[h.sid] is pipeline and pipeline.active
                assert prefix is pipeline._canonical_private_owner and prefix is not origin
                assert not prefix() and prefix.capture_lifetime() and prefix.lifecycle_current()
                await frames(stand, .21, 6)
                await frames(stand, 0., 18)
            else:
                assert queued._safety_review_generation == before + 1
            await asyncio.wait_for(receipt.wait(), 2.)
            assert len(calls) == 2 and h.state.mode == "fixed_story_menu"
            # Verify actual admitted PCM, not a new suffix later re-labelled
            # as the disclosure. Include the earlier prefix in both variants.
            voiced = calls[1][np.abs(calls[1]) > .01]
            expected = ([.26] * (6 * 512) + [.21] * (6 * 512) if partial else
                        [.26] * (12 * 512))
            np.testing.assert_allclose(voiced, expected, rtol=0., atol=.0001)
            assert not release.is_set() and not monitor.snapshot()["alert"]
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
        opened = [i for i in operator["items"] if i["kind"] == "alert_opened"]
        if boundary == "back":
            assert h.state.mode == "safety_stop"
            assert operator["alert"]["kind"] == "urgent_safety"
            assert len(opened) == 1
        else:
            survivor = h.app.canonical_runtime.sessions.get(h.sid)
            assert not opened
            if boundary == "hangup":
                assert survivor is None or (survivor.handset == "down" and survivor.mode != "safety_stop")
            else:
                assert survivor is not None and survivor.mode == "fixed_story_menu"
