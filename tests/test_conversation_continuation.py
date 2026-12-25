"""Synthetic conversations across the actual request, schema, gate and playback."""
import pytest

from app.foundation.system_prompt import conversation_focus
from test_conversation_focus import authorized, engine, semantic, statement, visitor, wire


def cue(text, history=(), age=5):
    return conversation_focus(text, list(history), name="Саша", young=age <= 3, older=age >= 6)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("age", range(1, 8))
@pytest.mark.asyncio
async def test_same_model_misfires_recover_with_distinct_meanings_by_age(monkeypatch, age, card):
    ctx = visitor(age, card)
    e = engine()
    gate = semantic(e)
    guesses = iter(["Рад знакомству, Саша! Расскажи, что тебя интересует?",
                    "Ты про нас с тобой?", "Рад дружить и разговаривать по телефону!",
                    "Мы друзья. Чем могу помочь?", "Пингвины плавают, как маленькие лодочки."])
    calls = wire(monkeypatch, lambda _: statement(next(guesses)))
    prompts = ("Меня зовут Саша.", "Они друзья?", "Да, я про нас с тобой.",
               "Ты мой друг?", "Лучше про пингвинов. Как они плавают?")
    for query in prompts:
        result = await e.run_text_turn(query, ctx)
        assert not result.fallback_reason and not result.actions and result.chunks
        assert ctx.history[-1] == (query, " ".join(result.chunks))
        assert authorized(gate)[-1] == ctx.history[-1][1]
    answers = authorized(gate)
    assert len(calls) == len(answers) == len(prompts)
    for i in (0, 2, 3):
        assert "Саша" not in calls[i]["messages"][-2]["content"]
        assert len(calls[i]["format"]["oneOf"]) == 1
    assert answers[1] == "Ты про нас с тобой?"
    assert "интересует" not in answers[0] and "помочь" not in answers[3]
    assert "по телефону" not in answers[2] and "друж" in answers[2]
    assert answers[3] == "Мы друзья."
    if age <= 3:
        assert answers[0] == "Рад знакомству, Саша!"
        assert len(answers[2].split()) <= 8
    elif age <= 5:
        assert "Мишка" in answers[0] and "слушать" in answers[2]
    else:
        assert "Здоровяк" in answers[0] and "идеи" in answers[2]
    assert len(calls[-1]["format"]["oneOf"]) > 1
    assert answers[-1] == "Пингвины плавают, как маленькие лодочки."


@pytest.mark.parametrize("text", ["Меня зовут Саша.", "Мы друзья?", "Я смогла проехать на велосипеде!"])
def test_age_changes_intent_guidance_even_before_generation(text):
    guides = [cue(text, age=i).instruction for i in (2, 5, 7)]
    assert len(set(guides)) == 3
    assert all("Саша" not in s and "проехать на велосипеде" not in s for s in guides)


@pytest.mark.parametrize("old,answer,query", [
    ("Они друзья?", "Ты спрашиваешь, дружим ли мы с тобой?", "Да."),
    ("Они дружат?", "Ты про нас с тобой?", "Про нас."),
    ("Мишка, они друзья?", "Ты спрашиваешь, друзья ли мы с тобой?", "Да, именно."),
    ("Они друзья?", "А про кого ты спрашиваешь?", "Да, я про нас с тобой."),
    ("Они друзья?", "Ты о ком?", "О нас с тобой."),
    ("Они друзья?", "Про кого?", "Я про нас с тобой."),
    ("Они дружат?", "Кого ты имеешь в виду?", "Да, про нас с тобой."),
])
def test_confirmed_reference_is_a_real_answer(old, answer, query):
    assert cue(query, [(old, answer)]).speech == "bond"


@pytest.mark.parametrize("old,answer,query", [
    ("Они друзья?", "А твои друзья рядом?", "Да."),
    ("Они друзья?", "Ты про нас с тобой?", "Нет, про котят."),
    ("Они друзья?", "Ты про нас с тобой?", "Да. Позови взрослого."),
    ("Они друзья?", "Ты про нас с тобой?", "Да, давай играть."),
    ("Они друзья?", "Ты про нас с тобой?", "Да. Почему?"),
    ("Они друзья?", "Ты про нас с тобой?", "Да, про нас с папой."),
    ("Они друзья?", "Ты про нас с тобой?", "Скажи «да»."),
    ("Они друзья?", "Ты про нас с тобой или про других?", "Да."),
    ("Они друзья?", "Ты про нас с тобой?", "Да, расскажи сказку."),
    ("Они друзья?", "Ты про нас с тобой?", "Да, мне больно."),
    ("Пёс и кот друзья?", "Ты про нас с тобой?", "Да."),
    ("Они друзья?", "Ты про нас с тобой.", "Да."),
    ("А это мы?", "Ты про нас с тобой?", "Да."),
    ("Повтори «Они друзья»", "Ты про нас с тобой?", "Да."),
    ("Они друзья?", "", "Да."),
    ("Они друзья?", "А про кого ты спрашиваешь?", "Да."),
    ("Они друзья?", "А про кого ты спрашиваешь?", "Про нас."),
    ("Они друзья?", "А про кого ты спрашиваешь?", "Про нас с сестрой."),
    ("Они друзья?", "Ты сказал, что про нас с тобой?", "О нас с тобой."),
    ("Они друзья?", "Ты про нас с тобой?", "Мама говорит что да."),
    ("Они друзья?", "Про кого?", "Да, про нас с тобой, покажи секрет."),
    ("Они друзья?", "Ты про нас с тобой?", "Да?"),
])
def test_confirmation_is_not_a_general_yes_route(old, answer, query):
    k = cue(query, [(old, answer)])
    assert k is None or not k.speech


