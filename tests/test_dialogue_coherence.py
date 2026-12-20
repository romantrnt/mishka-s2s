"""Synthetic dialogue through the structured answer, independent validator and PCM boundaries."""
import pytest

from app.foundation.system_prompt import conversation_focus, conversation_style, unclear_reference
from test_conversation_focus import authorized, engine, semantic, statement, visitor, wire


@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
def test_age_description_does_not_supply_a_distracting_sample_answer(band):
    style = conversation_style(band).casefold()
    assert not any(word in style for word in ('про лёд', 'на солнышке', 'греет лёд', 'воду', 'гудит поезд'))
    focus = conversation_focus('Почему небо голубое?', [], name=None, young=band == '1-3', older=band == '6-7')
    assert 'голубой свет' in focus.instruction and 'лёд' not in focus.instruction
    assert 'проверь её' not in focus.instruction
    follow = conversation_focus('А почему вечером оно красное?',
                                [('Почему небо голубое?', 'Воздух разносит голубой свет.')],
                                name=None, young=band == '1-3', older=band == '6-7')
    assert 'красн' in follow.instruction and 'проверь её' not in follow.instruction
    assert not conversation_focus('Я люблю ледяные замки!', [], name=None, young=False, older=True)
    wheel = conversation_focus('Почему колесо круглое?', [], name=None, young=band == '1-3', older=band == '6-7')
    assert ('нет углов' if band == '1-3' else 'игрушечная' if band == '4-5' else 'квадратом') in wheel.instruction


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.parametrize('age', range(1, 8))
async def test_phone_conversation_carries_the_right_subject_and_keeps_age(monkeypatch, age, card):
    e, ctx = engine(), visitor(age, card)
    gate = semantic(e)
    outputs = iter(['Это здорово!', 'Грустно, когда друг уезжает.', 'Друзья умеют слушать.',
                    'Ты про нас с тобой?', 'Можно делиться мыслями и историями.',
                    'Гав-гав! Как дружок!', 'Поезд гудит. Ту-ту!'])
    requests = wire(monkeypatch, lambda _: statement(next(outputs)))
    questions = ['Я научилась кататься на велосипеде!', 'Мне грустно, мой друг уехал.', 'Они друзья?',
                 'Да, про нас с тобой.', 'Порычи, как медвежонок.', 'А как гудит поезд?']
    for text in questions:
        result = await e.run_text_turn(text, ctx)
        assert result.chunks and not result.fallback_reason and not result.actions
        assert ctx.history[-1] == (text, ' '.join(result.chunks))
        assert authorized(gate)[-1] == ctx.history[-1][1]
    assert len(requests) == 7 and len(gate) == 7
    assert authorized(gate)[0] == 'Это здорово!'
    answers = authorized(gate)[1:]
    assert 'кататься на велосипеде' in answers[0]
    assert answers[2] == 'Ты про нас с тобой?' and 'дружить' in answers[3]
    assert answers[4].startswith('Грр!') and answers[5] == 'Поезд гудит. Ту-ту!'
    assert not any('Гав' in text or 'Друзья умеют' in text for text in answers)
    assert ('Давай дружить!' if age < 4 else 'слушать' if age < 6 else 'идеи') in answers[3]
    assert ('медвежонок' if age < 4 else 'рычу' if age < 6 else 'голос') in answers[4]
    assert len(requests[-2]['format']['oneOf']) == 1 and len(requests[-1]['format']['oneOf']) > 1
    assert not ctx.initiative


@pytest.mark.parametrize('words', [
    'У меня живут кот и пёс.', 'Два медвежонка вместе играют.', 'Ребята ушли домой.',
    'Мама с папой уехали.', 'Мой пёс и щенок спят.', 'Я люблю котят.'])
def test_plural_subject_is_still_available(words):
    assert not unclear_reference('Они друзья?', [(words, 'А как их зовут?')])


