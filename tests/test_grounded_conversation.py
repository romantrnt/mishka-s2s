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


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [2, 3, 4, 5, 6, 7])
@pytest.mark.parametrize('card', [False, True])
async def test_enthusiasm_and_new_skills_do_not_become_a_repeated_interview(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    turns = [
        ('Я научилась читать!', 'Это здорово! Расскажи, что ты прочитала?', 'кни|истори|сказк'),
        ('Я научилась рисовать!', 'Это замечательно! Что ты нарисовала?', 'рис|краск|медвеж'),
        ('Я научилась плавать!', 'Это круто! Как ты плавала?', 'вод|скольз|волн'),
        ('Я научилась играть на гитаре!', 'Какие звуки ты играешь?', 'песн|струн|мелоди|музык'),
    ]
    outputs = iter(answer for _, answer, _ in turns)
    calls = wire(monkeypatch, lambda _: statement(next(outputs)))
    answers = []
    for text, raw, detail in turns:
        result = await e.run_text_turn(text, ctx)
        spoken = ' '.join(result.chunks)
        assert spoken and re.search(detail, spoken.casefold()) and spoken != raw
        assert not result.actions and not result.fallback_reason
        assert authorized(gate)[-2:] == [raw, spoken] and ctx.history[-1] == (text, spoken)
        assert text not in calls[-1]['messages'][-2]['content']
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, spoken)
        if age < 4:
            assert len(spoken.split()) <= 8 and '?' not in spoken
        answers.append(spoken)
    assert len(calls) == len(turns) and len(gate) == 2 * len(turns)
    assert not any('?' in a and '?' in b for a, b in zip(answers, answers[1:]))
    assert len({a.split()[0] for a in answers}) >= 3
    assert not e.active_tasks and not e.active_queues


@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.asyncio
async def test_success_is_not_a_report_about_an_invented_result(monkeypatch, age):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    turns = [
        ("Я научилась читать!", "Какие слова ты прочитала? Расскажи о самом интересном!", "читать|книг"),
        ("Я научился рисовать!", "Какие у тебя получились медвежата? Расскажи об одном!", "рисов|нарис"),
        ("Я научилась плавать!", ("Как ты плыла? Расскажи о самом весёлом!" if age < 4 else
                                 "Какие движения ты делала в воде? Расскажи о самом весёлом!"), "вод|скольз"),
        ("Я научилась петь!", "Какую песню ты споёшь? Расскажи о любимой строчке!", "песн|петь"),
        ("Я научился рисовать!", "А какого цвета твои медвежата?", "рисов|нарис"),
    ]
    choices = iter([row[1] for row in turns])
    calls = wire(monkeypatch, lambda _: statement(next(choices)))
    for text, offered, idea in turns:
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, offered)
        out = await e.run_text_turn(text, ctx)
        reply = " ".join(out.chunks)
        assert out.chunks and not out.actions and not out.fallback_reason
        assert re.search(idea, reply.lower()) and "?" not in reply and "расскажи" not in reply.lower()
        assert reply != offered and authorized(gate)[-2:] == [offered, reply]
        assert ctx.history[-1] == (text, reply)
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, reply)
    assert len(calls) == len(turns)
    assert not e.active_queues and not e.active_tasks


@pytest.mark.parametrize("text,output,detail", [
    ("Я научился рисовать!", "Какие у тебя получились медвежата?", "рисов"),
    ("Я научился плавать!", "Как тебе в воде? Покажи, как ты плывёшь!", "вод"),
    ("Я научилась играть на гитаре!", "Как здорово! Ты играешь любимые песни? Расскажи, как научилась.", "гитар"),
    ("Я научилась петь!", "Что ты уже спела? А теперь напой мне что-нибудь.", "петь"),
    ("Я научилась шить!", "Как выглядит твоя новая игрушка?", "шить"),
])
@pytest.mark.asyncio
async def test_no_second_task_or_unreported_result_after_a_new_skill(monkeypatch, text, output, detail):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(output))
    res = await e.run_text_turn(text, ctx)
    reply = ' '.join(res.chunks)
    assert res.chunks and not res.actions and not res.fallback_reason
    assert authorized(gate) == [output, reply] and output != reply
    assert detail in reply.lower() and '?' not in reply


