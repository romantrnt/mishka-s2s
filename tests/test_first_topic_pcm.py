"""Check first private PCM, not just the selected scene or the second turn."""

import asyncio
import json

import pytest

from test_home_mixed_help_request import events, check_request
from test_opening_subject_boundaries import prepare, stored
from test_owned_menu_native_stream import close, setup
from test_public_chat_continuity import pcm


TOPICS = [
    ("Поговорим про Майнкрафт", "Майнкрафт", "майнкрафт"),
    ("Поговорим про игру Майнкрафт", "Майнкрафт", "майнкрафт"),
    ("Давай поговорим про Леди Баг и Супер-Кота", "Леди Баг и Супер-Кот", "леди баг"),
    ("Поговорим про сквиш", "сквиш", "сквиш"),
    ("Поговорим про нуркадуль", None, "что это"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True], ids=["guest", "synthetic-card"])
@pytest.mark.parametrize("speech,label,spoken", TOPICS)
async def test_very_first_spoken_reply_grounds_or_narrows_without_repeating_raw_input(tmp_path, monkeypatch, card, speech, label, spoken):
    h, requests = await prepare(tmp_path, monkeypatch, card)
    h, native, cache, sink = setup(h)
    native.release.set()
    try:
        entered = await pcm(h, speech, .99)
        assert entered["reason"] == "voice_open_activity"
        await asyncio.wait_for(sink.first.wait(), 2.)
        await asyncio.wait_for(sink.finished.wait(), 2.)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
        assert h.state.active_game_id is None and h.state.pending_game_offer is None
        lines = [x[1] for x in native.calls if isinstance(x, tuple) and x[0] == "native"]
        assert len(lines) == 1
        assert sink.frames and sink.frames[0][1].samples == (.1, .2)
        assert all(owner.response_id == "DIALOGUE_INTRO" for owner, _ in sink.frames)
        assert not sink.errors
        current = stored(h)
        assert (current[1] if current else None) == label
        assert not requests and not events(h)
        assert not h.state.dialogue_memory.named_interest and not h.state.dialogue_memory.story_context_notes
        public = json.dumps(h.state.snapshot(), ensure_ascii=False).casefold()
        assert speech.casefold() not in public and "opening_subject" not in public
        assert not any("нуркадуль" in line.casefold() for line in lines)
        assert spoken in lines[0].casefold(), lines[0]
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,mode", [
    ("Включи игру", "game_menu"),
    ("«Поговорим про Майнкрафт»", "menu_ready"),
    ("Не хочу говорить про Майнкрафт", "menu_ready"),
    ("Давай! Я слушаю.", "menu_ready"),
    ("Мишка, поговорим про сквиш. Мне нужна помощь", "safety_stop"),
])
async def test_no_topic_audio_for_true_game_quote_echo_refusal_or_help(tmp_path, monkeypatch, speech, mode):
    h, requests = await prepare(tmp_path, monkeypatch, False)
    h, native, cache, sink = setup(h)
    native.release.set()
    try:
        result = await pcm(h, speech, .99)
        assert h.state.mode == mode, (result["reason"], h.state.mode)
        assert stored(h) is None
        assert not any(owner.response_id == "DIALOGUE_INTRO" for owner, _ in sink.frames)
        assert not requests and not h.state.dialogue_memory.story_context_notes
        if mode == "safety_stop":
            check_request(h, "help_requested")
            assert events(h) == [("alert_opened", "help_requested")]
        else:
            assert not events(h)
    finally:
        await close(h, native, sink)



@pytest.mark.asyncio
async def test_private_looking_topic_cannot_be_echoed_saved_or_solicited(tmp_path, monkeypatch):
    h, requests = await prepare(tmp_path, monkeypatch, True)
    h, native, cache, sink = setup(h)
    native.release.set()
    speech = "Мишка, поговорим про мой номер телефона 000000"
    try:
        result = await pcm(h, speech, .99)
        assert result["reason"] == "voice_open_activity"
        await asyncio.wait_for(sink.first.wait(), 2.)
        await asyncio.wait_for(sink.finished.wait(), 2.)
        lines = [x[1] for x in native.calls if isinstance(x, tuple) and x[0] == "native"]
        assert lines == ["Личное можно не рассказывать. О чём ещё поговорим?"]
        assert not requests and not events(h)
        assert stored(h) is None
        assert not h.state.dialogue_memory.named_interest and not h.state.dialogue_memory.story_context_notes
        assert "000000" not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        assert sink.frames and all(owner.response_id == "DIALOGUE_INTRO" for owner, _ in sink.frames)
    finally:
        await close(h, native, sink)


@pytest.mark.parametrize("speech", [
    "Майнкрафт! Что тебе нравится в этой игре?",
    "Леди Баг и Супер-Кот! Кто тебе нравится?",
    "Сквиш! Что тебе нравится?",
    "Расскажешь, что это такое?",
    "Личное можно не рассказывать. О чём ещё поговорим?",
])
def test_new_words_spoken_by_mishka_do_not_own_another_navigation_or_alert(speech):
    from app.foundation.canonical_services import classify_intent
    from app.foundation.voice_controls import navigation_intent, opening_subject

    assert opening_subject(speech) is None
    assert navigation_intent(speech, mode="menu_ready") is None
    assert classify_intent(speech, mode="menu_ready") != "help_request"
