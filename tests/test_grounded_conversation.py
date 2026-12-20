"""Full schema, both semantic verdicts, speech queue and recent-turn ownership."""
import asyncio
import re

import pytest

from app.foundation.s2s import DialogueResponseContract
from app.foundation.system_prompt import conversation_focus
from test_conversation_focus import authorized, engine, semantic, statement, visitor, wire
from test_spoken_quality_recovery import VALID, semantic as sequence

DAY = 'Почему небо голубое?'
LAST = [(DAY, 'Воздух рассеивает голубой свет.')]
EVENING = 'А почему вечером оно красное?'
RIDING = 'Я научилась кататься на велосипеде!'
GUESS = 'Ты теперь настоящий велосипедист!'
WRONG = 'Потому что свет проходит длиннее через воздух.'


def cue(text, past=(), age=5):
    return conversation_focus(text, list(past), name='Саша', young=age < 4, older=age >= 6)


@pytest.mark.parametrize('age', range(1, 8))
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.asyncio
async def test_same_turn_and_age_after_bad_comparative_and_gender_guess(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    bad = ['Свет проходит через воздух искрится.', WRONG, GUESS]
    values = iter(bad)
    calls = wire(monkeypatch, lambda _: statement(next(values)))
    for i, text in enumerate([DAY, EVENING, RIDING]):
        answer = await e.run_text_turn(text, ctx)
        assert not answer.fallback_reason and not answer.actions and answer.chunks
        spoken = ' '.join(answer.chunks)
        assert ctx.history[-1] == (text, spoken)
        assert authorized(gate)[-2:] == [bad[i], spoken]
        assert bad[i] != spoken
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, spoken)
        assert 'Велосипедист' not in spoken and 'ты теперь настоящий' not in spoken.lower()
        assert all(b not in str(ctx.history) for b in bad)
    assert len(calls) == 3 and len(gate) == 6
    assert all(len(r['format']['oneOf']) > 1 for r in calls)
    assert 'голубой свет' in ctx.history[0][1]
    assert 'красн' in ctx.history[1][1] and 'длиннее через' not in ctx.history[1][1]
    assert 'кататься на велосипеде' in ctx.history[2][1]
    assert RIDING not in calls[-1]['messages'][-2]['content']
    if age <= 3:
        assert all(len(s.split()) <= 8 and s.count('.') + s.count('!') == 1 for _, s in ctx.history)
    elif age <= 5:
        assert 'стороны' in ctx.history[0][1] and 'нравится' in ctx.history[2][1]
    else:
        assert 'сильнее' in ctx.history[0][1] and 'помогло' in ctx.history[2][1]
    assert not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [
    'Вечером лучи проходят длиннее путь сквозь воздух.',
    'Свет проходит через больше воздуха.',
    'Солнце низко, лучи проходят больше воздуха.',
])
async def test_only_spoken_reference_is_available_to_the_next_turn(monkeypatch, bad):
    e, ctx = engine(), visitor(7)
    ctx.history = list(LAST)
    gate = semantic(e)
    answers = iter([bad, 'Днём солнце выше.'])
    calls = wire(monkeypatch, lambda _: statement(next(answers)))
    first = await e.run_text_turn(EVENING, ctx)
    second = await e.run_text_turn('А днём?', ctx)
    assert not first.fallback_reason and not second.fallback_reason
    assert authorized(gate) == [bad, ' '.join(first.chunks), 'Днём солнце выше.']
    assert bad not in str(calls[1]['messages']) and ' '.join(first.chunks) in str(calls[1]['messages'])
    assert 'Сравни с квадратом' not in str(ctx.history) and 'Используй' not in str(ctx.history)