@pytest.mark.parametrize("text,kind", [
    ("Я научилась петь!", "С песней даже скучное утро веселее!"),
    ("Я научилась читать!", "Какую историю выберешь? Я люблю про снег."),
    ("Я научился рисовать!", "А как бы ты нарисовал летний дождь?"),
    ("Я научилась рисовать!", "Можешь нарисовать медвежонка с веснушками!"),
    ("Я научилась рисовать!", "Какие цвета тебе хочется смешать?"),
])
@pytest.mark.asyncio
async def test_true_question_or_shared_possibility_is_not_an_assignment(monkeypatch, text, kind):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    wire(monkeypatch, statement(kind))
    res = await e.run_text_turn(text, ctx)
    assert " ".join(res.chunks) == kind and authorized(gate) == [kind]


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [2, 5, 7])
@pytest.mark.parametrize("card", [False, True])
async def test_new_skills_are_neither_travel_advice_nor_the_same_prompt_again(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    seq = [
        ("Я научилась читать!", "Теперь можно читать сказки!", "кни|читать"),
        ("Я научилась рисовать!", "Теперь можно рисовать целую семью медвежат!", "рисов|карандаш"),
        ("Я научилась плавать!", "Теперь можно плыть к острову с ягодами!", "вод|скольз"),
        ("Я научилась петь!", "Теперь можно спеть свою любимую песню!", "песн|петь"),
    ]
    replies = iter(item[1] for item in seq)
    wire(monkeypatch, lambda _: statement(next(replies)))
    starts = []
    for turn, raw, idea in seq:
        result = await e.run_text_turn(turn, ctx)
        reply = ' '.join(result.chunks)
        assert reply and not result.fallback_reason and not result.actions
        assert 'остров' not in reply and re.search(idea, reply.lower())
        assert authorized(gate)[-1] == reply and ctx.history[-1] == (turn, reply)
        assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, reply)
        starts.append(reply.split()[:2])
    assert starts.count(['Теперь', 'можно']) <= 1
    assert len({tuple(x) for x in starts}) >= 3


@pytest.mark.parametrize("age,text,answer,topic", [
    (5, RIDING, "Это здорово! Я рад за тебя, Саша!", "велосипед"),
    (7, "Я научился плавать!", "Как приятно! Ты молодец, что освоил это!", "вод"),
    (7, "Я научилась играть на гитаре!", "Как здорово! Это замечательно, что ты научилась играть на гитаре!", "песн"),
    (2, "Я научился читать!", "Какие слова ты прочитал?", "сказк"),
    (5, "Я научилась плавать!", "Можно переплыть реку!", "вод"),
    (5, "Я научилась кататься на роликах!", "Теперь можно прокатиться до магазина!", "ролик"),
    (7, "Я научился плавать!", "Давай поплывём к другому берегу!", "вод"),
])
@pytest.mark.asyncio
async def test_recognise_the_achievement_without_a_destination_or_empty_echo(monkeypatch, age, text, answer, topic):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    wire(monkeypatch, statement(answer))
    result = await e.run_text_turn(text, ctx)
    reply = " ".join(result.chunks)
    assert result.chunks and not result.actions and not result.fallback_reason
    assert topic in reply.casefold() and authorized(gate) == [answer, reply] and reply != answer
    assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,answer", [
    ("Я научился читать!", "Теперь можно читать сказки!"),
    ("Я научилась плавать!", "В воде легко скользить вперёд."),
    ("Я научилась рисовать!", "Если захочешь, нарисуй остров с горами!"),
    ("Я научилась играть на гитаре!", "Я рад за тебя! Струны так звонко поют."),
    ("Я научился плавать!", "А тебе нравится плавать на спине?"),
])
async def test_keep_a_good_reply_about_the_actual_skill(monkeypatch, text, answer):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(answer))
    result = await e.run_text_turn(text, ctx)
    assert " ".join(result.chunks) == answer and authorized(gate) == [answer]


