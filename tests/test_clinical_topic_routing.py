"""Synthetic PCM through the public stand. No live inference or notifications."""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.voice_controls import navigation_intent, opening_subject
from test_activity_request_gate import classified, engine
from test_home_mixed_help_request import check_request, events
from test_opening_subject_boundaries import drain, prepare, stored
from test_owned_menu_native_stream import close, setup
from test_public_chat_continuity import pcm


@pytest.mark.asyncio
@pytest.mark.parametrize("button,text,label,question", [
    (None, "Давай про Майнкрафт!", "Майнкрафт", "Что это?"),
    (1, "Мишка, давай про игру Roblox", "Роблокс", "Ну, что это?"),
    (2, "Давай про Леди Баг и Супер-Кота", "Леди Баг и Супер-Кот", "А кто они?"),
    (None, "Поговорим про Смешариков", "Смешарики", "А, кто они?"),
])
async def test_short_topic_reaches_first_followup(tmp_path, monkeypatch, button, text, label, question):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        if button:
            await h.key(button)
            await drain(h)
        assert (await pcm(h, text, .99))["reason"] == "voice_open_activity"
        assert h.state.mode == "bear_dialogue" and stored(h)[1] == label
        assert not sent and not events(h)
        await drain(h)
        h.harness.clock.advance(1)
        assert (await pcm(h, question, .99))["reason"] == "dialogue_turn"
        assert len(sent) == 1 and stored(h) is None
        assert f'OPENING_TOPIC_DATA="{label}"' in sent[0]["messages"][0]["content"]
        assert sent[0]["messages"][-1] == {"role": "user", "content": question}
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("text,spoken", [
    ("Давай про игру Майнкрафт", "майнкрафт"),
    ("Давай про игру Зюмбра", "что это"),
])
async def test_first_audio_names_known_topic_or_clarifies(tmp_path, monkeypatch, text, spoken):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    h, native, cache, sink = setup(h)
    native.release.set()
    try:
        await pcm(h, text, .99)
        assert h.state.mode == "bear_dialogue" and not sent
        await asyncio.wait_for(sink.finished.wait(), 2.)
        lines = [x[1].casefold() for x in native.calls if isinstance(x, tuple) and x[0] == "native"]
        assert len(lines) == 1 and spoken in lines[0] and "зюмбра" not in lines[0]
        assert sink.frames and all(owner.response_id == "DIALOGUE_INTRO" for owner, _ in sink.frames)
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,label", [
    ("Давай про игру Майнкрафт", "Майнкрафт"),
    ("Давай про игру в слова", "игра в слова"),
    ("Давай поговорим про игру в слова", "игра в слова"),
])
async def test_own_topic_replaces_completed_invitation(tmp_path, monkeypatch, text, label):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        await h.key(6)
        await drain(h)
        assert (await pcm(h, text, .99))["reason"] == "dialogue_turn"
        assert h.state.mode == "bear_dialogue" and not h.state.active_game_id
        assert len(sent) == 1 and f'OPENING_TOPIC_DATA="{label}"' in sent[0]["messages"][0]["content"]
        assert stored(h) is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_unknown_topic_clears_invitation_without_becoming_a_system_instruction(tmp_path, monkeypatch):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        await h.key(6)
        await drain(h)
        assert stored(h)[1][2] is True
        text = "Давай про игру Зюмбра"
        assert (await pcm(h, text, .99))["reason"] == "dialogue_turn"
        assert h.state.mode == "bear_dialogue" and stored(h) is None
        assert len(sent) == 1 and sent[0]["messages"][-1] == {"role": "user", "content": text}
        prompt = sent[0]["messages"][0]["content"]
        assert "OPENING_TOPIC_DATA=" not in prompt and "зюмбра" not in prompt.casefold()
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_topic_blocks_even_an_incorrect_model_action_and_classifier():
    reply = "Что ты построишь из блоков?"
    e, context, model, tts = engine('{"type":"open_catalog","catalog":"games"}',
                                    '{"type":"say","text":"' + reply + '"}', structured=True)
    e.activity_request_gate, decisions = classified("allow")
    result = await e.run_text_turn("Давай про игру Майнкрафт", context)
    assert not decisions and not result.actions
    assert len(model.calls) == 2 and tts.texts == [reply]