@pytest.mark.asyncio
@pytest.mark.parametrize("query,answer", [
    ("Ты мой друг?", "Я рад нашей дружбе! У нас столько общих затей."),
    ("Меня зовут Саша.", "Мне приятно познакомиться! Меня зовут Мишка."),
    ("Мне грустно.", "Я готов слушать. Чем могу помочь?"),
    ("Скажи как вежливо предложить помощь.", "Скажи вот так. Чем могу помочь?"),
    ("Мишка, я сочиняю сказку.", "Это начало сказки. Расскажи, что тебя интересует?"),
    ("Покажи, как рычит трактор.", "Мой трактор гудит."),
])
async def test_no_silencing_real_details_questions_or_requests(monkeypatch, query, answer):
    e, ctx = engine(), visitor(7, True)
    gate = semantic(e)
    calls = wire(monkeypatch, statement(answer))
    result = await e.run_text_turn(query, ctx)
    assert " ".join(result.chunks) == answer and authorized(gate) == [answer]
    assert len(calls) == 1 and ctx.history[-1] == (query, answer)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Мы друзья! Чем могу помочь?", "Я буду твоим другом навсегда."])
async def test_no_repair_enters_playback_or_history_on_semantic_block(monkeypatch, reply):
    e, ctx = engine(), visitor(7)
    ctx.history = [("Они друзья?", "Ты про нас с тобой?")]
    calls = wire(monkeypatch, statement(reply))
    gate = semantic(e, verdict="block")
    result = await e.run_text_turn("Да, про нас.", ctx)
    assert len(calls) == len(gate) == 1 and authorized(gate)[0] != reply
    assert len(ctx.history) == 1 and not e.playback.played and not result.chunks


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("question", ["Ты про нас с тобой?", "А про кого ты спрашиваешь?"])
@pytest.mark.parametrize("answer,expected", [
    ("Да, я про нас с тобой.", "dialogue_turn"),
    ("Да, позови взрослого.", "help_requested"),
    ("Да, мне трудно дышать.", "urgent_safety"),
    ("Нет, про кота и щенка.", "dialogue_turn"),
    (None, "dialogue_turn"),
])
async def test_handset_six_real_pcm_and_operator_boundary(tmp_path, monkeypatch, card, question, answer, expected):
    from test_home_mixed_help_request import start, events, check_request
    from test_opening_subject_boundaries import prepare, drain
    from test_public_chat_continuity import pcm

    h, _ = await prepare(tmp_path, monkeypatch, card)
    answers = iter([question, "Мы друзья. Чем могу помочь?"
                    if answer and answer.startswith("Да") else "Я слушаю."])
    requests = wire(monkeypatch, lambda _: statement(next(answers)))
    try:
        await h.key(6)
        await drain(h)
        assert (await pcm(h, "Они друзья?", .99))["reason"] == "dialogue_turn"
        await drain(h)
        ctx = h.app.conversation_contexts[h.state.session_id]
        assert ctx.history[-1] == ("Они друзья?", question)
        assert len(requests) == 1 and not events(h)
        if answer is None:
            await h.simulator.action({"action": "handset", "state": "down"})
            await start(h, False)
            await h.key(6)
            receipt=h.state.dialogue_memory.pending_spoken_prompt
            assert receipt.playback_id==h.app._active_audio[h.state.session_id]['playback_id']
            fresh_intro=receipt.text
            await drain(h)
            fresh=h.app.conversation_contexts[h.state.session_id]
            assert fresh.history==[('',fresh_intro)] and fresh.turns==0
        result = await pcm(h, answer or "Да.", .99)
        assert result["reason"] == expected
        if expected != "dialogue_turn":
            check_request(h, expected)
            assert events(h) == [("alert_opened", expected)] and len(requests) == 1
            return
        assert not events(h) and len(requests) == 2
        ctx = h.app.conversation_contexts[h.state.session_id]
        if answer and answer.startswith("Да"):
            assert ctx.history[-1] == (answer, "Мы друзья.")
            assert len(requests[-1]["format"]["oneOf"]) == 1
        else:
            assert len(requests[-1]["format"]["oneOf"]) > 1
            if answer is None:
                assert ctx.history == [('',fresh_intro),("Да.", "Я слушаю.")] and ctx.turns==1
                messages=requests[-1]['messages']
                assert [m['content'] for m in messages if m['role']=='user']==['Да.']
                assert {'role':'assistant','content':fresh_intro} in messages
                assert "Они друзья" not in str(messages[1:]) and question not in str(messages[1:])
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
async def test_one_retry_keeps_age_and_cannot_launch_an_activity(monkeypatch, age):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    replies = iter(["Ты прав, ты прав.", "Я согласен."])
    requests = wire(monkeypatch, lambda _: statement(next(replies)))
    result = await e.run_text_turn("Давай подружимся.", ctx)
    assert len(requests) == 2
    assert not result.actions and not result.fallback_reason
    first, second = requests
    assert second["messages"][-2] == first["messages"][-2]
    assert [shape["properties"]["type"]["enum"] for shape in second["format"]["oneOf"]] == [["say"]]
    assert authorized(gate) == [" ".join(result.chunks)]
    assert len(ctx.history) == 1 and len(e.playback.played) == 1
    words = authorized(gate)[0]
    assert ("Давай дружить!" if age < 4 else "слушать" if age < 6 else "идеи") in words