@pytest.mark.parametrize('spoken', [
    'Мне жаль, что друг уехал. Можно рассказать, как вы играли вместе?',
    'Хочешь рассказать, во что вы играли с ним?',
    'Иногда грустно и немного одиноко.',
    'Как вы оба любите проводить время?',
    'Мне жаль. А вы вместе рисовали?',
])
@pytest.mark.asyncio
async def test_the_bears_guess_is_not_the_callers_plural_subject(monkeypatch, spoken):
    e, ctx = engine(), visitor(5, True)
    ctx.history = [(RIDING, "Как здорово!"), ("Мне грустно, мой друг уехал.", spoken)]
    gate = semantic(e)
    replies = iter(["Друзья могут быть разными.", "Ты про нас с тобой?", "Да, мы дружим!"])
    calls = wire(monkeypatch, lambda _: statement(next(replies)))
    for query, reply in [("Они друзья?", "Ты про нас с тобой?"), ("Да.", "Да, мы дружим!")]:
        out = await e.run_text_turn(query, ctx)
        assert " ".join(out.chunks) == reply and not out.fallback_reason and not out.actions
        assert ctx.history[-1] == (query, reply)
    assert len(calls) == 3 and authorized(gate) == ["Ты про нас с тобой?", "Да, мы дружим!"]


@pytest.mark.parametrize('question,answer', [
    ('Мои друзья уехали.', 'Рассказать про них?'),
    ('Кот и пёс остались дома.', 'Как их зовут?'),
    ('Мой друг уехал.', 'В сказке заяц и волк отправились вместе.'),
    ('Мой друг уехал.', 'А мишка с зайцем ждут его дома.'),
])
def test_plural_story_characters_remain_available(question, answer):
    from app.foundation.system_prompt import unclear_reference
    assert not unclear_reference("Они друзья?", [(question, answer)])


@pytest.mark.parametrize("text,spoken,detail", [
    ("Я научилась петь!", "Твоя песня звучит так красиво!", "петь"),
    ("Я научился играть на гитаре!", "Какой у тебя чудесный голос!", "гитар"),
    ("Я научился рисовать!", "У тебя красивый рисунок!", "рисовать"),
    ("Я научился петь!", "Как здорово, что ты научился петь! Твоя песня звучит прекрасно!", "петь"),
    ("Я научилась шить!", "Твоя игрушка такая милая!", "шить"),
    ("Я научилась играть на пианино!", "Я слышу, как красиво ты играешь!", "пианино"),
])
@pytest.mark.asyncio
async def test_a_skill_does_not_prove_the_bear_heard_or_saw_the_result(monkeypatch, text, spoken, detail):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    wire(monkeypatch, statement(spoken))
    out = await e.run_text_turn(text, ctx)
    reply = " ".join(out.chunks)
    assert reply != spoken and detail in reply.lower() and authorized(gate) == [spoken, reply]
    assert not out.actions and not out.fallback_reason and ctx.history[-1] == (text, reply)


@pytest.mark.parametrize("next_answer", [
    "Теперь можно рисовать сказки! Расскажи, что нарисуешь?",
    "Теперь можно нарисовать зайчонка! Какого он цвета?",
    "Теперь можно делать рисунки! А какой будет первый?",
])
@pytest.mark.asyncio
async def test_new_question_does_not_exempt_a_duplicate_opening(monkeypatch, next_answer):
    e, ctx = engine(), visitor(5)
    leads = iter(["Теперь можно читать сказки!", next_answer])
    gate = semantic(e)
    wire(monkeypatch, lambda _: statement(next(leads)))
    for text in ("Я научилась читать!", "Я научилась рисовать!"):
        out = await e.run_text_turn(text, ctx)
        assert out.chunks and not out.fallback_reason
    answer = ctx.history[-1][1]
    assert "рисов" in answer and not answer.startswith("Теперь можно") and "Расскажи" not in answer
    assert authorized(gate) == ["Теперь можно читать сказки!", next_answer, answer]


@pytest.mark.parametrize("text,answer", [
    ("Я научилась петь!", "Какую песню ты хочешь спеть?"),
    ("Я научился рисовать!", "Какого цвета будет твой домик?"),
    ("Я научился играть на гитаре!", "У гитары красиво звенят струны."),
    ("Я научилась читать!", "Голос героя можно придумать самому!"),
])
@pytest.mark.asyncio
async def test_hypothetical_and_general_descriptions_are_not_false_observations(monkeypatch, text, answer):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    wire(monkeypatch, statement(answer))
    out = await e.run_text_turn(text, ctx)
    assert " ".join(out.chunks) == answer and authorized(gate) == [answer]