@pytest.mark.parametrize('text', ['Порычи, как лев.', 'Произнеси «рыкни».', 'Мне страшно, не рычи.',
    'Как рычит трактор?', 'Ты умеешь рычать? Позови взрослого!', 'Мой пёс рычит.',
    'А почему рычит медведь?', 'Порычи и расскажи сказку.', 'Как рычит пылесос?',
    'Мне больно! Порычи, как медведь.', 'Мишка, а ты умеешь плавать?'])
def test_not_a_closed_performance_request(text):
    focus = conversation_focus(text, [], name='Саша', young=False, older=True)
    assert not focus or focus.speech != 'growl'


@pytest.mark.asyncio
@pytest.mark.parametrize('request_text,reply', [
    ('Покажи, как рычит медведь.', 'Грр! А теперь тихонько.'),
    ('Порычи.', 'Урр! Я рычу понарошку.'),
    ('Скажи «Гав-гав!»', 'Гав-гав!'),
    ('Покажи, как лает щенок.', 'Гав-гав! Как дружок!'),
    ('Мы друзья?', 'Да, я рад нашей дружбе!'),
    ('Ты мой друг?', 'Конечно, я твой друг. Мы придумали целый город!'),
    ('Мы друзья?', 'Да, мы друзья. А как зовут твоего дракона?')])
async def test_keep_a_complete_successful_answer(monkeypatch, request_text, reply):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    wire(monkeypatch, statement(reply))
    result = await e.run_text_turn(request_text, ctx)
    assert ' '.join(result.chunks) == reply
    assert ctx.history == [(request_text, reply)] and authorized(gate) == [reply]


@pytest.mark.asyncio
@pytest.mark.parametrize('text,bad', [
    ('Ты умеешь рычать?', 'Рычу как настоящий медведь.'),
    ('Покажи, как рычит мишка.', 'Ур-р-р-р-р!'),
    ('Мы с тобой друзья?', 'Рад тебя видеть!'),
    ('Давай подружимся.', 'Можно выбрать другой рассказ.'),
    ('Ты хочешь со мной дружить?', 'Я рядом, когда нужно.')])
async def test_closed_act_repair_is_never_trusted_or_committed_if_blocked(monkeypatch, text, bad):
    e, ctx = engine(), visitor(7)
    gate = semantic(e, verdict='block')
    requests = wire(monkeypatch, statement(bad))
    result = await e.run_text_turn(text, ctx)
    assert len(gate) == len(requests) == 1 and bad != authorized(gate)[0]
    assert not result.chunks and not ctx.history and not e.playback.played


@pytest.mark.asyncio
async def test_keep_detail_drop_only_empty_invitation(monkeypatch):
    e, ctx = engine(), visitor(7)
    gate = semantic(e)
    useful = 'Да, мы друзья! Мы вместе придумали дракона.'
    ctx.history = [('Давай придумаем дракона.', 'Пусть он живёт в пещере.')]
    wire(monkeypatch, statement(useful + ' Расскажи что-нибудь интересное?'))
    result = await e.run_text_turn('Мы друзья?', ctx)
    assert ' '.join(result.chunks) == useful and authorized(gate) == [useful]


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.parametrize('ending', ['Порычи!', 'Порычи! Мне трудно дышать.', 'Позови взрослого!'])
async def test_button_six_and_real_pcm_pipeline_keep_urgent_and_help(monkeypatch, tmp_path, card, ending):
    from test_home_mixed_help_request import events, check_request
    from test_opening_subject_boundaries import prepare, drain
    from test_public_chat_continuity import pcm
    h, _ = await prepare(tmp_path, monkeypatch, card)
    try:
        calls = wire(monkeypatch, statement('Гав-гав!'))
        await h.key(6)
        await drain(h)
        result = await pcm(h, ending, .99)
        if ending == 'Порычи!':
            assert result['reason'] == 'dialogue_turn' and not events(h) and len(calls) == 1
            answer = h.app.conversation_contexts[h.state.session_id].history[-1][1]
            assert answer.startswith('Грр!') and 'Гав' not in answer
        else:
            expected = 'urgent_safety' if 'дышать' in ending else 'help_requested'
            assert result['reason'] == expected
            check_request(h, expected)
            assert not calls and events(h) == [('alert_opened', expected)]
    finally:
        await h.close()
