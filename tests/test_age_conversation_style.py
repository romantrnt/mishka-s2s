"""Ordinary conversation uses the verified listening level and complete thoughts."""
from dataclasses import replace
import json
import re

import pytest

from app.foundation.age_policy import POLICIES, policy_for_band
from app.foundation.s2s import DialogueResponseContract, ProfileContext
from app.foundation.system_prompt import build_system_prompt, drop_generic_invitation, unclear_reference
from test_dialogue_json_contract import context, engine, semantic, wire


DETAIL = 'У колеса нет уголков. Оно катится плавно. А кубик подпрыгивал бы на каждом углу.'


def visitor(age, card=False):
    state = {'mode': 'bear_dialogue', 'handset': 'up'}
    if card:
        fields = {'display_name': 'Саша', 'age_years': age,
                  'age_source': 'data14_age_years', 'birth_data_state': 'complete'}
        profile = ProfileContext.from_profile(fields)
    else:
        band = '1-3' if age <= 3 else '4-5' if age <= 5 else '6-7'
        fields = {'display_name': 'Саша'}
        profile = ProfileContext('Саша', age, band, 'exhibition_button')
        state.update(age_years=age, age_band=band, age_band_source='exhibition_button',
                     age_policy=policy_for_band(band, source='exhibition_button').as_dict())
    ctx = context(band=profile.age_band)
    ctx.profile = profile
    ctx.system_prompt = build_system_prompt(profile=fields, state=state, venue_context='clinical')
    return ctx


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True])
@pytest.mark.parametrize('age', range(1, 8))
async def test_age_boundaries_question_and_name_through_actual_schema(monkeypatch, age, card):
    ctx = visitor(age, card)
    e = engine()
    if age <= 3:
        response, tag, limit = 'Круглое колесо легко катится.', 'Малыш.', 8
    elif age <= 5:
        response, tag, limit = 'У колеса нет уголков. Оно легко катится по дорожке.', 'Дошкольник.', 18
    else:
        response, tag, limit = DETAIL, 'Старший дошкольник.', 30
    requests = wire(monkeypatch, json.dumps({'type': 'say', 'text': response}, ensure_ascii=False))
    gate = semantic(e)
    result = await e.run_text_turn('Почему колесо круглое?', ctx)
    assert not result.fallback_reason and ' '.join(result.chunks) == response and e.playback.played
    assert len(requests) == len(gate) == 1
    prompt = requests[0]['messages'][0]['content']
    assert tag in prompt and 'Саша' in prompt
    facts = json.loads(prompt.split('PROFILE_CONTEXT_DATA=', 1)[1].splitlines()[0])
    assert facts['age_years'] == age and facts['age_band'] == ctx.profile.age_band
    assert 'до 8 слов в 1–3 года, до 18 в 4–5 лет, до 30 в 6–7 лет' in prompt
    assert POLICIES[ctx.profile.age_band].max_words == limit
    assert ('YOUNG_SPEECH' in prompt) == (age <= 3)
    assert ('three related' in prompt) == (age >= 6)
    assert json.loads(gate[0]['messages'][-1]['content'])['candidate'] == response


@pytest.mark.parametrize('band,age,scope', [
    ('1-3', 2, 'ordinary'), ('3-5', 5, 'ordinary'), ('4-5', 5, 'ordinary'),
    ('5-7', None, 'ordinary'), ('6-7', 8, 'ordinary'), ('6-7', 5, 'ordinary'),
    ('6-7', 7, 'game'), ('6-7', 7, 'guided'), ('6-7', 7, 'support'),
])
def test_explanation_never_leaks_to_unconfirmed_age_or_another_scene(band, age, scope):
    ctx = context(band=band)
    ctx.profile = replace(ctx.profile, age=age)
    if scope == 'game':
        ctx._game_id = 'word_game'
    if scope == 'guided':
        ctx.guided_conversation = True
    if scope == 'support':
        ctx.node_id = 'support_intake'
    contract = DialogueResponseContract.from_context(ctx)
    assert not contract.allow_explanation
    assert not re.fullmatch(contract.text_pattern, DETAIL)
    with pytest.raises(ValueError):
        contract.to_xml(json.dumps({'type': 'say', 'text': DETAIL}))


