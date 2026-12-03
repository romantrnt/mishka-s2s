"""Dictionary and ordinary spoken-answer regressions; not real microphone evidence."""
import pytest

from app.foundation.word_game import WordState, noun, play
from test_word_game_rules import start


@pytest.mark.parametrize('word', ['машина', 'ложка', 'лук', 'цвет', 'коса'])
def test_initial_common_word_is_not_rejected_for_an_unrelated_declension(word):
    assert noun(word, '4-5') == (word, None)
    assert play(word, WordState(), '4-5').accepted


@pytest.mark.parametrize('phrase', [
    'Мишка, кот!', 'Мишка кот', 'Мишка моё слово кот', 'Я хочу сказать кот',
    'Я говорю кот', 'А давай кот', 'Ну кот', 'Мишка, ну давай кот',
    'Моё слово: кот', 'Может быть кот',
])
def test_one_known_word_inside_a_spoken_answer_is_a_move(phrase):
    assert noun(phrase, '4-5') == ('кот', None)


@pytest.mark.parametrize('phrase', [
    'Роман', 'Вера', 'Роза', 'Мишка не кот', 'А давай кот или слон',
    'Мама сказала кот', 'Я хочу сказать кот и слон', 'Не хочу сказать кот',
])
def test_real_ambiguity_or_reported_speech_is_not_a_move(phrase):
    assert noun(phrase, '4-5')[0] is None


def test_mishka_is_still_a_legal_word_and_not_always_an_address():
    assert noun('Мишка', '4-5') == ('мишка', None)
    assert noun('Моё слово мишка', '4-5') == ('мишка', None)


@pytest.mark.parametrize('phrase', ['слово', 'Слово слово', 'Моё слово слово', 'Я назову слово'])
def test_word_itself_is_a_noun_not_only_an_answer_introduction(phrase):
    assert noun(phrase, '4-5') == ('слово', None)
    assert play(phrase, WordState(), '4-5').accepted


def test_two_candidate_nouns_are_not_collapsed_by_removing_word():
    assert noun('Кот слово', '4-5')[0] is None


@pytest.mark.parametrize('phrase,word', [('Кот, например.', 'кот'), ('Моё слово кот например', 'кот'),
    ('Кот тогда', 'кот'), ('Слово например', 'слово')])
def test_trailing_answer_particles_do_not_hide_a_valid_candidate(phrase, word):
    assert noun(phrase, '4-5') == (word, None)


@pytest.mark.parametrize('phrase', ['Я не знаю', 'Мишка я не знаю', 'Мишка, я не знаю, что сказать',
    'Я не знаю что назвать, пожалуйста'])
def test_natural_help_still_gives_a_clue_without_consuming_a_move(phrase):
    from app.foundation.word_game_hints import local_hint_request
    state = WordState()
    assert local_hint_request(phrase)
    result = play(phrase, state, '4-5')
    assert not result.accepted and result.state is state
    assert result.hint_level == 1 and 'Не понял слово' not in result.text


@pytest.mark.parametrize('phrase', ['Я не знаю, мне страшно', 'Мишка я не знаю, мне больно',
    'Я не знаю как позвать взрослого'])
def test_natural_help_does_not_capture_safety_or_caregiver_requests(phrase):
    from app.foundation.word_game_hints import local_hint_request
    assert not local_hint_request(phrase)


def test_uncertain_answers_give_bounded_specific_feedback_and_a_usable_example():
    state = WordState()
    first = play('кот или слон', state, '1-3')
    assert not first.accepted and first.state is state
    assert 'Не понял слово' in first.text and first.hint_level == 1
    second = play('кот или слон', state, '1-3', hint_level=first.hint_level)
    final = play('кот или слон', state, '1-3', hint_level=second.hint_level)
    assert 'Например,' in second.text and 'удерживай стрелочку' in final.text
    assert first.hint_level == 1 and second.hint_level == final.hint_level == 2
    assert all(len(turn.text.split()) <= 8 for turn in (first, second, final))
    word = second.text.split('Например, ', 1)[1].split(',', 1)[0]
    assert play(word, state, '1-3', hint_level=final.hint_level).accepted


@pytest.mark.asyncio
async def test_natural_answer_advances_real_application_round_after_a_retry():
    h, render = await start('4-5')
    try:
        retry = await h.send('SpeechReceived', text='Кот или слон')
        assert retry['reason'] == 'word_game_retry_finished'
        context = h.app.conversation_contexts[h.state.session_id]
        assert context._word_state.used == ('кот',) and context._word_state.required == 'т'
        assert context._word_hint_level == 1 and context.turns == 0
        for phrase, word, required, answer, next_letter in [
                ('Мишка моё слово трактор', 'трактор', 'т', 'рысь', 'с'),
                ('Я хочу сказать сирень', 'сирень', 'с', 'небо', 'о'),
                ('Моё слово огурец', 'огурец', 'о', 'цветок', 'к')]:
            assert context._word_state.required == required
            result = await h.send('SpeechReceived', text=phrase)
            assert result['reason'] == 'word_game_turn_finished'
            context = h.app.conversation_contexts[h.state.session_id]
            assert context._word_state.used[-2:] == (word, answer) and context._word_hint_level == 0
            assert context._word_state.required == next_letter
        assert context.turns == h.state.game_engine_state.round == 3
        assert len(render.texts) == 4
        committed = context._word_state
        repeated = await h.send('SpeechReceived', text='Моё слово кот')
        assert repeated['reason'] == 'word_game_retry_finished'
        assert context._word_state == committed and 'уже было' in render.texts[-1]
        assert context.turns == h.state.game_engine_state.round == 3
    finally:
        await h.close()


@pytest.mark.parametrize('spoken,lemma', [('машины','машина'),('машиной','машина'),('машине','машина'),('теплотрассы','теплотрасса'),('тарелки','тарелка'),('тетради','тетрадь'),('людей','человек'),('детьми','ребёнок'),('зонтами','зонт')])
def test_inflected_common_nouns_do_not_become_unrelated_surnames(spoken,lemma):
    from app.foundation.word_game import noun
    assert noun(spoken,'5-7')==(lemma,None)

@pytest.mark.parametrize('spoken',['Роман','Романа','Роза','розы','Вера','Лилия','лилии','Москва','Москвы','кот или слон','не кот'])
def test_names_and_multiple_answers_still_require_clarification(spoken):
    from app.foundation.word_game import noun
    assert noun(spoken,'5-7')[0] is None
