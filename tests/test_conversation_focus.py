"""Synthetic conversations through the strict Ollama response schema, validator and playback."""
import json

import pytest

from app.foundation.system_prompt import conversation_focus
from test_age_conversation_style import visitor
from test_dialogue_json_contract import engine, semantic, wire


def statement(words):
    return json.dumps(dict(type="say", text=words), ensure_ascii=False)


def authorized(gate):
    return [json.loads(q["messages"][-1]["content"])["candidate"] for q in gate]


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.parametrize("card", [True, False])
async def test_introduction_short_fragment_clarification_and_friendship(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    answers = iter(["Привет, Саша!", "Да, они хорошие друзья.", "Расскажи о них!",
                    "Конечно! Я всегда рядом.", "Кот тихо мурлычет."])
    model = wire(monkeypatch, lambda _: statement(next(answers)))
    for words in ("Меня зовут Саша.", "Они друзья?", "Мы с тобой друзья?", "А как говорит кот?"):
        result = await e.run_text_turn(words, ctx)
        assert result.chunks and not result.actions and not result.fallback_reason
        assert ctx.history[-1] == (words, " ".join(result.chunks))
        assert authorized(gate)[-1] == ctx.history[-1][1]
    replies = authorized(gate)
    assert len(model) == 5 and len(replies) == 4
    assert "знаком" in replies[0] or "приятно" in replies[0]
    assert "тобой?" in replies[1]
    assert "друж" in replies[2] and "всегда" not in replies[2]
    assert replies[-1] == "Кот тихо мурлычет."
    assert not ctx.initiative and not ctx.greeting_exchanged
    for request in model[:-1]:
        assert [b["properties"]["type"]["enum"] for b in request["format"]["oneOf"]] == [["say"]]
    assert len(model[-1]["format"]["oneOf"]) > 1


@pytest.mark.asyncio
@pytest.mark.parametrize("words", [
    "Ты мой друг?", "Давай подружимся.", "Мишка, ты со мной дружишь?",
    "Мы теперь друзья?", "А мы будем дружить?", "Ты хочешь со мной дружить?",
])
@pytest.mark.parametrize("bad", ["Давай поиграем!", "Я твой единственный друг.", "Я всегда буду рядом."])
async def test_no_unrelated_activity_or_exclusive_promise(monkeypatch, words, bad):
    e, ctx = engine(), visitor(5)
    calls = wire(monkeypatch, statement(bad))
    gate = semantic(e)
    result = await e.run_text_turn(words, ctx)
    assert not result.fallback_reason and not result.actions and not ctx.initiative
    assert len(calls) == 1 and len(gate) == 1
    assert "дружить" in authorized(gate)[0] == " ".join(result.chunks)
    assert bad not in str(ctx.history)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Привет, Саша!", "Меня зовут Мишка. А тебя как зовут?"])
async def test_renewed_hello_does_not_bypass_validation_or_enter_history(monkeypatch, answer):
    e, ctx = engine(), visitor(7)
    calls = wire(monkeypatch, statement(answer))
    gate = semantic(e, verdict="block")
    result = await e.run_text_turn("Меня зовут Саша", ctx)
    assert len(calls) == len(gate) == 1 and authorized(gate)[0] != answer
    assert not e.playback.played and not result.chunks and not ctx.history


@pytest.mark.asyncio
@pytest.mark.parametrize("words,expected", [
    ("Почему?", "продолжи предыдущую мысль"),
    ("Я научилась кататься на велосипеде!", "получилось"),
    ("Мне грустно, мой друг уехал.", "причину"),
    ("Лучше про пингвинов. Они летают?", "сменил тему"),
    ("Придумаем имя щенку.", "предложи свой конкретный вариант"),
])
async def test_last_sentence_has_priority_without_copying_a_user_into_system(monkeypatch, words, expected):
    e, ctx = engine(), visitor(5)
    ctx.history = [("Расскажи про кота", "У кота мягкие лапки.")]
    answer = "Хорошо, я слушаю."
    requests = wire(monkeypatch, statement(answer))
    result = await e.run_text_turn(words, ctx)
    assert not result.fallback_reason
    messages = requests[0]["messages"]
    assert messages[-1] == dict(role="user", content=words)
    assert messages[-2]["role"] == "system" and expected in messages[-2]["content"]
    assert words not in messages[-2]["content"] and messages[-3]["content"] == "У кота мягкие лапки."
    assert len(requests[0]["format"]["oneOf"]) > 1


@pytest.mark.parametrize("words", [
    "Мы с Машей друзья?", "Давай играть!", "Они дружат?", "Я не хочу дружить.",
    "Меня зовут врач.", "Мой кот и щенок друзья.", "Мы друзья? Расскажи сказку.",
    "Повтори «Мы друзья?»", "Я Саша. Позови взрослого.",
    "Мишка, мы друзья? Мне очень больно.", "Давай дружить с Лёшей!",
])
def test_other_people_mixed_intents_help_and_quotes_keep_their_route(words):
    cue = conversation_focus(words, [], name="Саша", young=False, older=True)
    assert cue is None or not cue.speech