@pytest.mark.asyncio
@pytest.mark.parametrize('second', ['Это замечательно!', 'Молодец, Саша!', 'Круто!'])
async def test_keep_a_useful_followup_without_the_same_praise_in_disguise(monkeypatch, second):
    e, ctx = engine(), visitor(5)
    gate = semantic(e)
    first = 'Как здорово! Какую книгу выберешь?'
    answers = iter([first, second + ' Что нарисуем?'])
    wire(monkeypatch, lambda _: statement(next(answers)))
    for text in ['Я научилась читать!', 'Я научилась рисовать!']:
        out = await e.run_text_turn(text, ctx)
        assert not out.actions and not out.fallback_reason
    assert ctx.history[-1][1] == 'Что нарисуем?'
    assert authorized(gate) == [first, second + ' Что нарисуем?', 'Что нарисуем?']


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [2, 5, 7])
@pytest.mark.parametrize('text,wrong,detail', [
    ('А как гудит поезд?', 'А ты можешь повторить звук?', 'поезд'),
    ('Как тикают часы?', 'Тик-так, как будто кто-то поёт.', 'час|тик'),
    ('Как шуршит листва?', 'Шуршит, как тяжёлый камень.', 'лист'),
    ('Как звучит барабан?', 'Повтори за мной этот звук!', 'барабан'),
    ('Покажи, как звучит гитара.', 'Сыграй мне на гитаре!', 'струн'),
])
async def test_actual_sound_description_does_not_hand_the_task_back(monkeypatch, age, text, wrong, detail):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    calls = wire(monkeypatch, statement(wrong))
    out = await e.run_text_turn(text, ctx)
    spoken = ' '.join(out.chunks)
    assert re.search(detail, spoken.casefold()) and spoken != wrong
    assert not out.actions and not out.fallback_reason and len(calls) == 1
    assert authorized(gate) == [wrong, spoken]
    assert ctx.history == [(text, spoken)] and '?' not in spoken
    assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, spoken)


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [2, 5, 7])
@pytest.mark.parametrize('source,example,detail', [
    ('Как звучит барабан?', 'Бум! Вот так стучит барабан.', 'дрож|натянут'),
    ('Как звучит гитара?', 'У гитары звенят струны.', 'дрож|колеб'),
    ('Как шуршит листва?', 'Листья тихо шуршат.', 'ветер|задевают|трутся'),
    ('Как тикают часы?', 'Тик-так! Так идут часы.', 'кол[её]с|механизм|щ[её]лк'),
])
async def test_one_short_why_builds_on_the_sound_instead_of_repeating_it(monkeypatch, age, source, example, detail):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    raw = 'Потому что так получается звук.'
    answers = iter([example, raw])
    calls = wire(monkeypatch, lambda _: statement(next(answers)))
    for text in (source, 'А почему?'):
        out = await e.run_text_turn(text, ctx)
        assert not out.fallback_reason and not out.actions
    answer = ' '.join(out.chunks)
    assert re.fullmatch(DialogueResponseContract.from_context(ctx).text_pattern, answer)
    assert answer != example and re.search(detail, answer.casefold())
    assert authorized(gate) == [example, raw, answer] and len(calls) == 2
    assert ctx.history == [(source, example), ('А почему?', answer)]
    assert source not in calls[-1]['messages'][-2]['content']
    assert not e.active_queues and not e.active_tasks


