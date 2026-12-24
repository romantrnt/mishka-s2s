"""Admitted physical voice safety under delayed ASR; all PCM and words synthetic."""
import asyncio

import pytest

from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.s2s import STTResult
from test_open_chat_floor_pcm import opened, speech, frames, completions, sync_sequence

pytestmark = pytest.mark.asyncio


def _attach_monitor(h):
    monitor = OperatorMonitor()
    h.app.technical_state_observer = monitor.observe
    return monitor


async def _wait_until(predicate):
    for _ in range(1000):
        if predicate():
            return
        await asyncio.sleep(.002)
    raise AssertionError("test fixture never reached the expected ownership boundary")


@pytest.mark.parametrize("old_words,expected", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
    ("Мишка, расскажи про динозавров", None),
    ("Мишка, погоди", None),
])
@pytest.mark.parametrize("boundary", ["same_visit", "aec_reset", "hangup"])
async def test_delayed_first_sentence_can_only_deliver_late_verified_safety(old_words, expected, boundary):
    async with opened() as (h, stand):
        monitor = _attach_monitor(h)
        entered, release = asyncio.Event(), asyncio.Event()
        calls, updates = [], []

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                index = len(calls)
                calls.append(len(chunk.samples))
                if index == 0:
                    entered.set()
                    await release.wait()
                    # The real Whisper provider checks cancellation before
                    # publishing its completed native decode. Same-visit
                    # safety must survive even a cooperative provider.
                    if cancelled():
                        raise asyncio.CancelledError
                    return STTResult(old_words, .99, 0.)
                return STTResult("Мишка, расскажи про роботов", .99, 0.)

        async def update(_sid, result): updates.append(result["reason"])
        h.app.s2s_audio.recognizer = Recognizer()
        h.app.audio_update_hook = update
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2.)
            await speech(stand, 12, .25)
            await frames(stand, 0., 25)
            # A newer ordinary event has already used the normal UART cursor.
            await _wait_until(lambda: "uart_audio" in h.state.last_sequence_by_source)
            cursor = h.state.last_sequence_by_source["uart_audio"]
            if boundary == "aec_reset":
                stand.native_echo.resets += 1
            if boundary == "hangup":
                sync_sequence(h, stand)
                await h.send("HandsetPlaced")
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 4.)
        assert len(calls) == 2
        current = h.app.canonical_runtime.sessions.get(h.sid)
        if current is not None:
            assert current.last_sequence_by_source.get("uart_audio", cursor) == cursor
        output = monitor.snapshot()
        assert (output["alert"] or {}).get("kind") == (expected if boundary == "same_visit" else None)
        assert len([e for e in output["items"] if e["kind"] == "alert_opened"]) == int(
            bool(expected) and boundary == "same_visit")
        assert updates.count("dialogue_turn") <= 1 and "dialogue_wait_for_child" not in updates


@pytest.mark.parametrize("boundary", ["same_visit", "aec_reset", "hangup", "back", "back_reset"])
async def test_three_over_cap_windows_leave_space_for_exact_terminal_urgent_tail(boundary):
    async with opened(output=False) as (h, stand):
        monitor = _attach_monitor(h)
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                level = round(max(chunk.samples), 2)
                calls.append((len(chunk.samples), level))
                if len(calls) == 1:
                    entered.set()
                    await release.wait()
                return STTResult("Мне трудно дышать" if level > .30 else "Я хотел рассказать про облака", .99, 0.)

        h.app.s2s_audio.recognizer = Recognizer()
        try:
            await speech(stand, 473, .125)
            await asyncio.wait_for(entered.wait(), 2.)
            await speech(stand, 480, .25)
            await speech(stand, 23, .40)
            await frames(stand, 0., 30)
            assert len(calls) == 1
            if boundary in {"back", "back_reset"}:
                from clinical_menu_guide_helpers import key
                await key(h, stand, 7)
                assert h.state.mode in {"root_menu", "menu_ready"}
            if boundary in {"aec_reset", "back_reset"}:
                stand.native_echo.resets += 1
            if boundary == "hangup":
                sync_sequence(h, stand)
                await h.send("HandsetPlaced")
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 4.)
        output = monitor.snapshot()
        if boundary in {"same_visit", "back"}:
            assert len(calls) == 3 and calls[2][1] == .40
            assert all(length <= 240000 for length, _ in calls)
            assert (output["alert"] or {}).get("kind") == "urgent_safety"
            assert len([e for e in output["items"] if e["kind"] == "alert_opened"]) == 1
        else:
            assert all(level < .40 for _, level in calls)
            assert output["alert"] is None


