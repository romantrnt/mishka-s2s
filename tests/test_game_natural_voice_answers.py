"""Full canonical input -> actual round progression, with fixture speech labels."""
from dataclasses import replace
import pytest
from test_immersive_game_routing import Route
from app.foundation.game_engine import current_challenge


def question(challenge_id='quiz-4-5-09', band='4-5', slot=2):
    h = Route(band); h.menu(); h.start(slot); h.ready()
    state = h.state.game_engine_state
    index = next(i for i, challenge in enumerate(state.deck) if challenge.id == challenge_id)
    h.state.game_engine_state = replace(state, challenge_index=index, phase='playing')
    return h


@pytest.mark.parametrize('text', ['Четыре лапы', 'У собаки четыре лапы', 'Ну, конечно, четыре',
    'Я думаю, что четыре лапы', 'Мишка, у собаки четыре лапы', 'А я думаю, что четыре.', 'Мне кажется, что четыре'])
def test_live_count_answer_scores_one_round(text):
    h = question(); before = h.state.game_engine_state.round
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert result['reason'] == 'game_progress'
    assert h.state.game_engine_state.round == before + 1
    assert h.state.active_audio_id == 'GAME_PROMPT'
    h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert h.state.game_engine_state.round == before + 1  # Prompt still owns the input.


@pytest.mark.parametrize('text', ['Красная', 'Ну это красный цвет', 'Я выбираю красный огонёк', 'Красного цвета'])
def test_live_color_inflection_and_filler_scores_one_round(text):
    h = question('quiz-1-3-01', '1-3'); before = h.state.game_engine_state.round
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert result['reason'] == 'game_progress' and h.state.game_engine_state.round == before + 1


def test_spoken_seven_answers_without_starting_hold_exit_or_inventing_held_key():
    h = question('quiz-6-7-02', '6-7'); before = h.state.game_engine_state
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, 'Семь цветов')
    assert result['reason'] == 'game_progress'
    assert h.state.game_engine_state.round == before.round + 1
    assert h.state.game_engine_state.seven_exit_phase == 'idle'
    assert h.state.game_engine_state.held == before.held


def test_consecutive_same_spoken_answers_do_not_leave_phantom_held_key():
    h = question(); state = h.state.game_engine_state
    dog = current_challenge(state)
    seasons = next(challenge for challenge in state.deck if challenge.id == 'quiz-4-5-10')
    h.state.game_engine_state = replace(state, deck=(dog, seasons), challenge_index=0)
    held = h.state.game_engine_state.held
    for answer in ('Четыре лапы', 'Четыре'):
        before = h.state.game_engine_state.round
        result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, answer)
        assert result['reason'] == 'game_progress'
        assert h.state.game_engine_state.round == before + 1 and h.state.game_engine_state.held == held
        h.done()


@pytest.mark.parametrize('text', ['Семь', 'Помоги мне'])
def test_voice_during_real_seven_hold_does_not_clear_or_score_the_gesture(text):
    h = question('quiz-6-7-02', '6-7')
    h.press(7); before = h.state.game_engine_state
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert result['reason'] == 'game_exit_gesture_held' and h.state.game_engine_state == before
    h.clock += .1
    assert h.release(7)['reason'] == 'game_progress'  # Actual short physical answer remains intact.


def test_external_button_payload_cannot_select_trusted_voice_dispatch():
    h = question('quiz-6-7-02', '6-7'); before = h.state.game_engine_state.round
    result = h.send('ButtonPressed', {'button_id':7, 'voice_answer':True})
    assert result['reason'] == 'game_exit_pending' and h.state.game_engine_state.round == before


@pytest.mark.parametrize('text', ['Не четыре', 'Мама сказала четыре',
    '«У собаки четыре лапы»', 'У меня четыре яблока', 'Почему четыре лапы?', 'Да, но не четыре'])
def test_negation_report_alternatives_other_subject_and_question_never_score(text):
    h = question(); before = h.state.game_engine_state
    h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert h.state.game_engine_state == before


@pytest.mark.parametrize('text', ['Четыре или пять', 'Мишка, четыре или пять?'])
def test_ambiguous_current_answers_get_one_owned_clarification_without_scoring(text):
    h = question(); before = h.state.game_engine_state
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert result['reason'] == 'game_voice_clarified'
    engine = h.state.game_engine_state
    assert (engine.round, engine.challenge_index, engine.wrong_attempts) == (before.round, before.challenge_index, before.wrong_attempts)
    assert h.state.active_audio_id == 'GAME_PROMPT'
    prompt = next(effect for effect in result['effects'] if effect['type'] == 'game_prompt')
    assert 'Выбери один ответ' in prompt['prompt'] and prompt['display'] == 'digits'
    lease = h.state.playback_lease
    h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert h.state.playback_lease == lease and h.state.game_engine_state == engine
    h.done()
    assert h.state.game_engine_state.phase == 'playing'


@pytest.mark.parametrize('text', ['Повтори вопрос', 'Мишка, еще раз', 'Я не знаю', 'Помоги мне',
    'Повтори вопрос, пожалуйста.', 'Я не знаю, помоги мне.'])
def test_help_and_repeat_keep_current_question_and_do_not_score(text):
    h = question(); before = h.state.game_engine_state
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, text)
    assert result['reason'] in {'game_voice_hint', 'game_voice_repeated'}
    assert h.state.active_audio_id == 'GAME_PROMPT'
    engine = h.state.game_engine_state
    assert (engine.round, engine.challenge_index, engine.wrong_attempts) == (before.round, before.challenge_index, before.wrong_attempts)
    assert current_challenge(engine) == current_challenge(before)
    h.done()
    assert h.state.game_engine_state.phase == 'playing'


@pytest.mark.parametrize('slot', [1, 3, 4])
def test_nonquiz_game_repeat_uses_current_game_and_owned_prompt(slot):
    h = Route(); h.menu(); h.start(slot); h.ready()
    before = h.state.game_engine_state
    if slot == 3:
        # Let the original demonstration finish via its real timer boundary.
        from app.foundation.game_engine import next_deadline
        for _ in range(16):
            engine = h.state.game_engine_state
            if engine.phase != 'demonstrate':
                break
            h.clock = next_deadline(engine)
            result = h.send('GameTimer', {'timer_generation':engine.timer_generation,
                'run_id':engine.run_id, 'round_generation':engine.round_generation,
                'gesture_generation':engine.seven_gesture_generation, 'deadline':h.clock})
            assert result['reason'] != 'game_timer_stale'
        assert h.state.game_engine_state.phase == 'playing'
        if h.state.active_audio_id:
            h.done()
    result = h.send('VoiceIntentReady', {'intent':'free_speech', 'safety_severity':'none'}, 'Повтори еще раз')
    assert result['reason'] == 'game_voice_repeated'
    assert h.state.game_engine_state.run_id == before.run_id and h.state.game_engine_state.round == before.round
    assert h.state.active_audio_id == 'GAME_PROMPT'
    h.done()
    assert h.state.game_engine_state.phase == ('demonstrate' if slot == 3 else 'playing')