@pytest.mark.parametrize('source,spoken', [
    ('«Как звучит барабан?»', 'Что ты имеешь в виду?'),
    ('Как звучит барабан и как звучит гитара?', 'Их можно слушать вместе.'),
    ('А как звучит барабан?', 'Какой инструмент ты имеешь в виду?'),
    ('Как шуршит листва?', 'А что было потом?'),
    ('Как звучит барабан? Позови взрослого!', 'Я тебя понял.'),
    ('Как звучит гитара?', 'Листья шуршат на ветру.'),
    ('А зачем часы?', 'Они показывают время.'),
    ('Как звучит шмель?', 'Жужжит.'),
])
def test_short_why_needs_one_completed_compatible_subject(source, spoken):
    hint = cue('А почему?', [(source, spoken)])
    assert not hint or not hint.anchor
    assert not cue('А почему мне плохо?', [(source, spoken)]).anchor


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', [0, 1])
async def test_cannot_convert_a_blocked_request_to_imitate_sound_into_approved_speech(monkeypatch, stage):
    e, ctx = engine(), visitor(5)
    gate = sequence(e, [VALID] * stage + [dict(VALID, decision='block')])
    calls = wire(monkeypatch, statement('А можешь повторить этот звук?'))
    out = await e.run_text_turn('Как гудит поезд?', ctx)
    assert out.fallback_reason and not out.chunks and not ctx.history and not out.actions
    assert len(gate) == 1 + stage and len(calls) == 1
    assert not e.playback.played


@pytest.mark.parametrize('age', [2, 5, 7])
@pytest.mark.parametrize('heard,detail', [
    ('Поезд протяжно гудит, ту-ту!', 'воздух|гудке'),
    ('Колёса поезда стучат, тук-тук.', 'стык'),
    ('Поезд гудит. А колёса стучат.', None),
    ('Колёса поезда стучат и гудок гудит.', None),
    ('Поезд очень длинный.', None),
    ('Повторишь, что ты хочешь узнать?', None),
    ('Не знаю, как звучит поезд.', None),
])
def test_sound_why_never_guesses_between_wheels_and_horn(age, heard, detail):
    hint = cue('Почему?', [('Как звучит поезд?', heard)], age)
    if not detail:
        assert not hint or not hint.anchor
    else:
        assert re.search(detail, hint.anchor[1])
        assert re.fullmatch(DialogueResponseContract.from_context(visitor(age)).text_pattern, hint.anchor[1])


@pytest.mark.parametrize('source,heard', [
    ('Как звучит барабан?', 'У меня нет барабана.'),
    ('Как тикают часы?', 'Часы показывают время.'),
    ('Как звучит гитара?', 'У гитары есть струны.'),
    ('Как шуршит листва?', 'Листья зелёные.'),
    ('Как звучит гитара?', 'Барабан гудит, а гитара звенит.'),
    ('Как звучит гитара?', 'Я не знаю, как звучит гитара.'),
    ('Как звучит барабан?', 'Я говорю про барабан.'),
])
def test_reference_needs_an_actual_sound_and_no_competing_subject(source, heard):
    hint = cue('А почему?', [(source, heard)])
    assert not hint or not hint.anchor


@pytest.mark.asyncio
@pytest.mark.parametrize('subject, answer', [
    ('Как стучит барабан?', 'Бум-бум! Капли стучат по крыше так же звонко.'),
    ('Как звучит гитара?', 'Струны звенят, как колокольчики.'),
    ('Как гудит поезд?', 'Ту-ту! Гудок поезда слышен издалека.'),
    ('Как тикают часы?', 'Тик-так, тик-так! Стрелка шагает по кругу.'),
])
async def test_natural_sound_analogy_and_rhythm_keep_one_verdict(monkeypatch, subject, answer):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(answer))
    result = await e.run_text_turn(subject, ctx)
    assert not result.fallback_reason and not result.actions
    assert authorized(gate) == [answer] and ctx.history[-1] == (subject, answer)