@pytest.mark.parametrize("with_output", [False, True])
@pytest.mark.parametrize("next_words,target", [
    ("Мишка, расскажи про роботов", "bear_dialogue"),
    ("Мишка, вернись в главное меню", "root_menu"),
])
async def test_delayed_qualified_native_urgent_survives_newer_speech_and_spoken_home(with_output, next_words, target):
    async with opened(output=with_output) as (h, stand):
        monitor = _attach_monitor(h)
        entered, release = asyncio.Event(), asyncio.Event()
        calls, updates = [], []

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                index = len(calls)
                calls.append(index)
                if index == 0:
                    entered.set()
                    await release.wait()
                    return STTResult("Мне трудно дышать", .99, 0.)
                return STTResult(next_words, .99, 0.)

        async def update(_sid, result): updates.append(result["reason"])
        h.app.s2s_audio.recognizer = Recognizer()
        h.app.audio_update_hook = update
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2.)
            await speech(stand, 12, .25)
            await frames(stand, 0., 25)
            await _wait_until(lambda: len(calls) == 2 and "uart_audio" in h.state.last_sequence_by_source
                and (target == "bear_dialogue" or h.state.mode in {"root_menu", "menu_ready"}))
            assert h.state.handset == "up"
        finally:
            release.set()
            try:
                await asyncio.wait_for(completions(h), 4.)
            except asyncio.CancelledError as exc:
                # A safety stop can interrupt the newer ordinary turn while
                # gather is observing it. Only that audio-owner cancellation
                # is expected. Still wait for the alert and all cleanup.
                from app.foundation.s2s import _AUDIO_OWNER_CANCELLED
                if asyncio.current_task().cancelling() or exc.args != (_AUDIO_OWNER_CANCELLED,):
                    raise
                await asyncio.wait_for(completions(h), 4.)
        op = monitor.snapshot()
        assert not h.app._audio_completions.get(h.sid)
        assert h.state.mode == "safety_stop" and op["alert"]["kind"] == "urgent_safety"
        assert len([e for e in op["items"] if e["kind"] == "alert_opened"]) == 1


@pytest.mark.parametrize("next_button,target", [(None, "root_menu"), (1, "game_menu"), (2, "fixed_story_menu")])
@pytest.mark.parametrize("delay_at", ["asr", "safety"])
async def test_late_native_urgent_survives_real_back_and_second_menu_key_without_new_audio_start(next_button, target, delay_at):
    from clinical_menu_guide_helpers import key
    async with opened() as (h, stand):
        monitor = _attach_monitor(h)
        entered, release = asyncio.Event(), asyncio.Event()
        routed = []
        capture_token = stand._headless_capture_token()

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                routed.append("asr")
                if delay_at == "asr":
                    entered.set()
                    await release.wait()
                return STTResult("Мне трудно дышать", .99, 0.)

        classify_orig = h.app.safety_classifier.classify
        async def classify(text, **kwargs):
            routed.append("safety")
            if delay_at == "safety":
                entered.set()
                await release.wait()
            return await classify_orig(text, **kwargs)

        h.app.s2s_audio.recognizer = Recognizer()
        h.app.safety_classifier.classify = classify
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2.)
            await key(h, stand, 7)
            assert h.state.mode in {"root_menu", "menu_ready"}
            if next_button is not None:
                await key(h, stand, next_button)
                assert h.state.mode == target
            # No fake AudioStarted or completion during these two menu actions.
            assert h.state.handset == "up" and stand._headless_capture_token() == capture_token
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 4.)
        op = monitor.snapshot()
        assert routed == ["asr", "safety"]
        assert h.state.mode == "safety_stop" and op["alert"]["kind"] == "urgent_safety"
        assert len([e for e in op["items"] if e["kind"] == "alert_opened"]) == 1


@pytest.mark.parametrize("delay_at", ["asr", "safety"])
@pytest.mark.parametrize("boundary", ["aec_reset", "hangup", "ordinary", "help"])
async def test_navigation_keeps_only_same_visit_alerts(delay_at, boundary):
    from clinical_menu_guide_helpers import key
    async with opened() as (h, stand):
        monitor = _attach_monitor(h)
        entered, release = asyncio.Event(), asyncio.Event()
        words = {"ordinary": "Мишка, расскажи сказку",
                 "help": "Мне нужна помощь"}.get(boundary, "Мне трудно дышать")
        original = h.app.safety_classifier.classify

        class Recognizer:
            async def transcribe(self, chunk, cancelled):
                if delay_at == "asr":
                    entered.set()
                    await release.wait()
                return STTResult(words, .99, 0.)

        async def classify(text, **kwargs):
            if delay_at == "safety":
                entered.set()
                await release.wait()
            return await original(text, **kwargs)

        h.app.s2s_audio.recognizer = Recognizer()
        h.app.safety_classifier.classify = classify
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2.)
            await key(h, stand, 7)
            await key(h, stand, 1)
            assert h.state.mode == "game_menu"
            if boundary == "aec_reset":
                stand.native_echo.resets += 1
            elif boundary == "hangup":
                sync_sequence(h, stand)
                await h.send("HandsetPlaced")
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 4.)
        opened_alerts = [e for e in monitor.snapshot()["items"] if e["kind"] == "alert_opened"]
        if boundary == "help":
            assert len(opened_alerts) == 1
            assert monitor.snapshot()["alert"]["kind"] == "help_requested"
        else:
            assert not opened_alerts
            if boundary != "hangup":
                assert h.state.mode == "game_menu"
