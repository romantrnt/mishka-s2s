"""Public synthetic scenarios across ages, actual game entry/exit and private story intake."""
import pytest

from app.foundation.game_engine import (advance, current_challenge, desired_buttons,
    start)
from app.foundation.activity_requests import named_game_candidate
from app.foundation.personal_story import parse_story_topic_request, infer_story_theme_bucket
from app.foundation.canonical_contract import CanonicalRuntime, CanonicalState
from app.foundation import word_game
from app.foundation.word_game_hints import example_for
from app.foundation.clinic_content import CHAT_YOUNG, CHAT_OPEN, CHAT_REENTER, CHAT_RESUME


def tap(state, edge, button):
    return advance(state, edge=edge, button=button, sequence=state.last_sequence + 1,
                   now=state.last_time+.1)


@pytest.mark.parametrize('band', ['4-5', '6-7'])
@pytest.mark.parametrize('game', ['find_pair', 'press_together'])
@pytest.mark.parametrize('seed', [0, 7, 42])
def test_every_advanced_pair_is_playable_without_accidental_back(band, game, seed):
    state = start(game, sequence=0, now=0., level=6, seed=seed, selection_button=0,
                  age_band=band, immersive=True, quiet_start=True)
    complete_pairs = {(a,b) for a in range(1,8) for b in range(a+1,8)}
    previous = None
    for _ in range(2):
        witnessed = set()
        for i in range(21):
            keys = desired_buttons(state)
            assert len(keys) == 2 and keys != previous
            previous = keys
            witnessed.add(keys)
            a,b = reversed(keys) if i % 2 else keys
            before = state.round
            if game == 'press_together':
                for edge,key in [('ButtonPressed',a),('ButtonPressed',b),('ButtonReleased',b),('ButtonReleased',a)]:
                    result = tap(state, edge, key)
                    assert result.status != 'exit_requested'
                    state = result.state
            else:
                for key in (a,b):
                    for edge in ('ButtonPressed','ButtonReleased'):
                        result = tap(state,edge,key)
                        assert result.status != 'exit_requested'
                        state = result.state
            assert state.round == before+1
        assert witnessed == complete_pairs


@pytest.mark.parametrize('band,n', [('1-3',4),('4-5',7),('6-7',7)])
@pytest.mark.parametrize('seed', [0, 7, 42])
def test_visible_fireflies_cover_the_allowed_paw_before_reusing_a_button(band, n, seed):
    state = start('catch_light', sequence=0, now=0., selection_button=0, immersive=True,
                  quiet_start=True, age_band=band, seed=seed)
    previous = None
    for _ in range(4):
        seen = []
        for i in range(n):
            key, = desired_buttons(state)
            assert key not in seen and key != previous
            seen.append(key); previous = key
            state = tap(state,'ButtonPressed',key).state
            state = tap(state,'ButtonReleased',key).state
        assert set(seen) == set(range(1,n+1))


@pytest.mark.parametrize('game', ['quiz','odd_one_out'])
def test_public_question_cursor_survives_actual_exit_reentry_without_private_score(game):
    from test_game_conversation_memory import Flow
    h = Flow().start(game)
    first = h.state.game_engine_state
    challenge = current_challenge(first)
    h.round()
    assert h.state.game_engine_state.round == 1
    h.exit(); h.done()
    h.start(game)
    second = h.state.game_engine_state
    assert second.seed == first.seed and second.run_id != first.run_id and not second.round
    assert current_challenge(second).id == first.deck[1].id
    assert current_challenge(second).id != challenge.id
    assert h.state.dialogue_memory.last_game['completed_rounds'] == 1
    assert 'question_deck_seeds' not in h.state.snapshot()


@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
@pytest.mark.parametrize('game', ['quiz','odd_one_out'])
def test_every_question_in_each_age_bank_is_reachable_across_short_visits(band, game):
    seed = 193
    first = start(game, sequence=0, now=0., selection_button=0, immersive=True, age_band=band, seed=seed)
    for level, challenge in enumerate(first.deck):
        resumed = start(game, sequence=0, now=0., selection_button=0, immersive=True, age_band=band, seed=seed, level=level)
        assert current_challenge(resumed).id == challenge.id


@pytest.mark.parametrize('text', [
    'Можно я кнопочки потыкаю?', 'Давай поиграем с кнопочками',
    'Я хочу с огоньками поиграть', 'Я бы хотел потыкать кнопочки', 'Можно мне понажимать клавиши?',
    'Поиграем с огоньками?',
])
def test_voluntary_ordinary_game_requests_resolve_one_semantic_candidate(text):
    assert named_game_candidate(text) == 'free_lights'


@pytest.mark.parametrize('text', [
    'Мама сказала: я хочу с огоньками поиграть', 'Не хочу с огоньками поиграть',
    'Можно клавиши потыкать на пианино', 'А папа нажимает кнопочки',
    'Хочу потыкать кнопочки или послушать сказку', 'А что значит играть с огоньками?',
])
def test_affordance_mention_does_not_authorize_navigation(text):
    assert named_game_candidate(text) is None


