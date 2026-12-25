"""Avoid repeating an answer-equivalent question before the authored deck is exhausted."""
import pytest
from app.foundation.game_content import BANDS, _BANKS, build_deck
from app.foundation.game_engine import current_challenge
from test_game_menu_direct_choice import menu_at


@pytest.mark.parametrize('band', BANDS)
def test_every_seed_sample_is_unique_by_prompt_as_well_as_id(band):
    primary = {q.id for q in _BANKS['quiz'][band]}
    for seed in range(1000):
        deck = build_deck('quiz', band, seed=seed)
        assert len(deck) == 38
        assert len({q.id for q in deck}) == len({q.prompt for q in deck}) == 38, (band, seed)
        assert {q.id for q in deck if q.age_band == band} == primary
        assert sum(q.age_band != band for q in deck) == 6


def test_older_quiz_replaces_duplicate_between_three_and_five_without_removing_recorded_question():
    bank = {q.id: q for q in _BANKS['quiz']['6-7']}
    assert bank['quiz-6-7-01'].phrase_id == 'PHRASE_049'
    assert bank['quiz-6-7-10'].answer == 4
    assert bank['quiz-6-7-27'].phrase_id is None
    assert bank['quiz-6-7-27'].answer == 6
    assert 'игрального кубика' in bank['quiz-6-7-27'].prompt


def test_actual_five_quiz_entries_walk_all_38_questions_before_any_prompt_repeat():
    runtime, state, send, complete = menu_at('orienting')
    state.game_entry_seed = 3  # Actual old sampling collided on weekday question.
    seen_ids, seen_prompts = set(), set()
    run_ids = []
    for index in range(38):
        if state.mode == 'game_menu':
            assert send('ButtonPressed', {'button_id': 2})['reason'] == 'game_started'
            send('ButtonReleased', {'button_id': 2})
            assert complete()['reason'] == 'game_prompt_started'
            assert complete()['reason'] == 'game_prompt_finished'
            run_ids.append(state.game_engine_state.run_id)
        engine = state.game_engine_state
        q = current_challenge(engine)
        assert q.id not in seen_ids and q.prompt not in seen_prompts, (index, q.id)
        seen_ids.add(q.id); seen_prompts.add(q.prompt)
        pressed = send('ButtonPressed', {'button_id': q.answer})
        released = send('ButtonReleased', {'button_id': q.answer})
        answer = released if q.answer == 7 else pressed
        assert answer['reason'] in {'game_progress', 'game_completed'}
        assert state.game_progress['quiz'] == index+1
        if state.mode == 'game_active':
            assert complete()['reason'] == 'game_prompt_finished'
    assert len(set(run_ids)) == 5
    assert len(seen_ids) == len(seen_prompts) == 38
    assert current_challenge(state.game_engine_state).id in seen_ids  # deck wrapped, not before
