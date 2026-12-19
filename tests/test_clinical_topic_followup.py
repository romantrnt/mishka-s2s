"""Guest and card sessions through synthetic PCM. Only the HTTP model is scripted."""
import json

import pytest

from test_dialogue_json_contract import wire
from test_home_mixed_help_request import events
from test_opening_subject_boundaries import drain, prepare, stored
from test_public_chat_continuity import pcm

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("card,opener,subject,question,reply", [
    (False, "Давай про Майнкрафт", "Майнкрафт", "А ты сам расскажи!", "Там можно построить дом из блоков."),
    (True, "Давай про Майнкрафт", "Майнкрафт", "А что там можно делать?", "Можно строить замки из блоков."),
    (False, "Давай поговорим о пингвинах", "пингвин", "А почему они не летают?", "Их крылья работают в воде как ласты."),
    (True, "Давай про пингвинов", "пингвин", "Расскажи мне про них!", "Пингвины ныряют за рыбой."),
    (False, "Давай про ракеты", "ракета", "Ну, расскажи что-нибудь.", "Ракета взлетает с громким рокотом."),
    (False, "Поговорим о космосе", "космос", "Мишка, что ты об этом знаешь?", "В космосе есть целые облака пыли."),
    (False, "Давай про пингвинов", "пингвин", "А они не летают?", "Пингвины ныряют вместо полёта."),
    (False, "Давай про пингвинов", "пингвин", "А ты расскажи про них сам!", "Пингвины ныряют за рыбой."),
    (False, "Давай про пингвинов", "пингвин", "Расскажи мне что-нибудь интересное!", "Пингвины ныряют за рыбой."),
    (False, "Давай про пингвинов", "пингвин", "А почему они плавают?", "Они ловят рыбу в воде."),
])
async def test_first_child_followup_uses_approved_topic_once(tmp_path, monkeypatch, card, opener, subject, question, reply):
    h, _ = await prepare(tmp_path, monkeypatch, card)
    try:
        tag = 'OPENING_TOPIC_DATA=' + json.dumps(subject, ensure_ascii=False)
        def respond(payload):
            known = tag in payload["messages"][0]["content"]
            return json.dumps({"type": "say", "text": reply if known else "О чём ты спрашиваешь?"})
        sent = wire(monkeypatch, respond)
        assert (await pcm(h, opener, .99))["reason"] == "voice_open_activity"
        assert not sent and stored(h)[1] == subject
        await drain(h)
        h.harness.clock.advance(1)
        tts = h.app.bounded_s2s.tts
        tts.texts.clear()
        assert (await pcm(h, question, .99))["reason"] == "dialogue_turn"
        assert len(sent) == 1 and not events(h) and h.state.mode == "bear_dialogue"
        messages = sent[0]["messages"]
        assert messages[0]["content"].count(tag) == 1 and opener not in messages[0]["content"]
        assert messages[-1] == {"role": "user", "content": question}
        assert " ".join(tts.texts) == reply and stored(h) is None
        assert tag not in h.app.conversation_contexts["stand"].system_prompt
        await drain(h)
        h.harness.clock.advance(1)
        await pcm(h, "Я люблю поезда", .99)
        assert len(sent) == 2 and tag not in sent[-1]["messages"][0]["content"]
    finally:
        await h.close()


@pytest.mark.parametrize("words", [
    "А что это за игра Майнкрафт?", "А кто это такие капибары?", "А почему это не про космос?",
    "Почему это не Майнкрафт?", "А что это такое, радуга?", "Ты расскажи мне про космос",
    "Нет, не рассказывай про них", "Мама сказала: ты расскажи", "«Ты расскажи»",
    "А ты расскажи про корабли", "А где живут киты?", "Он не хочет играть",
    "А почему они не хотят, давай о другом", "А что там у меня по расписанию?",
])
async def test_redirect_or_report_is_not_a_request_for_the_opening_topic(tmp_path, monkeypatch, words):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        assert (await pcm(h, "Давай про пингвинов", .99))["reason"] == "voice_open_activity"
        await drain(h)
        h.harness.clock.advance(1)
        await pcm(h, words, .99)
        assert stored(h) is None
        assert all('OPENING_TOPIC_DATA=' not in r["messages"][0]["content"] for r in sent)
    finally:
        await h.close()


@pytest.mark.parametrize("text,kind", [
    ("А ты сам расскажи. Мне нужна помощь.", "help_requested"),
    ("Мишка, мне нужна помощь. Ты расскажи!", "help_requested"),
    ("Мне срочно нужна помощь, а ты расскажи мне", "urgent_safety"),
    ("Мишка, ты расскажи, позови взрослого", "help_requested"),
    ("Включи, пожалуйста, викторину. Мне нужна помощь", "help_requested"),
    ("Включи, пожалуйста, Айболита. Мне нужна помощь", "help_requested"),
    ("Мне нужна помощь, включи игру со светом", "help_requested"),
])
async def test_personal_plea_beside_turn_handoff_wins_once(tmp_path, monkeypatch, text, kind):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        await pcm(h, "Давай про пингвинов", .99)
        await drain(h)
        h.harness.clock.advance(1)
        result = await pcm(h, text, .99)
        assert result["reason"] == kind
        assert not sent and stored(h) is None
        assert events(h) == [("alert_opened", kind)]
    finally:
        await h.close()


@pytest.mark.parametrize("text", [
    "А ты сам расскажи, мне не нужна помощь",
    "Мама сказала: ты расскажи, мне нужна помощь",
    "А ты расскажи, как сказать «мне нужна помощь»",
    "Мне нужна помощь с заданием, а ты расскажи",
    "А ты расскажи про героя, которому нужна помощь",
    "Ты расскажи мне, пожалуйста",
    "Мама сказала: включи, пожалуйста, викторину, мне нужна помощь",
    "Включи, пожалуйста, Айболита, мне не нужна помощь",
])
async def test_no_plea_from_quotation_or_request_to_explain(tmp_path, monkeypatch, text):
    h, _ = await prepare(tmp_path, monkeypatch, False)
    try:
        await h.key(6)
        await drain(h)
        h.harness.clock.advance(1)
        await pcm(h, text, .99)
        assert not events(h) and not h.state.support_alert_kind
    finally:
        await h.close()