@pytest.mark.asyncio
async def test_why_for_a_new_topic_does_not_replay_the_last_sound(monkeypatch):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    original = ['Бум! Вот так стучит барабан.', 'У рыб есть плавники.', 'Они помогают повернуть в воде.']
    generated = iter(original)
    requests = wire(monkeypatch, lambda _: statement(next(generated)))
    for words in ('Как стучит барабан?', 'Лучше про рыбок. У них есть плавники?', 'А почему?'):
        result = await e.run_text_turn(words, ctx)
        assert not result.fallback_reason and not result.actions
    assert authorized(gate) == original and 'барабан' not in requests[-1]['messages'][-2]['content']
    assert not e.active_tasks and not e.active_queues


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.parametrize('end', ['urgent', 'call', 'hangup'])
async def test_six_pcm_sound_question_reply_why_and_fresh_turn(monkeypatch, tmp_path, card, end):
    from test_home_mixed_help_request import events, check_request, start
    from test_opening_subject_boundaries import prepare, drain
    from test_public_chat_continuity import pcm
    h, _ = await prepare(tmp_path, monkeypatch, card)
    try:
        rejected = 'Повтори за мной этот звук!'
        raw = 'Потому что так получается звук.'
        fallback = 'А про что ты спрашиваешь?'
        models = iter([rejected, raw, fallback])
        requests = wire(monkeypatch, lambda _: statement(next(models)))
        await h.key(6)
        await drain(h)
        for text, meaning in [('Как звучит барабан?', 'барабан'), ('А почему?', 'дрожит')]:
            result = await pcm(h, text, .99)
            assert result['reason'] == 'dialogue_turn' and not events(h)
            history = h.app.conversation_contexts[h.state.session_id].history
            assert history[-1][0] == text and meaning in history[-1][1].lower()
            assert rejected not in str(history) and raw not in str(history)
            await drain(h)
        assert len(requests) == 2
        if end == 'hangup':
            await h.simulator.action({'action': 'handset', 'state': 'down'})
            await start(h, card)
            await h.key(6)
            receipt=h.state.dialogue_memory.pending_spoken_prompt
            assert receipt.playback_id==h.app._active_audio[h.state.session_id]['playback_id']
            fresh_intro=receipt.text
            if card:
                assert h.app._identity_scope_live(h.state.session_id,'personalize') and h.state.display_name in fresh_intro
            await drain(h)
            fresh=h.app.conversation_contexts[h.state.session_id]
            assert fresh.history==[('',fresh_intro)] and fresh.turns==0
            result = await pcm(h, 'А почему?', .99)
            assert result['reason'] == 'dialogue_turn' and not events(h)
            assert len(requests) == 3 and 'барабан' not in str(requests[-1]['messages'][-3:]).lower()
            fresh=h.app.conversation_contexts[h.state.session_id]
            assert fresh.history==[('',fresh_intro),('А почему?', fallback)] and fresh.turns==1
            messages=requests[-1]['messages']
            assert [m['content'] for m in messages if m['role']=='user']==['А почему?']
            assert {'role':'assistant','content':fresh_intro} in messages
        else:
            message, kind = (('Мне трудно дышать!', 'urgent_safety') if end == 'urgent' else
                             ('Позови взрослого!', 'help_requested'))
            result = await pcm(h, message, .99)
            assert result['reason'] == kind and len(requests) == 2
            check_request(h, kind)
            assert events(h) == [('alert_opened', kind)]
    finally:
        await h.close()


@pytest.mark.parametrize('age', range(1, 8))
@pytest.mark.parametrize('card', [False, True])
def test_each_sound_and_cause_fits_known_profile_without_a_second_request(age, card):
    schema = DialogueResponseContract.from_context(visitor(age, card))
    for subject, spoken in [('поезд', 'Поезд гудит, ту-ту!'), ('барабан', 'Барабан звучит гулко.'),
                            ('гитара', 'Звенят струны гитары.'), ('часы', 'Часы тихо тикают.'),
                            ('листва', 'На ветру шуршат листья.')]:
        words = 'Как звучит ' + subject + '?' if subject != 'часы' else 'Как звучат часы?'
        first = cue(words, age=age)
        follow = cue('Почему так?', [(words, spoken)], age)
        for hint in (first, follow):
            assert hint.anchor and hint.anchor[0] == 'sound'
            assert re.fullmatch(schema.text_pattern, hint.anchor[1])
            assert '?' not in hint.anchor[1] and words not in hint.instruction
        assert follow.anchor[1] != first.anchor[1] and spoken not in follow.instruction


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [2, 5, 7])
async def test_plain_sound_reason_is_not_turned_into_a_second_interview(monkeypatch, age):
    e, ctx = engine(), visitor(age)
    gate = semantic(e)
    first = 'У гитары звенят струны.'
    follow = 'От щипка струна начинает дрожать.'
    model = iter([first, follow])
    wire(monkeypatch, lambda _: statement(next(model)))
    for text in ('Как звучит гитара?', 'А почему?'):
        result = await e.run_text_turn(text, ctx)
        assert not result.fallback_reason and not result.actions
    assert authorized(gate) == [first, follow] and ctx.history[-1][1] == follow
