"""Public synthetic scenarios. Never load a visitor's transcript or audio."""
import pytest
from app.foundation import word_game
from app.foundation.activity_requests import named_game_candidate
from app.foundation.game_engine import (IMMERSIVE_GAME_SPECS, advance, desired_buttons,
    game_answer_buttons, start)
from app.foundation.menu_content import catalogue_choice


@pytest.mark.parametrize('seed', range(12))
def test_public_opener_bag_is_complete_and_agrees_with_approved_answer(seed):
    recent = ()
    previous = None
    for _ in range(2):
        words = []
        for _ in word_game.OPENERS:
            word, recent = word_game.choose_opening(seed, recent)
            assert word != previous
            previous = word
            words.append(word)
            required = word_game.next_letter(word)
            state = word_game.opening_state(word)
            assert state.used == (word,) and state.required == required
            assert word_game.opening_parts('1-3', word)[-1].endswith(f'букву {required.upper()}.')
            assert any(word_game.play(w, state, '4-5').accepted
                       for w in word_game.WORDS if w.startswith(required))
        assert set(words) == set(word_game.OPENERS)


@pytest.mark.parametrize('utterance,expected', [
    ('А я хочу потыкать кнопочки', 'free_lights'),
    ('Можно я понажимаю на кнопки?', 'free_lights'),
    ('Мишка, давай немного пощёлкаю по кнопкам', 'free_lights'),
    ('Хочу потыкать кнопочки лифта', None), ('Почему светятся кнопки?', None),
    ('Я не хочу потыкать кнопочки', None), ('Мама хочет потыкать кнопочки', None),
    ('Он сказал: «Я хочу потыкать кнопочки»', None), ('Хочу потыкать кнопочки или послушать сказку', None),
    ('Можно потыкать кнопочки? Нет, не надо', None),
])
def test_button_play_has_one_candidate_not_an_execution_command(utterance, expected):
    assert named_game_candidate(utterance) == expected
    if expected:
        assert catalogue_choice(utterance, 'game_menu', '4-5', game_specs=IMMERSIVE_GAME_SPECS) == expected
        assert catalogue_choice(utterance, 'game_menu', '4-5', game_specs=()) is None


@pytest.mark.parametrize('age', ['1-3', '4-5', '6-7'])
@pytest.mark.parametrize('game', ['find_pair', 'press_together', 'catch_light'])
def test_twelve_teaching_and_extended_rounds_are_solvable_at_any_age(age, game):
    state = start(game, sequence=0, now=0., selection_button=0, immersive=True,
                  quiet_start=True, age_band=age, seed=13)
    reached = set()
    def send(edge, key):
        nonlocal state
        out = advance(state, edge=edge, button=key, now=state.last_time+.1,
                      sequence=state.last_sequence+1)
        state = out.state
        return out
    for i in range(18):
        keys = desired_buttons(state)
        reached.update(keys)
        assert set(keys) <= set(game_answer_buttons(state))
        if game == 'press_together':
            a,b = reversed(keys) if i % 2 else keys
            send('ButtonPressed', a)
            assert send('ButtonPressed', b).status == 'progress'
            send('ButtonReleased', b); send('ButtonReleased', a)
        else:
            for b in keys:
                send('ButtonPressed', b); send('ButtonReleased', b)
        assert state.round == i+1
    assert reached == set(range(1, 5 if age == '1-3' else 8))

@pytest.mark.asyncio
async def test_nondefault_opener_is_spoken_and_used_by_real_game_context():
    from test_contextual_game_flow import Harness
    from test_conversation_catalogue_gateway import quick_public_audio
    h = Harness(band='4-5')
    h.state.word_deck_seed = 0
    render = quick_public_audio(h)
    try:
        await h.launch('word_game')
        word = h.state.game_engine_state.word_opener
        assert word != 'кот'
        actual = h.app._bounded_dialogue_context(h.state.session_id, game_id='word_game')._word_state
        assert actual == word_game.opening_state(word)
        assert any(word_game.opening_cue(word) in part for part in render.texts)
        valid = next(w for w in word_game.WORDS if w.startswith(actual.required)
                     and word_game.play(w, actual, '4-5').accepted)
        result = await h.send('SpeechReceived', text=valid)
        assert result['reason'] == 'word_game_turn_finished'
        assert h.state.game_engine_state.round == 1
    finally:
        await h.close()


@pytest.mark.parametrize('seven_first', [True, False])
def test_overlapped_islands_with_seven_count_both_in_same_round(seven_first):
    from dataclasses import replace
    state = start('find_pair', sequence=0, now=0., selection_button=0, immersive=True,
                  quiet_start=True, age_band='6-7', seed=11)
    state = next(g for i in range(6, 12) if 7 in desired_buttons(g := replace(state, round=i)))
    before = state.round
    other = next(k for k in desired_buttons(state) if k != 7)
    a, b = (7, other) if seven_first else (other, 7)
    for edge, key in [('ButtonPressed', a), ('ButtonPressed', b),
                      ('ButtonReleased', b), ('ButtonReleased', a)]:
        out = advance(state, edge=edge, button=key, now=state.last_time+.1,
                      sequence=state.last_sequence+1)
        assert out.status != 'exit_requested'
        state = out.state
    assert state.round == before+1
