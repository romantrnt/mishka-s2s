"""Child-facing rules through real application/validation with RAM audio ports."""
import pytest

from app.foundation import word_game as rules
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio


@pytest.mark.parametrize('band', ['1-3', '3-5', '4-5', '5-7', '6-7'])
@pytest.mark.parametrize('phrase,letter', [('Моё слово банан!', 'н'), ('Я назову сыр.', 'р')])
def test_every_age_replies_on_the_child_words_last_letter(band, phrase, letter):
    turn = rules.play(phrase, rules.WordState(), band)
    assert turn.accepted and turn.state.used[-1].startswith(letter)
    assert turn.state.required == rules.next_letter(turn.state.used[-1])
    assert turn.state.required.upper() in turn.text


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
async def test_mishka_opens_then_invalid_answer_keeps_the_same_expected_letter(band):
    h = Harness(band=band)
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        assert any('Моё слово — кот. Теперь твоё слово на букву Т.' in text for text in render.texts)
        context = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')
        opening = context._word_state
        assert opening.used == ('кот',) and opening.required == 'т' and context.turns == 0
        for invalid in ('Банан.', 'Сыр.', 'Кот или трактор'):
            render.texts.clear()
            result = await h.send('SpeechReceived', text=invalid)
            context = h.app.conversation_contexts[h.state.session_id]
            assert result['reason'] == 'word_game_retry_finished'
            assert context._word_state == opening and context.turns == h.state.game_engine_state.round == 0
            assert len(render.texts) == 1 and 'Т' in render.texts[0]
            assert len(render.texts[0].split()) <= 8
        render.texts.clear()
        result = await h.send('SpeechReceived', text='Мишка, я назову трактор!')
        context = h.app.conversation_contexts[h.state.session_id]
        assert result['reason'] == 'word_game_turn_finished'
        assert context._word_state.used == ('кот', 'трактор', 'рысь')
        assert context._word_state.required == 'с' and context.turns == h.state.game_engine_state.round == 1
        assert len(render.texts) == 1 and 'Рысь' in render.texts[0] and 'С' in render.texts[0]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_aborted_exit_preserves_the_chain_then_reentry_starts_a_new_game():
    h = Harness(band='4-5')
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        await h.send('SpeechReceived', text='Трактор')
        context = h.app.conversation_contexts[h.state.session_id]
        committed = context._word_state
        render.texts.clear()
        await h.key(7, duration=1.)
        assert h.state.mode == 'game_active' and h.state.active_audio_id == 'GAME_PROMPT'
        assert all('Моё слово — кот' not in text for text in render.texts)
        await h.done()
        assert h.app.conversation_contexts[h.state.session_id]._word_state == committed
        assert (await h.send('SpeechReceived', text='Сыр'))['reason'] == 'word_game_turn_finished'
        assert (await h.send('SpeechReceived', text='Не хочу играть'))['reason'] == 'game_exited_by_voice'
        while h.state.active_audio_id:
            await h.done()
        render.texts.clear()
        await h.launch('word_game')
        fresh = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')
        new_word = h.state.game_engine_state.word_opener
        assert new_word != 'кот'
        assert fresh is not context and fresh._word_state == rules.opening_state(new_word)
        assert any(rules.opening_cue(new_word) in text for text in render.texts)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
@pytest.mark.parametrize('phrase,prior,required,letter', [('Моё слово банан!', 'хлеб', 'б', 'н'),
    ('Я назову сыр.', 'автобус', 'с', 'р')])
async def test_whole_asr_answer_uses_the_owned_letter_and_real_validated_reply(band, phrase, prior, required, letter):
    from app.foundation.s2s import MockSpeechRecognizer
    from test_game_audio_reminder_race import SPEECH, SILENCE

    h = Harness(band=band)
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        context = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')
        context._word_state = rules.WordState((prior,), required)
        render.texts.clear()
        h.app.s2s_audio.recognizer = MockSpeechRecognizer(phrase, .99)
        h.seq += 1
        result = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        context = h.app.conversation_contexts[h.state.session_id]
        assert result['reason'] == 'word_game_turn_finished'
        assert context._word_state.used[-1].startswith(letter)
        assert len(render.texts) == 1
        # Feedback may include occasional praise. Check the actual
        # committed bear word and next cue, independently of that prefix.
        spoken = rules.spelling(render.texts[0])
        assert context._word_state.used[-1] in spoken.replace(',', ' ').replace('!', ' ').replace('.', ' ').split()
        assert f"на букву {context._word_state.required}." in spoken
        assert context.turns == h.state.game_engine_state.round == 1
    finally:
        await h.close()
