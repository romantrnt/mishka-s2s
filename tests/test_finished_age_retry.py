"""Fresh second age answer finishing before PHRASE_075 ends.

No live microphone or service. The physical adapter consumes PCM frames;
the recognizer alone receives a scripted answer.
"""

import asyncio

import pytest

from app.foundation.s2s import STTResult
from test_age_retry_capture_continuity import (
    age_capture, complete, completions, finish_age, rejected_attempt, started,
)
from test_headless_capture_discontinuity import frames


async def playing(h, stand, entered, release, *, prefix=.0078125, start=True):
    ingress, original, fresh = await rejected_attempt(h, stand, entered, release, prefix=prefix)
    assert not original() and fresh()
    if start:
        h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        await started(h)
    return ingress, original, fresh


async def endpoint(stand, entered):
    await frames(stand, .25, 12)
    await frames(stand, 0., 18)
    await asyncio.wait_for(entered[1].wait(), 2)


def confidence(h, value):
    previous = h.app.s2s_audio.recognizer.transcribe

    async def transcribe(*args, **kwargs):
        out = await previous(*args, **kwargs)
        return STTResult(out.text, value, 0.)

    h.app.s2s_audio.recognizer.transcribe = transcribe


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, years", [
    ("Мне пять", 5), ("Шесть лет мне", 6), ("7", 7), ("Мне семнадцать", 17),
])
@pytest.mark.parametrize("phase", ["queued", "playing", "completed"])
@pytest.mark.parametrize("prefix", [0., .0078125, .125])
async def test_same_age_retry_keeps_a_complete_second_answer(phase, answer, years, prefix):
    async with age_capture("не уверен", answer) as (h, stand, seen, results, entered, release):
        _, original, _ = await playing(h, stand, entered, release, prefix=prefix, start=phase != "queued")
        expired = dict(h.app._active_audio[h.sid])
        if phase == "completed":
            await complete(h, stand)
        await finish_age(h, stand)
        assert not original() and len(seen) == 2
        assert results == ["exhibition_age_unrecognized", "exhibition_age_selected"]
        assert h.state.reported_age == years and h.state.active_audio_id == "PHRASE_107"
        assert not h.state.support_alert_kind
        followup = h.state.playback_lease
        h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        await h.send("AudioCompleted", {**expired, "response_id": "PHRASE_075"})
        assert h.state.playback_lease == followup and h.state.reported_age == years


@pytest.mark.asyncio
@pytest.mark.parametrize("conf", [.12, .558, .94])
async def test_completed_result_does_not_open_a_fresh_audio_window(conf):
    async with age_capture("не уверен", "Мне пять", held=(0, 1)) as (h, stand, seen, results, entered, release):
        ingress, rejected, _ = await playing(h, stand, entered, release)
        confidence(h, conf)
        await endpoint(stand, entered)
        assert not rejected() and h.state.active_audio_id == "PHRASE_075"
        assert ingress._canonical_private_owner is None and not ingress.active
        assert not stand._headless_audio_accepting()
        # Simulate a third sound. No extra capture or submitted turn.
        await frames(stand, .35, 12)
        await frames(stand, 0., 18)
        assert len(seen) == 2 and ingress.speech_confirmations == 2
        assert not stand._headless_audio_accepting()
        release[1].set()
        await completions(h)
        assert not h.state.support_alert_kind
        if conf == .12:
            assert h.state.reported_age is None and "exhibition_age_selected" not in results
        else:
            assert h.state.reported_age == 5
            assert results.count("exhibition_age_selected") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", [
    "capture_gap", "frontend_unready", "capture_loss", "frontend_swap", "hid", "lighting", "generation",
    "profile", "failed", "new_ingress", "new_question", "hangup", "new_visit", "button", "replacement",
    "usb_unbound", "idle", "stale_node",
])
async def test_finished_age_still_loses_to_a_real_boundary(boundary):
    async with age_capture("не уверен", "Мне пять", held=(0, 1)) as (h, stand, _, results, entered, release):
        await playing(h, stand, entered, release)
        await endpoint(stand, entered)
        h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        if boundary == "capture_gap":
            stand.native_echo.resets += 1
        elif boundary == "frontend_unready":
            stand.native_echo.ready = False
        elif boundary == "capture_loss":
            stand._headless_audio_dropped += 1
        elif boundary == "frontend_swap":
            stand.native_echo = type(stand.native_echo)()
        elif boundary == "hid":
            stand._hid_generation = getattr(stand, "_hid_generation", 0) + 1
        elif boundary == "lighting":
            stand._lighting_fault_generation = getattr(stand, "_lighting_fault_generation", 0) + 1
        elif boundary == "generation":
            stand._capture_generation = getattr(stand, "_capture_generation", 0) + 1
        elif boundary == "profile":
            gens = h.app._profile_context_generations
            gens[h.sid] = gens.get(h.sid, 0) + 1
        elif boundary == "failed":
            await complete(h, stand, failed=True)
        elif boundary == "new_ingress":
            h.app.s2s_audio.close_capture(h.sid)
        elif boundary == "new_question":
            await h.app.session_action(h.sid, "skip_interview", ownership_guard=lambda: True)
            assert h.state.mode != "exhibition_age_selection"
        elif boundary in {"hangup", "new_visit"}:
            await h.send("HandsetPlaced")
            if boundary == "new_visit":
                await h.name()
        elif boundary == "button":
            await h.button(7)
            await h.release(7)
            assert h.state.reported_age == 7
        elif boundary == "replacement":
            old = h.state.playback_lease
            await h.send("SpeechReceived", text="не уверен")
            assert h.state.playback_lease != old
        elif boundary == "usb_unbound":
            stand._usb = True
            stand._audio_bound = False
        elif boundary == "idle":
            h.state.interaction_idle = True
        else:
            assert boundary == "stale_node"
            h.app.sessions.get(h.sid).current_node = "exhibition_name_capture"
        release[1].set()
        await completions(h)
        assert "exhibition_age_selected" not in results
        if boundary == "hangup":
            assert h.sid not in h.app.canonical_runtime.sessions
        else:
            assert h.state.reported_age == (7 if boundary == "button" else None)
            assert not h.state.support_alert_kind
        if boundary == "usb_unbound":
            stand._usb = False


@pytest.mark.asyncio
@pytest.mark.parametrize("spoken, expected_alert", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
    ("Я не знаю", None),
    ("Мне пять или шесть", None),
    ("Не семь", None),
])
async def test_endpoint_never_guesses_an_age_or_swallows_direct_help(spoken, expected_alert):
    async with age_capture("не уверен", spoken) as (h, stand, _, results, entered, release):
        h.app.technical_state_observer = stand.operator.observe
        h.app.technical_reset_observer = stand.operator.session_reset
        await playing(h, stand, entered, release)
        await finish_age(h, stand)
        assert h.state.reported_age is None and "exhibition_age_selected" not in results
        assert h.state.support_alert_kind == expected_alert
        snapshot = stand.operator.snapshot()
        if expected_alert:
            assert results[-1] == expected_alert
            assert snapshot["alert"]["kind"] == expected_alert
            assert len([i for i in snapshot["items"] if i["kind"] == "alert_opened"]) == 1
        else:
            assert not snapshot["alert"]