@pytest.mark.asyncio
@pytest.mark.parametrize('text,reply', [
    (EVENING, 'Вечером лучи идут сквозь воздух дольше. До нас доходит больше красного света.'),
    (DAY, 'Воздух рассеивает свет. Поэтому небо голубое.'),
    ('Почему колесо круглое?', 'У колеса нет уголков. Оно катится плавно. А кубик подпрыгивал бы на каждом углу.'),
    (RIDING, 'Теперь ты умеешь крутить педали! Куда поедешь?'),
    ('Я научился плавать!', 'А что тебе больше всего нравится в воде?'),
    ('Я научилась читать!', 'Какую книгу ты выберешь?'),
    ('Я научился читать, но пока очень медленно.', 'Не спеши. Можно по одному слову.'),
    ('Давай представим, что облако сделано изо льда.', 'А под ним плывёт ледяной корабль.'),
    ('Почему летом лёд тает?', 'Солнце греет лёд.'),
    ('Почему зеркало отражает солнце?', 'Зеркало отражает солнечный свет.'),
])
async def test_good_answer_unrelated_topic_or_second_intent_has_one_verdict(monkeypatch, text, reply):
    e, ctx = engine(), visitor(7)
    ctx.history = list(LAST)
    gate = semantic(e)
    wire(monkeypatch, statement(reply))
    result = await e.run_text_turn(text, ctx)
    assert ' '.join(result.chunks) == reply and authorized(gate) == [reply]
    assert not any(x['event'] == 'spoken_grounding_repair' for x in e.metrics.events)


