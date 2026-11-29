"""One PCM upload stops at its canonical utterance result, before any tail."""
import base64
import struct

import pytest

from app.foundation.stand import HardwareIntegrationStand
from test_contextual_game_flow import Model
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_panel_interaction_route import dialogue
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
@pytest.mark.parametrize("wait_for_turn", [False, True])
@pytest.mark.parametrize("reason", ["dialogue_turn", "exhibition_age_question_started"])
async def test_canonical_speech_end_preserves_result_and_stops_upload_tail(in_flush, wait_for_turn, reason):
    stand = object.__new__(HardwareIntegrationStand)
    calls = []
    terminal = {"reason": reason, "audio_status": "speech_end", "pending": False,
                "outputs": [{"action": "canonical_result"}]}
    terminal_at = 3 if in_flush else 1

    async def inject(*args, **kwargs):
        calls.append(args)
        return terminal if len(calls) == terminal_at else {"reason": "collecting", "pending": False}

    stand.inject = inject
    for _ in range(2):  # A completed upload must leave the next upload available.
        calls.clear()
        result = await stand.inject_pcm((0.1,) * 1024, 16000, "synthetic",
            wait_for_turn=wait_for_turn, _ingress_guard=lambda: True)
        assert result is terminal
        assert len(calls) == terminal_at


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
async def test_stale_upload_guard_overrides_canonical_speech_end(in_flush):
    stand = object.__new__(HardwareIntegrationStand)
    live = True
    calls = 0
    terminal_at = 3 if in_flush else 1

    async def inject(*args, **kwargs):
        nonlocal live, calls
        calls += 1
        if calls == terminal_at:
            live = False
            return {"reason": "dialogue_turn", "audio_status": "speech_end", "pending": False}
        return {"reason": "collecting", "pending": False}

    stand.inject = inject
    assert await stand.inject_pcm((0.1,) * 1024, 16000, "synthetic", _ingress_guard=lambda: live) == {
        "reason": "stale_session_generation", "outputs": []}
    assert calls == terminal_at


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
async def test_actual_canonical_dialogue_pcm_result_is_not_replaced_by_its_tail(tmp_path, in_flush):
    h = PanelStand(tmp_path)
    recognizer = DelayedRecognizer("Как дела?")
    recognizer.release.set()
    model = Model("<say>Я рад тебя слышать.</say>")
    h.app.bounded_s2s.llm = model
    h.app.s2s_audio.recognizer = recognizer
    observed = []
    try:
        await dialogue(h)
        original = h.stand.inject

        async def inject(kind, payload, *args, **kwargs):
            result = await original(kind, payload, *args, **kwargs)
            if kind == "audio_pcm":
                raw = base64.b64decode(payload["data_b64"])
                observed.append((struct.unpack("<" + "f" * (len(raw) // 4), raw), result))
            return result

        h.stand.inject = inject
        # Force VAD's last silent frame into the flush loop, or leave real
        # speech after the completed utterance in the data loop.
        samples = SPEECH + SILENCE[:-512] if in_flush else SPEECH + SILENCE + SPEECH
        result = await h.stand.inject_pcm(samples, 16000)
        assert result["reason"] == "dialogue_turn", result
        assert result["audio_status"] == "speech_end" and result["pending"] is False
        assert observed[-1][1] is result
        assert sum(item[1].get("audio_status") == "speech_end" for item in observed) == 1
        assert len(observed[-1][0]) == (320 if in_flush else 512)
        assert recognizer.calls == 1 and len(model.calls) == 1
        pipeline = h.app.s2s_audio.ingress["stand"]
        assert not pipeline.active and not pipeline._vad_pending and not pipeline._pre_roll
    finally:
        await h.close()
