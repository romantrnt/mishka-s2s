"""An animal homonym is spoken clearly without changing the private word chain."""
import pytest

from app.foundation import word_game as rules
from test_word_game_rules import start


@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
def test_crab_reply_keeps_its_lemma_and_letter_within_the_young_speech_budget(band):
    state = rules.WordState(('кот', 'трактор', 'рысь'), 'с')
    turn = rules.play('Я назову сыр.', state, band)
    assert turn.accepted and turn.text == 'Речной рак, твоё слово на букву К.'
    assert len(turn.text.split()) <= 8 and turn.text.count('.') == 1
    assert turn.state.used == ('кот', 'трактор', 'рысь', 'сыр', 'рак')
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
        context._word_state = rules.WordState(('кот', 'трактор', 'рысь'), 'с')
        context.turns = 1
        result = await h.send('SpeechReceived', text='Я назову сыр.')
        assert result['reason'] == 'word_game_turn_finished'
        assert render.texts == ['Речной рак, твоё слово на букву К.']
        current = h.app.conversation_contexts[h.state.session_id]
        assert current._word_state.used == ('кот', 'трактор', 'рысь', 'сыр', 'рак')
        assert current._word_state.required == 'к' and current.turns == 2
    finally:
        await h.close()