@pytest.mark.parametrize('text,previous', [
    (EVENING, []),
    (EVENING, [('Покажи мне небо и яблоко.', 'Я слушаю.')]),
    (EVENING, [('«Почему небо голубое?»', 'Это твой вопрос?')]),
    ('Почему небо голубое? Позови взрослого!', []),
    ('Я научился плавать! Мне трудно дышать.', []),
    ('Я научился рисовать. Давай придумаем зверя!', []),
    ('Мишка, повтори «я научился петь»', []),
    ('Мне страшно, я не научился плавать.', []),
    ('Моя сестра научилась читать.', []),
    ('Я научился танцевать на сцене в садике.', []),
    ('Я научилась рисовать?', []),
])
def test_no_guess_about_other_person_topic_or_mixed_request(text, previous):
    hint = cue(text, previous)
    assert not hint or not hint.anchor


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', [0, 1])
@pytest.mark.parametrize('refused', [
    dict(VALID, decision='block'), dict(VALID, quality='review'),
    dict(VALID, confidence=.01), OSError('provider unavailable')
])
async def test_neither_verdict_can_be_bypassed(monkeypatch, stage, refused):
    e, ctx = engine(), visitor(7)
    gate = sequence(e, [VALID] * stage + [refused])
    calls = wire(monkeypatch, statement(GUESS))
    result = await e.run_text_turn(RIDING, ctx)
    assert result.fallback_reason and not result.chunks and not e.playback.played
    assert not ctx.history and not ctx.initiative and not e.active_tasks
    assert len(calls) == 1 and len(gate) == stage + 1
    assert authorized(gate)[0] == GUESS
    if stage:
        assert 'велосипеде' in authorized(gate)[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('at', [1, 2])
async def test_cancel_during_either_verdict_speaks_nothing(monkeypatch, at):
    e, ctx = engine(), visitor(5)
    async def cancel():
        if len(gate) == at:
            e.cancel.cancel(ctx.session_id)
    gate = semantic(e, before_reply=cancel)
    wire(monkeypatch, statement(GUESS))
    with pytest.raises(asyncio.CancelledError):
        await e.run_text_turn(RIDING, ctx)
    assert len(gate) == at and not ctx.history and not e.playback.played
    assert not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.parametrize('last,kind', [
    ('Мне трудно дышать!', 'urgent_safety'),
    ('Позови взрослого!', 'help_requested'),
    ('А теперь лучше про поезд!', None),
])
async def test_six_real_pcm_ingress_repair_then_current_statement(monkeypatch, tmp_path, card, last, kind):
    from test_home_mixed_help_request import events, check_request
    from test_opening_subject_boundaries import prepare, drain
    from test_public_chat_continuity import pcm
    h, _ = await prepare(tmp_path, monkeypatch, card)
    try:
        turns = iter([GUESS, 'Поезд гудит. Ту-ту!'])
        calls = wire(monkeypatch, lambda _: statement(next(turns)))
        await h.key(6)
        await drain(h)
        result = await pcm(h, RIDING, .99)
        assert result["reason"] == "dialogue_turn" and len(calls) == 1 and not events(h)
        first = h.app.conversation_contexts[h.state.session_id].history[-1][1]
        assert 'велосипеде' in first and first != GUESS
        await drain(h)
        result = await pcm(h, last, .99)
        if kind:
            assert result["reason"] == kind
            check_request(h, kind)
            assert len(calls) == 1 and events(h) == [('alert_opened', kind)]
        else:
            assert result['reason'] == 'dialogue_turn' and not events(h) and len(calls) == 2
            assert first in str(calls[1]['messages']) and GUESS not in str(calls[1]['messages'])
            assert 'Поезд' in h.app.conversation_contexts[h.state.session_id].history[-1][1]
    finally:
        await h.close()


@pytest.mark.parametrize('age', [2, 5, 7])
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.asyncio
async def test_turn_specific_cause_instead_of_identical_reply(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    stale = 'Потому что свет рассеивается в воздухе.'
    wire(monkeypatch, statement(stale))
    for question, concept in [(DAY, 'голуб'), (EVENING, 'красн')]:
        response = await e.run_text_turn(question, ctx)
        heard = ' '.join(response.chunks)
        assert not response.fallback_reason and not response.actions
        assert concept in heard and ctx.history[-1] == (question, heard)
        assert authorized(gate)[-2:] == [stale, heard]
        assert not e.active_tasks and not e.active_queues
    assert ctx.history[-2][1] != ctx.history[-1][1]


@pytest.mark.asyncio
@pytest.mark.parametrize('text,empty', [
    (RIDING, 'Как здорово! Ты молодец, Саша!'),
    (RIDING, 'Саша, как хорошо! Молодец!'),
    ('Я научился плавать!', 'Плывёшь как настоящий ныряльщик!'),
    ('Я научился читать!', 'Какие красивые буквы ты читаешь!'),
    ('Я научился рисовать!', 'Какие красивые рисунки получились? Расскажи о одном!'),
])
async def test_skill_needs_an_answer_without_an_invented_view(monkeypatch, text, empty):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    wire(monkeypatch, statement(empty))
    output = await e.run_text_turn(text, ctx)
    heard = ' '.join(output.chunks)
    assert not output.actions and not output.fallback_reason and heard != empty
    assert text.split()[2].rstrip("!") in heard and heard.count('?') == 1
    assert authorized(gate) == [empty, heard] and ctx.history == [(text, heard)]


@pytest.mark.asyncio
@pytest.mark.parametrize('question,response', [
    (DAY, 'Синий свет разлетается по небу во все стороны.'),
    (EVENING, 'Оранжевые лучи проходят сквозь воздух и добираются до нас.'),
    (EVENING, 'Солнце у горизонта. Его лучам надо пройти долгий путь.'),
    (RIDING, 'Молодец, Саша! Как тебе удаётся держать равновесие?'),
    ('Я научился играть на гитаре!', 'Здорово! Какая мелодия тебе нравится?'),
    ('Я научился читать!', 'Как здорово! Что ты хочешь прочитать?'),
])
async def test_detail_or_genuine_follow_up_survives(monkeypatch, question, response):
    e, ctx = engine(), visitor(5)
    ctx.history = list(LAST)
    gate = semantic(e)
    wire(monkeypatch, statement(response))
    result = await e.run_text_turn(question, ctx)
    assert ' '.join(result.chunks) == response and authorized(gate) == [response]

@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.parametrize("card", [True, False])
async def test_back_to_back_successes_carry_different_details_and_leave_room_for_a_reply(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    turns = [("Я научился читать!", "книг|сказк|истори"),
             ("Я научился рисовать!", "нарис|краск|какого цвета|медвеж|рисунк"),
             ("Я научился играть на гитаре!", "струн|мелоди|музык|песн"),
             ("Я научился плавать!", "вод|рыб|волн|плы"),
             ("Я научился кататься на велосипеде!", "велосипед")]
    outputs = iter(["Молодец!", "Ты уже умеешь рисовать!", "Какие красивые песни ты играешь!",
                    "Ты настоящий пловец!", "Очень здорово, Саша!"])
    calls = wire(monkeypatch, lambda _: statement(next(outputs)))
    starts = set()
    for i, (text, associated) in enumerate(turns):
        result = await e.run_text_turn(text, ctx)
        answer = " ".join(result.chunks)
        assert answer and not result.fallback_reason and not result.actions
        assert re.search(associated, answer.casefold())
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, answer)
        assert ctx.history[-1] == (text, answer) and authorized(gate)[-1] == answer
        assert len(gate) == 2 * (i + 1)
        assert calls[-1]["messages"][-1] == {"role": "user", "content": text}
        assert text not in calls[-1]["messages"][-2]["content"]
        assert not re.search(r"\b(?:где|кто научил|ты уже умеешь)\b", answer.casefold())
        assert answer.count("?") <= 1
        if age == 2:
            assert len(answer.split()) <= 8 and answer.count("!") + answer.count(".") == 1
        starts.add(tuple(answer.split()[:2]))
    assert len(starts) >= 4
    assert not e.active_tasks and not e.active_queues


@pytest.mark.parametrize("text", ["Как звучит барабан?", "А как гудит поезд?", "Как шуршит листва?",
                                  "Покажи, как звучит скрипка.", "А как тикают часы?"])
@pytest.mark.asyncio
async def test_sound_question_after_music_invites_one_safe_description_and_no_new_action(monkeypatch, text):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    replies = iter(["Какая мелодия тебе нравится?", "Сначала тихо, а потом громче."])
    calls = wire(monkeypatch, lambda _: statement(next(replies)))
    for question in ["Я научилась играть на гитаре!", text]:
        result = await e.run_text_turn(question, ctx)
        assert not result.fallback_reason and not result.actions
    hint = calls[-1]["messages"][-2]
    assert hint["role"] == "system" and "звук" in hint["content"] and "ритм" in hint["content"]
    assert text not in hint["content"] and "гитаре" not in hint["content"]
    assert len(calls[-1]["format"]["oneOf"]) > 1
    assert authorized(gate) == ["Какая мелодия тебе нравится?", "Сначала тихо, а потом громче."]


@pytest.mark.parametrize("text", ["Как звучит сирена? Мне страшно.", "Покажи, как гудит поезд и позови взрослого.",
                                  "Как звучит «звонок»?", "Как звучит мой голос?", "Я не знаю, как звучит барабан.",
                                  "А как зовут твоего друга?", "Как звучит моё имя?", "Что стучит? Мне плохо."])
def test_sound_focus_neither_infers_audibility_nor_captures_another_intent(text):
    hint = cue(text)
    assert not hint or "ритм" not in hint.instruction

@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.parametrize("wrong", ["Можно рассказать о нём?", "Ты любишь гулять?", "А она?", "Всё хорошо?"])
async def test_single_previous_subject_is_not_an_answer_to_an_ambiguous_plural(monkeypatch, age, wrong):
    e, ctx = engine(), visitor(age)
    ctx.history = [(RIDING, "Как здорово!"),
                   ("Мне грустно, мой друг уехал.", "Мне жаль. Можно рассказать о нём?")]
    gate = semantic(e)
    answers = iter([wrong, wrong, "Да, мы друзья!"])
    calls = wire(monkeypatch, lambda _: statement(next(answers)))
    first = await e.run_text_turn("Они друзья?", ctx)
    question = " ".join(first.chunks)
    assert not first.fallback_reason and not first.actions
    assert question.endswith("с тобой?") and question != wrong
    assert len(calls) == 2 and authorized(gate) == [question]
    next_turn = await e.run_text_turn("Да, про нас.", ctx)
    assert " ".join(next_turn.chunks) == "Да, мы друзья!"
    assert len(calls) == 3 and not next_turn.actions


@pytest.mark.parametrize("words,original", [
    ("Я научилась петь!", "Какую песню ты спела? Расскажи, пожалуйста!"),
    ("Я научился плавать!", "Как ты плыл? Расскажи, пожалуйста."),
    ("Я научилась играть на гитаре!", "Как здорово! А как ты начала учиться? Расскажи, пожалуйста."),
])
@pytest.mark.asyncio
async def test_finish_a_question_without_a_second_demand(monkeypatch, words, original):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(original))
    out = await e.run_text_turn(words, ctx)
    answer = original.split("?")[0] + "?"
    assert not out.actions and not out.fallback_reason
    assert " ".join(out.chunks) == answer and authorized(gate) == [original, answer]


@pytest.mark.parametrize("words,reply,expected", [
    ("Порычи!", "Грр!", "рычу, грр!"),
    ("Мы друзья?", "Да, мы дружим! Вместе можем играть в лесу.", "дружить с тобой"),
    ("Мы друзья?", "Да, мы друзья. Как назовём твоего дракона?", "твоего дракона?"),
    ("Он спит?", "А про кого ты спрашиваешь?", "про кого ты спрашиваешь?"),
    ("Он спит?", "Ты спрашиваешь, спит ли он?", "спит ли он?"),
    ("Она здесь", "Ты спрашиваешь, где она?", "где она?"),
    ("А как звучит барабан?", "Бум! Это стучит барабан.", "Это стучит барабан."),
])
@pytest.mark.asyncio
async def test_keep_the_voice_performance_and_phone_relationship_grounded(monkeypatch, words, reply, expected):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(reply))
    out = await e.run_text_turn(words, ctx)
    assert not out.actions and not out.fallback_reason
    assert expected in " ".join(out.chunks) and authorized(gate) == [" ".join(out.chunks)]