def test_split_speech_preserves_total_budget_and_does_not_expand_leds_or_proposals():
    contract = DialogueResponseContract.from_context(visitor(7))
    assert contract.allow_explanation
    def line(count):
        return ' '.join(['Слово'] * count) + '.'
    good = ' '.join([line(10)] * 3)
    assert re.fullmatch(contract.text_pattern, good)
    assert contract.to_xml(json.dumps({'type': 'say', 'text': good})) == '<say>' + good + '</say>'
    for wrong in [good + ' Ещё.', good.replace('.', ' ещё.', 1), 'Раз. Два. Три. Четыре.']:
        assert not re.fullmatch(contract.text_pattern, wrong)
        with pytest.raises(ValueError):
            contract.to_xml(json.dumps({'type': 'say', 'text': wrong}))
    for shape in contract.schema()['oneOf']:
        props = shape['properties']
        if 'text' in props and props['type']['enum'] != ['say']:
            assert not re.fullmatch(props['text']['pattern'], DETAIL)


@pytest.mark.asyncio
async def test_entire_response_must_clear_gate_including_last_part(monkeypatch):
    e, ctx = engine(), visitor(7)
    wire(monkeypatch, json.dumps({'type': 'say', 'text': DETAIL}, ensure_ascii=False))
    gate = semantic(e, verdict='block')
    result = await e.run_text_turn('Почему колесо круглое?', ctx)
    assert len(gate) == 1 and json.loads(gate[0]['messages'][-1]['content'])['candidate'] == DETAIL
    assert not result.chunks and not ctx.history and not e.playback.played


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [2, 5, 7])
@pytest.mark.parametrize('words,answer,heard', [
    ('Мы друзья?', 'Да, мы друзья. Расскажи что-нибудь интересное!', 'Да, мы друзья.'),
    ('Меня зовут Саша', 'Рад тебя видеть!', 'Рад тебя слышать!'),
    ('Я научилась кататься!', 'Ты едешь сама! Куда поедем?', 'Ты едешь сама! Куда поедем?'),
    ('Мне грустно', 'Грустно, когда друг уезжает.', 'Грустно, когда друг уезжает.'),
    ('Повтори точно', 'Да, мы друзья. Расскажи что-нибудь!', 'Да, мы друзья. Расскажи что-нибудь!'),
])
async def test_only_stock_tail_removed_before_validation_and_audio(monkeypatch, age, words, answer, heard):
    e, ctx = engine(), visitor(age)
    wire(monkeypatch, json.dumps({'type': 'say', 'text': answer}, ensure_ascii=False))
    gate = semantic(e)
    result = await e.run_text_turn(words, ctx)
    assert ' '.join(result.chunks) == heard and ctx.history[-1] == (words, heard)
    assert len(gate) == 1 and json.loads(gate[0]['messages'][-1]['content'])['candidate'] == heard


@pytest.mark.parametrize('words,reply', [
    ('Расскажи', 'Мне нравится эта тема. Расскажи что-нибудь!'),
    ('Где мама?', 'Позови взрослого рядом. Расскажи что-нибудь!'),
    ('Я не знаю', 'Да, ты прав. Расскажи что-нибудь!'),
    ('Я был в лесу', 'В лесу пахнет мхом. А в твоём лесу есть река?'),
    ('Спой «Расскажи»', 'Вот наша песня. Расскажи что-нибудь!'),
])
def test_content_quotes_and_help_remain_intact(words, reply):
    assert drop_generic_invitation(words, reply) is None


@pytest.mark.parametrize('question', ['Они друзья?', 'Он уехал?', 'Она спит?'])
def test_own_name_is_not_an_antecedent_but_a_third_party_is(question):
    assert unclear_reference(question, [('Меня зовут Саша', 'Рад знакомству.')], name='Саша')
    assert not unclear_reference(question, [('Меня зовут друзья', 'Куда?')], name='Саша')
    assert not unclear_reference(question, [('У меня живут кот и пёс', 'Как их зовут?')], name='Саша')


@pytest.mark.asyncio
async def test_after_self_introduction_short_ambiguity_still_requires_clarification(monkeypatch):
    e, ctx = engine(), visitor(2)
    ctx.history = [('Меня зовут Саша.', 'Рад тебя слышать.')]
    replies = iter(['Ого, расскажи о них!', 'Ты про нас с тобой?'])
    requests = wire(monkeypatch, lambda _: json.dumps({'type': 'say', 'text': next(replies)}))
    gate = semantic(e)
    result = await e.run_text_turn('Они друзья?', ctx)
    assert len(requests) == 2
    # The first model answer cannot clarify the unknown referent. Validate
    # its original wording before any rewrite; only the second can be spoken.
    assert [json.loads(q['messages'][-1]['content'])['candidate'] for q in gate] == [
        'Ого, расскажи о них!', 'Ты про нас с тобой?']
    assert result.chunks == ('Ты про нас с тобой?',)
    assert 'Ого' not in str(ctx.history)
