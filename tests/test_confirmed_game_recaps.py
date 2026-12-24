"""Only confirmed gameplay earns a brief repeat; accessibility stays intact."""
import re
import pytest
from app.foundation.canonical_contract import CanonicalRuntime, CanonicalState
from app.foundation.game_engine import current_challenge, start
from app.foundation.game_presentation import GamePresentationMixin
from app.foundation.word_game import opening_cue
from test_immersive_game_routing import Route


def prompt_from(result):
    return next(e for e in result['effects'] if e['type'] == 'game_prompt')


def spoken_words(effect):
    return len(re.findall(r'[а-яёА-ЯЁ]+', ' '.join(
        text for text, _, _ in GamePresentationMixin()._game_prompt_segments(effect))))


def first_quiz_prompt(route):
    route.start(2)
    result = route.done()
    return prompt_from(result)


def accept_quiz_answer(route):
    target = current_challenge(route.state.game_engine_state).answer
    route.press(target); route.release(target)
    route.done()


@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
@pytest.mark.parametrize('resume_kind', ['failure','repeat'])
def test_only_real_prior_quiz_progress_and_held_exit_can_shorten_recap(band,resume_kind):
    route = Route(band)
    route.menu()
    first = first_quiz_prompt(route)
    assert 'пока не загорятся все кнопки' in first['rules_intro']
    route.done()
    for _ in range(2):
        accept_quiz_answer(route)
    assert route.state.game_engine_state.round == 2
    route.press(7); route.clock += 5.1; route.release(7)
    assert route.state.mode == 'game_menu'
    assert route.state.dialogue_memory.last_game['completed_rounds'] == 2
    route.start(2)
    # Warming/previews before any delivery must not consume the pending choice.
    preview = route.runtime.describe_game_prompt(route.state)
    preview_again = route.runtime.describe_game_prompt(route.state)
    original = route.runtime.describe_game_prompt(route.state, full_intro=True)
    again = prompt_from(route.done())
    assert preview == preview_again
    for field in ('prompt','rules_intro','exit_hint','answer_buttons','display','challenge_id','options'):
        assert preview[field] == again[field]
    assert again['prompt'] == original['prompt']
    assert again['answer_buttons'] == original['answer_buttons'] and again['display'] == original['display']
    if band == '1-3':
        assert again['rules_intro'] == original['rules_intro']
    else:
        assert 'удерживай стрелочку' in again['rules_intro']
        assert spoken_words(original) - spoken_words(again) >= 6
        print(f'quiz {band}: {spoken_words(original)} -> {spoken_words(again)} Russian words')
    # A failed first announcement or explicit repeat restores the full
    # instruction; neither can silently consume the recap.
    if resume_kind == 'failure':
        replay = route.send('AudioFailed', {'response_id': route.state.active_audio_id,
                                            'playback_lease': route.state.playback_lease})
    else:
        route.done()
        replay = route.send('VoiceIntentReady', {'intent':'free_speech','safety_severity':'none'},
                            'Повтори вопрос')
        assert replay['reason'] == 'game_voice_repeated'
    retry = prompt_from(replay)
    assert retry['rules_intro'] == original['rules_intro']


@pytest.mark.parametrize('scenario', ['level_only','zero','different_game','voice_exit','new_visit'])
def test_unconfirmed_or_absent_experience_cannot_skip_full_instruction(scenario):
    state = CanonicalState('synthetic', age_band='6-7')
    # Simulate only public structured facts; a fake level is not proof.
    state.game_progress['quiz'] = 8
    if scenario != 'level_only':
        state.dialogue_memory.last_game = {
            'game_id': 'word_game' if scenario == 'different_game' else 'quiz',
            'run_id': '1'*32, 'terminal_reason': 'game_exited_by_voice' if scenario == 'voice_exit' else 'game_completed',
            'completed_rounds': 0 if scenario == 'zero' else 8}
    if scenario == 'new_visit':
        state = CanonicalState('next-synthetic-visit', age_band='6-7')
    engine = start('quiz', sequence=0, now=0., selection_button=2, age_band='6-7')
    assert CanonicalRuntime._game_intro_mode(state, engine) == 'full'


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
async def test_real_word_rounds_preserve_new_opening_and_accessible_exit_on_return(band):
    from test_contextual_game_flow import Harness
    from test_conversation_catalogue_gateway import quick_public_audio
    h = Harness(band=band)
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        for word in ('Трактор','Сыр'):
            result = await h.send('SpeechReceived', text=word)
            assert result['reason'] == 'word_game_turn_finished'
        await h.key(7,duration=6.)
        while h.state.active_audio_id:
            await h.done()
        assert h.state.dialogue_memory.last_game['completed_rounds'] == 2
        render.texts.clear()
        await h.launch('word_game')
        engine = h.state.game_engine_state
        assert engine.word_opener == 'лиса' and engine.round == 0
        cue = opening_cue(engine.word_opener)
        assert any(cue in part for part in render.texts)
        assert any('удерживай стрелочку' in part for part in render.texts)
        if band == '1-3':
            assert any('Играем в слова на последнюю букву' in part for part in render.texts)
        elif band == '4-5':
            assert any('Называй слова на последнюю букву, без повторов.' in part for part in render.texts)
        else:
            assert any('Играем на последнюю букву, без имён и повторов.' in part for part in render.texts)
        actual = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')._word_state
        assert actual.used == ('лиса',) and actual.required == 'а'
        full = h.app.canonical_runtime.describe_game_prompt(h.state, full_intro=True)
        assert full['word_opening_parts'][-1] == cue
        if band != '1-3':
            rule = ("Называй слова на последнюю букву, без повторов." if band == '4-5'
                    else "Играем на последнюю букву, без имён и повторов.")
            parts = (rule, "Для выхода удерживай стрелочку.", cue)
            assert all(any(value in part for part in render.texts) for value in parts)
            brief_words = len(re.findall(r'[а-яёА-ЯЁ]+',' '.join(parts)))
            assert spoken_words(full) - brief_words >= 8
            print(f'word_game {band}: {spoken_words(full)} -> {brief_words} Russian words')
    finally:
        await h.close()


def test_full_completion_without_previous_held_exit_keeps_visual_hold_instruction():
    route = Route('6-7')
    route.menu(); first_quiz_prompt(route); route.done()
    for _ in range(8):
        accept_quiz_answer(route)
    assert route.state.mode == 'game_menu'
    result = route.state.dialogue_memory.last_game
    assert result['completed_rounds'] == 8 and result['terminal_reason'] == 'game_completed'
    while route.state.active_audio_id:
        route.done()
    route.start(2)
    recap = route.runtime.describe_game_prompt(route.state)
    assert recap['rules_intro'].startswith('Выбери цвет или цифру.')
    assert 'пока не загорятся все кнопки' in recap['rules_intro']
