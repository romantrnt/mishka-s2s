"""Deterministic own-word variety keeps the real letter, dictionary and turn owner."""
from dataclasses import replace

import pytest

from app.foundation import word_game as rules
from app.foundation.word_game_hints import example_for


BANDS = ('1-3', '3-5', '4-5', '5-7', '6-7')


@pytest.mark.parametrize('band', BANDS)
def test_same_reply_letter_visits_existing_animal_food_and_object_categories(band):
    state = rules.opening_state()
    assert state.used == ('кот',) and state.required == 'т'
    for child, expected in (('трактор', 'рысь'), ('сыр', 'рис'), ('сахар', 'робот')):
        before = state
        turn = rules.play(child, state, band)
        assert turn.accepted and turn.state.used[-1] == expected
        assert rules.play(child, before, band) == turn
        assert expected.startswith(rules.next_letter(child))
        assert turn.state.required == rules.next_letter(expected)
        assert len(turn.state.used) == len(set(turn.state.used))
        assert rules.noun(expected, band) == (expected, None)
        state = turn.state


def second_reply_state():
    return rules.play('трактор', rules.opening_state(), '4-5').state


def test_missing_preferred_category_falls_forward_to_an_existing_legal_word(monkeypatch):
    monkeypatch.setattr(rules, 'FOOD', ())
    turn = rules.play('сыр', second_reply_state(), '4-5')
    assert turn.accepted and turn.state.used[-1] == 'робот' and turn.state.required == 'т'


def test_repeated_preferred_words_are_skipped_without_fabricating_a_new_one():
    state = rules.WordState(('кот', 'рис', 'рыба', 'трактор', 'рысь',
                             'каша', 'акула', 'сыр', 'собака'), 'с')
    turn = rules.play('сахар', state, '4-5')
    assert turn.accepted and turn.state.used[-1] == 'робот'
    assert len(turn.state.used) == len(set(turn.state.used))


def test_dictionary_rejected_preferred_candidates_are_not_spoken(monkeypatch):
    original = rules.noun
    observed = []
    def checked(text, band):
        observed.append((text, band))
        return (None, 'uncertain') if text in ('рис', 'рыба') else original(text, band)
    monkeypatch.setattr(rules, 'noun', checked)
    turn = rules.play('сыр', second_reply_state(), '4-5')
    assert turn.accepted and turn.state.used[-1] == 'робот'
    assert ('рис', '4-5') in observed and ('рыба', '4-5') in observed


def test_exhausted_catalogue_does_not_consume_a_word_or_round(monkeypatch):
    state = rules.opening_state()
    for name in ('ANIMALS', 'FOOD', 'OBJECTS'):
        monkeypatch.setattr(rules, name, ())
    turn = rules.play('трактор', state, '4-5')
    assert not turn.accepted and turn.state is state


@pytest.mark.parametrize('band', BANDS)
def test_retry_and_hints_keep_the_next_category_and_offer_the_required_letter(band):
    state = second_reply_state()
    rejected = rules.play('банан', state, band)
    first = rules.play('Помоги', rejected.state, band)
    second = rules.play('Помоги', first.state, band, hint_level=first.hint_level)
    assert not rejected.accepted and not first.accepted and not second.accepted
    assert rejected.state is first.state is second.state is state
    example = example_for(state, band)
    assert example and rules.spelling(example).startswith(state.required)
    assert rules.spelling(example) not in state.used and rules.play(example, state, band).accepted
    assert example in second.text
    assert rules.play('сыр', second.state, band).state.used[-1] == 'рис'


def test_pending_continuation_and_correction_use_the_chosen_chain_state():
    previous = second_reply_state()
    proposed = rules.play('слон', previous, '4-5').state
    assert proposed.used[-1] == 'небо' and proposed.required == 'о'
    reserved = replace(previous, pending=proposed)
    continuation = rules.play('огурец', reserved, '4-5')
    correction = rules.play('сыр', reserved, '4-5')
    assert continuation.accepted and continuation.state.used[-1] == 'цветок'
    assert correction.accepted and correction.state.used[-1] == 'рис'
    assert 'слон' in continuation.state.used and 'слон' not in correction.state.used


@pytest.mark.parametrize('band,limit', [('1-3', 4), ('4-5', 5), ('6-7', 6)])
@pytest.mark.asyncio
async def test_real_app_varied_chain_keeps_age_bound_and_nonconsuming_hint(band, limit):
    from test_contextual_game_flow import Harness
    from test_conversation_catalogue_gateway import quick_public_audio
    h = Harness(band=band)
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        sid = h.state.session_id
        for index in range(limit):
            context = h.app._bounded_dialogue_context(sid, game_id='word_game')
            state = context._word_state
            if index == 1:
                moves = context.turns
                await h.send('SpeechReceived', text='Помоги')
                context = h.app.conversation_contexts[sid]
                assert context._word_state == state and context.turns == moves
            child = next(word for word in rules.WORDS if rules.play(word, state, band).accepted)
            result = await h.send('SpeechReceived', text=child)
            assert result['reason'] == ('word_game_finished' if index == limit - 1 else 'word_game_turn_finished')
        assert h.state.mode == 'bear_dialogue' and h.state.game_engine_state is None
        assert 'вернулись к разговору' in render.texts[-1]
    finally:
        await h.close()


@pytest.mark.parametrize('child,letter', [('мышью', 'ш'), ('конь', 'н'), ('попугай', 'й')])
def test_category_fallback_keeps_the_existing_terminal_letter_rule(child, letter):
    turn = rules.play(child, rules.WordState(), '4-5')
    assert turn.accepted and turn.state.used[-1].startswith(letter)
    assert turn.state.required == rules.next_letter(turn.state.used[-1])
