"""Synthetic HID, UART and PCM. No physical device or operator delivery."""
import asyncio

import pytest

from test_conversation_catalogue_gateway import track_bound_requests
from test_home_mixed_help_confidence import ConfidenceRecognizer, SPEECH, SILENCE, pcm
from test_pickup_owner_page_two import enabled, lease, phone


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("prompt", ["DIALOGUE_RETURN", "CLINIC_INTRO"])
async def test_dialogue_terminal_restores_listening_after_a_chooser(tmp_path, monkeypatch, failed, prompt):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        requests = track_bound_requests(h)
        await edge(0, False)
        await h.done()
        if prompt == "DIALOGUE_RETURN":
            await tap(6)
            await h.done()
            await advance(1.)
            await pcm(h, "Хочу поиграть", .99)
            assert requests == [("Хочу поиграть", "open_catalog", "games")]
            assert h.state.mode == "game_menu" and h.state.active_audio_id == "MENU_GAME"
        else:
            await tap(4)
            assert h.state.mode == "support_menu"
        old = lease(h)
        dispatched = []
        original = h.app.audio.play_pcm_owned

        def output(handle, audio):
            dispatched.append(handle.response_id)
            if failed:
                raise OSError("synthetic output unavailable")
            return original(handle, audio)

        monkeypatch.setattr(h.app.audio, "play_pcm_owned", output)
        assert old
        await tap(7 if prompt == "DIALOGUE_RETURN" else 1)
        assert dispatched == [prompt]
        assert h.state.mode == "bear_dialogue" and not h.app._game_callers
        if not failed:
            assert h.state.active_audio_id == prompt
            assert h.app.led.effect_snapshot()["phase"] == "output"
            await h.done()
        assert not h.state.active_audio_id and not lease(h)
        assert (await h.done(old))["reason"] == "stale_exhibition_audio_completion"
        await advance(1.)
        assert h.stand._headless_audio_accepting()
        assert h.app.runtime_status["dialogue_lighting_phase"] == "listening"
        assert h.app.led.effect_snapshot()["phase"] == "listening"


async def test_help_repeat_survives_old_deadline_and_recovers_after_own_timeout(tmp_path):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        async def expire(owner):
            await h.app._audio_playback_watchdog(
                "stand", owner["content_id"], owner["token"], owner["playback_id"],
                owner["playback_lease"], owner["generation"], 0.)

        await edge(0, False)
        await h.done()
        await tap(5)
        old = lease(h)
        assert old["content_id"] == "HELP_INTRO" and enabled(h) == [7]
        await advance(.5)
        await tap(5)
        assert old == lease(h)
        await h.done()
        assert enabled(h) == [5, 7]
        await advance(.5)
        await tap(5)
        current = lease(h)
        watchdog = h.app._audio_timeout_tasks["stand"]
        assert current["content_id"] == old["content_id"]
        assert current["playback_lease"] != old["playback_lease"]
        await expire(old)
        assert (await h.done(old))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == current and h.app._audio_timeout_tasks["stand"] is watchdog
        assert not watchdog.done()
        await advance(1.)
        await expire(current)
        assert not lease(h) and h.state.mode == "wellbeing_check"
        assert enabled(h) == [5, 7] and h.state.audio_failure_code == "wellbeing_audio_unavailable"
        await tap(5)
        assert lease(h)["content_id"] == "HELP_INTRO"
        assert lease(h)["playback_lease"] != current["playback_lease"]
        await tap(7)
        assert h.state.mode == "root_menu" and not h.stand.operator.snapshot()["alert"]


async def test_decoded_previous_visit_cannot_interrupt_new_ring(tmp_path, monkeypatch):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        await edge(0, False)
        await h.done()
        await tap(6)
        old = lease(h)
        await h.done()
        await advance(1.)
        decoded, release = asyncio.Event(), asyncio.Event()
        recognizer = ConfidenceRecognizer("Позови взрослого", .99)
        ingress = h.app.s2s_audio
        ingress.recognizer = recognizer
        feed = ingress.feed_audio

        async def delayed(*args, **kwargs):
            result = await feed(*args, **kwargs)
            assert result.stt.text == recognizer.text
            decoded.set()
            await release.wait()
            return result

        monkeypatch.setattr(ingress, "feed_audio", delayed)
        guard = h.stand._audio_owner_guard("stand", physical=True)
        pending = asyncio.create_task(h.app.receive_audio_async(
            "stand", SPEECH + SILENCE, 1, _ingress_guard=guard))
        try:
            await asyncio.wait_for(decoded.wait(), 2)
            assert recognizer.calls == 1
            await edge(0, True)
            assert not h.state and not guard.lifecycle_current()
            await advance(.5)
            await edge(0, False)
            new = lease(h)
            assert new["content_id"] == "WELCOME_RING" and new["generation"] != old["generation"]
            release.set()
            result = await asyncio.wait_for(pending, 2)
            assert result["reason"] == "stale_session_generation" and not result["outputs"]
            assert (await h.done(old))["reason"] == "stale_exhibition_audio_completion"
            assert h.state.mode == "voice_welcome" and lease(h) == new
            assert not h.stand.operator.snapshot()["alert"]
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