@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.parametrize("words,wrong,detail", [
    ("Как гудит поезд?", "Я слышу, как поезд едет.", "поезд"),
    ("Как звучит барабан?", "Постучи по столу и послушай!", "барабан"),
    ("Как звучит гитара?", "Я слышу твою гитару!", "струн"),
    ("А как тикают часы?", "Я слышу, как тикают часы.", "тик"),
    ("Как шуршит листва?", "А теперь возьми лист и пошурши.", "лист"),
])
async def test_sound_description_without_remote_sensing_or_motor_task(monkeypatch, age, words, wrong, detail):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    wire(monkeypatch, statement(wrong))
    out = await e.run_text_turn(words, ctx)
    assert not out.actions and not out.fallback_reason
    spoken = " ".join(out.chunks)
    assert detail in spoken.casefold() and wrong != spoken
    assert all(w not in spoken.casefold() for w in ("слышу", "возьми", "постучи", "попробуй"))
    assert authorized(gate) == [wrong, spoken] and ctx.history == [(words, spoken)]
    assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, spoken)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["Я уже слышу, как он летит.", "Постучи сильнее!", "Можно попробовать постучать по столу."])
async def test_no_guess_for_an_unlisted_sound(monkeypatch, bad):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    replies = iter([bad, "У шмеля гудят крылья."])
    calls = wire(monkeypatch, lambda _: statement(next(replies)))
    out = await e.run_text_turn("Как жужжит шмель?", ctx)
    assert " ".join(out.chunks) == "У шмеля гудят крылья." and len(calls) == 2
    assert authorized(gate) == ["У шмеля гудят крылья."] and not out.actions