@pytest.mark.asyncio
@pytest.mark.parametrize("button,text,confidence", [
    (None, "Давай про игру Майнкрафт. Мне нужна помощь", .99),
    (1, "Мне нужна помощь, давай про Смешариков", .12),
    (6, "Давай про игру Майнкрафт, мне нужна помощь", .99),
    (6, "Поговорим про Лего и мне нужна помощь", .12),
    (None, "Давай про игру Зюмбра. Мне нужна помощь", .99),
    (None, "Мне нужна помощь. Давай про игру Зюмбра", .12),
    (1, "Давай про игру Зюмбра мне нужна помощь", .12),
    (1, "Мне нужна помощь, и давай про игру Зюмбра", .99),
    (6, "Давай про игру Зюмбра. Мне нужна помощь", .99),
    (6, "Мне нужна помощь давай про игру Зюмбра", .12),
])
async def test_plea_precedes_topic_in_menu_and_conversation(tmp_path, monkeypatch, button, text, confidence):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        if button:
            await h.key(button)
            await drain(h)
        assert (await pcm(h, text, confidence))["reason"] == "help_requested"
        check_request(h, "help_requested")
        assert events(h) == [("alert_opened", "help_requested")]
        assert not sent and stored(h) is None
    finally:
        await h.close()


@pytest.mark.parametrize("text", [
    "Давай про игру Майнкрафт. Мне не нужна помощь",
    "Давай про игру Майнкрафт. Мне нужна помощь с выбором",
    "«Давай про игру Майнкрафт, мне нужна помощь»",
    "Мама сказала, давай про игру Майнкрафт, мне нужна помощь",
    "Давай про моего врача",
    "Давай про игру Зюмбра. Мне не нужна помощь",
    "Давай про игру Зюмбра. Мне нужна помощь в игре",
    "Давай про игру Зюмбра мама сказала мне нужна помощь",
    "Мне нужна помощь давай про игру Зюмбра сказал герой",
    "Давай про игру Зюмбра где мне нужна помощь",
    "Давай про игру Зюмбра по игре мне нужна помощь",
    "Давай про игру Зюмбра герой просит мне нужна помощь",
    "Давай про игру Зюмбра там герой кричит мне нужна помощь",
    "«Давай про игру Зюмбра. Мне нужна помощь»",
])
def test_no_spurious_call_or_stored_topic(text):
    assert opening_subject(text) is None
    for mode in ("bear_dialogue", "game_menu", "root_menu"):
        assert classify_intent(text, mode=mode) != "help_request"


@pytest.mark.parametrize("text,intent", [
    ("Давай поиграем в слова", "play_named_game"),
    ("Давай включим сказку про белочку", "play_named_story"),
    ("Давай про белочку", "play_named_story"),
    ("Давай про сказку про белочку", "play_named_story"),
    ("Давай поговорим про белочку", "open_bear_dialogue"),
    ("Не давай про Майнкрафт", None),
    ("«Давай про игру Майнкрафт»", None),
])
def test_controls_preserve_explicit_launch_and_refusal(text, intent):
    assert navigation_intent(text, mode="root_menu") == intent


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [False, True])
async def test_this_game_refers_only_to_the_heard_offer(ready):
    from test_dialogue_initiative_app import model, proposal
    from test_unavailable_activity_app import conversation

    h = await conversation()
    try:
        model(h, proposal("game", "quiz", "Хочешь игру Вопросы Мишки?"))
        await h.send("SpeechReceived", text="Мне нравится лес")
        assert h.state.active_audio_id == "INITIATIVE_OFFER"
        if ready:
            await h.terminal()
        h.app.bounded_s2s.activity_request_gate, decisions = classified("allow")
        result = await h.send("SpeechReceived", text="Хочу поиграть в эту игру")
        assert not decisions
        if ready:
            assert h.state.mode == "game_active" and h.state.active_game_id == "quiz"
        else:
            assert h.state.mode == "bear_dialogue" and result["reason"] == "initiative_offer_waiting"
            assert not h.state.pending_initiative.ready
    finally:
        await h.close()
