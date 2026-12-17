"""Offline: real stand emulator, synthetic waveform and deterministic ASR."""
import math

import pytest

from app.foundation.s2s import STTResult
from test_panel_session_actions import PanelStand
from test_home_mixed_help_request import start, check_request, events
from test_game_audio_reminder_race import SILENCE


class Recognition:
    def __init__(self, text, confidence):
        self.text, self.confidence, self.samples = text, confidence, []

    async def transcribe(self, audio, cancelled):
        self.samples.append(tuple(audio.samples))
        return STTResult(self.text, self.confidence, 1.)


def short_answer(h, extra=0):
    settings = h.app.s2s_audio.config
    frames = math.ceil(settings.min_speech_ms * settings.sample_rate / (1000 * 512)) + extra
    # Distinctive first frame catches both eager trimming and accidental padding.
    return (.125,) * 512 + (.25,) * ((frames - 1) * 512)


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("played", [0, 101])
@pytest.mark.parametrize("text,reason", [("Мне нужна помощь", "help_requested"),
                                          ("Мне трудно дышать", "urgent_safety"),
                                          ("Сказки", "voice_open_activity")])
@pytest.mark.parametrize("flush", [False, True])
async def test_first_answer_is_not_a_playback_callback(tmp_path, card, played, text, reason, flush):
    h = PanelStand(tmp_path, identity=card)
    h.stand._audio_event_sequence = played
    try:
        await start(h, card)
        assert h.stand._audio_event_sequence > h.stand.device_sequence
        original = short_answer(h)
        rec = h.app.s2s_audio.recognizer = Recognition(text, .99)
        result = await h.stand.inject_pcm(original + (() if flush else SILENCE), 16000, "stand")
        assert len(rec.samples) == 1 and rec.samples[0][:len(original)] == original
        assert result["reason"] == reason and result["audio_status"] == "speech_end"
        if reason == "voice_open_activity":
            assert h.state.mode == "fixed_story_menu" and not events(h)
        else:
            check_request(h, reason)
            assert events(h) == [("alert_opened", reason)]
        assert "last_sequence_by_source" not in h.state.snapshot()
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("text,reason", [("Мне нужна помощь", "help_requested"),
                                          ("Мне трудно дышать", "urgent_safety")])
@pytest.mark.parametrize("tail", ["flush", "silence", "another_answer"])
async def test_weak_decision_is_not_hidden_by_the_upload_tail(tmp_path, card, text, reason, tail):
    h = PanelStand(tmp_path, identity=card)
    try:
        await start(h, card)
        answer = short_answer(h, extra=4)
        rest = {"flush": (), "silence": SILENCE * 3,
                "another_answer": SILENCE + answer + SILENCE}[tail]
        rec = h.app.s2s_audio.recognizer = Recognition(text, .1)
        result = await h.stand.inject_pcm(answer + rest, 16000, "stand")
        check_request(h, reason)
        assert events(h) == [("alert_opened", reason)]
        assert result["reason"] == reason and result["audio_status"] == "stt_unknown"
        assert not result["pending"] and len(rec.samples) == 1
        assert not h.stand._audio_collection_leases
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [499, 500])
@pytest.mark.parametrize("card", [False, True])
async def test_an_event_from_another_source_cannot_rewind_the_microphone(tmp_path, card, stale):
    h = PanelStand(tmp_path, identity=card)
    try:
        await start(h, card)
        rec = h.app.s2s_audio.recognizer = Recognition("Мне нужна помощь", .99)
        await h.key(2)
        assert h.state.active_audio_id
        first = await h.app.receive_audio_async("stand", (0.,) * 512, 500)
        assert first["reason"] == "collecting"
        # Finish the current menu prompt using its independent clock; the
        # scene and visitor stay put. A stale frame is still a stale frame.
        while h.state.active_audio_id:
            await h.done()
        assert h.state.mode == "fixed_story_menu"
        before = h.state.snapshot()
        replay = await h.app.receive_audio_async("stand", short_answer(h) + SILENCE, stale)
        assert replay["reason"] == "late_or_duplicate_audio"
        assert not rec.samples and not events(h) and before == h.state.snapshot()
        fresh = await h.app.receive_audio_async("stand", (0.,) * 512, 501)
        assert fresh["reason"] == "collecting"
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Сказки", "Игры", "Мне не нужна помощь"])
async def test_unverified_ordinary_command_neither_executes_nor_discards_next_upload(tmp_path, text):
    h = PanelStand(tmp_path)
    try:
        await start(h, False)
        speech = short_answer(h, extra=2)
        weak = h.app.s2s_audio.recognizer = Recognition(text, .1)
        result = await h.stand.inject_pcm(speech + SILENCE, 16000, "stand")
        assert result["reason"] == "audio_retry"
        assert len(weak.samples) == 1 and h.state.mode == "menu_ready" and not events(h)
        clear = h.app.s2s_audio.recognizer = Recognition("Сказки", .99)
        result = await h.stand.inject_pcm(speech + SILENCE, 16000, "stand")
        assert result["reason"] == "voice_open_activity"
        assert len(clear.samples) == 1 and h.state.mode == "fixed_story_menu" and not events(h)
    finally:
        await h.close()