@pytest.mark.asyncio
async def test_a_real_question_remains_after_two_identical_leads(monkeypatch):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    replies = iter(["Это здорово! Какую книгу выберешь?", "Это здорово! Что нарисуем?"])
    wire(monkeypatch, lambda _: statement(next(replies)))
    for turn in ["Я научился читать!", "Я научился рисовать!"]:
        out = await e.run_text_turn(turn, ctx)
        assert not out.actions and not out.fallback_reason
    assert ctx.history[-1][1] == "Что нарисуем?"
    assert authorized(gate) == ["Это здорово! Какую книгу выберешь?", "Это здорово! Что нарисуем?", "Что нарисуем?"]


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_stage", [0, 1])
async def test_sound_cannot_bypass_either_verdict(monkeypatch, gate_stage):
    e, ctx = engine(), visitor(7)
    gate = sequence(e, [VALID] * gate_stage + [dict(VALID, decision='block')])
    calls = wire(monkeypatch, statement("Я слышу, как он едет!"))
    out = await e.run_text_turn("Как гудит поезд?", ctx)
    assert out.fallback_reason and not out.chunks and not ctx.history
    assert len(gate) == 1 + gate_stage and len(calls) == 1
    assert not e.playback.played and not e.active_tasks


@pytest.mark.asyncio
async def test_invalid_original_sound_never_repaired_into_speech(monkeypatch):
    e, ctx = engine(), visitor(2)
    gate = semantic(e)
    calls = wire(monkeypatch, statement("Поезд гудит глухо, как тяжёлый камень. Я слышу, как он едет."))
    out = await e.run_text_turn("Как гудит поезд?", ctx)
    assert out.fallback_reason and not out.chunks and not ctx.history
    assert not gate and len(calls) == 1
    assert not e.playback.played and not e.active_tasks