@pytest.mark.parametrize('text,bucket,topic', [
    ('Хочу сказку, где кот летает', 'лес', 'кот летает'),
    ('Хочу сказку, в которой есть ракета', 'космос', 'ракета'),
    ('Хочу сказку, как ёжик нашёл друга', 'лес', 'ёжик нашёл друга'),
    ('Давай придумаем сказку, где кот летает', 'лес', 'кот летает'),
    ('Хочу сказку про то, как кот летает', 'лес', 'кот летает'),
])
def test_natural_plot_requests_keep_the_actual_safe_subject(text,bucket,topic):
    assert parse_story_topic_request(text, require_invent=True) == (bucket,topic)
    assert parse_story_topic_request(text, allow_bare=True, allow_answer=True) == (bucket,topic)


@pytest.mark.parametrize('text', [
    'Хочу сказку, где врач сделал укол', 'Хочу сказку, где Маша плачет',
    'Хочу сказку, где меня зовут Рома', 'Не хочу сказку, где кот летает',
    'Мама сказала, что хочет сказку, где кот летает', 'Хочу сказку, где есть секрет',
])
def test_new_plot_forms_never_bypass_privacy_and_safety_guard(text):
    assert parse_story_topic_request(text, require_invent=True) is None


@pytest.mark.parametrize('topic,bucket', [
    ('единорог','лес'), ('морковь','лес'), ('ручка','лес'),
    ('моряк','море'), ('речка','море'), ('киты','море'), ('динозавр','dinosaurs'),
])
def test_story_bucket_is_not_chosen_by_accidental_substring(topic,bucket):
    assert infer_story_theme_bucket(topic) == bucket


def test_acknowledgement_is_grammatical_for_a_requested_event_and_instrumental_noun():
    ack = CanonicalRuntime._story_starting_acknowledgement
    assert ack('кот летает') == 'Хорошо, придумаю такую сказку.'
    assert ack('белой сове') == 'Хорошо, придумаю такую сказку.'
    assert ack('динозаврами') == 'Хорошо, придумаю сказку про динозавров.'
    assert ack('белую сову') == 'Хорошо, придумаю сказку про белую сову.'


@pytest.mark.asyncio
async def test_real_story_topic_owner_keeps_relative_clause_for_generation():
    from test_contextual_story_generation import _make_verified_app
    from test_personal_story_generation_ux import enter
    app,send,captured,_,_ = await _make_verified_app()
    try:
        state = await enter(app,send)
        await send('ButtonPressed', {'button_id':6})
        await send('ButtonReleased', {'button_id':6})
        result = await send('SpeechReceived', {}, 'Хочу сказку, где кот летает')
        assert result['reason'] == 'personal_story_ready' and state.mode == 'personal_story_playing'
        assert len(captured) == 1
        assert 'кот летает' in captured[0][0]['content']
        assert 'Хочу сказку, где' not in captured[0][0]['content']
    finally:
        await app.shutdown_identity()


def test_hint_does_not_recommend_a_word_whose_last_letter_cannot_be_followed(monkeypatch):
    import app.foundation.word_game_hints as hints
    monkeypatch.setattr(hints, 'CHAIN_WORDS', ('воробей','волк'))
    state = word_game.WordState(used=('кот','йогурт'), required='в')
    assert not word_game.play('воробей',state,'6-7').accepted
    assert example_for(state,'6-7') == 'волк'
    assert word_game.play('волк',state,'6-7').accepted


@pytest.mark.parametrize('age,returning,resuming,pool', [
    (2,False,False,CHAT_YOUNG),(5,False,False,CHAT_OPEN),
    (5,True,False,CHAT_REENTER),(6,True,True,CHAT_RESUME),
])
def test_chat_invitation_bag_uses_every_phrase_before_repeating(age,returning,resuming,pool):
    runtime = CanonicalRuntime()
    recent = []
    # The first visit is not yet greeted; neutral already-greeted lines are
    # a separate eligible subset, never part of this first-greeting deck.
    if not returning and not resuming:
        pool=tuple(line for line in pool if line.startswith("Привет!"))
    for _ in range(3):
        selected = []
        for i in range(len(pool)):
            state = CanonicalState('synthetic-visit', age_years=age)
            state.dialogue_memory.chat_invited = returning
            if resuming:
                state.dialogue_memory.bounded_turns.append({'intent':'dialogue_turn'})
            line = runtime.chat_invitations.select(state)
            assert line not in recent[-4:]
            recent.append(line); selected.append(line)
        assert set(selected) == set(pool)


def test_story_switch_changes_only_an_explicitly_requested_new_plot():
    assert parse_story_topic_request('Хочу другую сказку, в которой есть ракета',
                                     require_switch=True) == ('космос','ракета')


def test_missing_morphology_never_speaks_a_broken_acknowledgment(monkeypatch):
    monkeypatch.setattr(word_game, '_morphology', lambda: None)
    assert CanonicalRuntime._story_starting_acknowledgement('динозаврами') == 'Хорошо, придумаю такую сказку.'
