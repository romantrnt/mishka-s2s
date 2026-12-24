"""An animal homonym is spoken clearly without changing the private word chain."""
import pytest
from dataclasses import replace

from app.foundation import word_game as rules
from test_word_game_rules import start


ANIMAL_TURN = rules.WordState(('кот', 'трактор', 'рысь', 'сыр', 'рис', 'сова', 'автобус'), 'с')


@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
def test_crab_reply_keeps_its_lemma_and_letter_within_the_young_speech_budget(band):
    state = ANIMAL_TURN
    turn = rules.play('Я назову сахар.', state, band)
    # The fourth turn uses a terse cue. Name the animal to resolve the
    # homonym without changing its lemma or losing the next-letter clue.
    expected = ('Речной рак, тебе на букву К.' if band == '1-3'
                else 'Речной рак. Твоё слово на букву К.')
    assert turn.accepted and turn.text == expected
    assert len(turn.text.split()) <= 8 and turn.text.count('.') == (1 if band == '1-3' else 2)
    assert turn.state.used == (*state.used, 'сахар', 'рак')
    assert turn.state.required == 'к'
    assert rules.play('Карандаш', turn.state, band).accepted
    repeated = rules.play('Раком', turn.state, band)
    assert not repeated.accepted and repeated.state is turn.state


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
async def test_actual_app_commits_the_same_crab_lemma_after_its_validated_speech(band):
    h, render = await start(band)
    try:
        context = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')
        context._word_state = ANIMAL_TURN
        context.turns = 3
        h.state.game_engine_state = replace(h.state.game_engine_state, round=3)
        result = await h.send('SpeechReceived', text='Я назову сахар.')
        if band == '1-3':
            assert result['reason'] == 'word_game_finished'
            assert h.state.mode == 'bear_dialogue' and h.state.game_engine_state is None
            assert render.texts == ['Спасибо, мы вернулись к разговору.']
            return
        assert result['reason'] == 'word_game_turn_finished'
        assert render.texts == ['Речной рак. Твоё слово на букву К.']
        current = h.app.conversation_contexts[h.state.session_id]
        assert current._word_state.used == (*ANIMAL_TURN.used, 'сахар', 'рак')
        assert current._word_state.required == 'к' and current.turns == 4
    finally:
        await h.close()
