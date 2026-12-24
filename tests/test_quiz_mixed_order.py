"""Quiz sessions mix existing question types without changing their content."""
from collections import Counter
from itertools import groupby
import math
import random

import pytest

from app.foundation.game_content import BANDS, _BANKS, build_deck
from app.foundation.game_engine import start


@pytest.mark.parametrize("band", ("4-5", "6-7"))
def test_mixed_quiz_types_are_spread_across_the_whole_seeded_deck(band):
    for seed in range(128):
        deck = build_deck("quiz", band, seed=seed)
        counts = Counter(question.display for question in deck)
        majority, minority = sorted(counts.values(), reverse=True)
        longest_run = max(len(tuple(group)) for _, group in groupby(q.display for q in deck))
        assert longest_run <= math.ceil(majority / (minority + 1)), (seed, counts)


def _quiz_ids(band, numbers):
    return {f"quiz-{band}-{index:02d}" for index in numbers}


# Independently enumerate the age policy's eligible adjacent question IDs.
# Do not derive the expected reserve from the shuffled deck under test.
_ALLOWED_ADJACENT = {
    "1-3": _quiz_ids("4-5", range(1, 8)),
    "4-5": _quiz_ids("1-3", range(1, 8)) | _quiz_ids("6-7", (5, 8, 21, 22, 23)),
    "6-7": _quiz_ids("4-5", range(1, 33)),
}


def test_authored_quiz_bank_contains_all_distinct_primary_questions():
    assert tuple(BANDS) == ("1-3", "4-5", "6-7")
    authored = _BANKS["quiz"]
    assert set(authored) == set(BANDS)
    all_ids = set()
    for band in BANDS:
        bank = authored[band]
        assert len(bank) == 32
        assert {q.id for q in bank} == _quiz_ids(band, range(1, 33))
        assert len({q.prompt for q in bank}) == 32
        assert not all_ids.intersection(q.id for q in bank)
        all_ids.update(q.id for q in bank)
        assert all(q.age_band == band and q.kind == "quiz" for q in bank)
        assert all(tuple(key for key, _ in q.options) == tuple(range(1, 8))
                   and q.answer in dict(q.options) and q.prompt and q.hints and all(q.hints) for q in bank)
    assert len(all_ids) == 96


@pytest.mark.parametrize("band", BANDS)
def test_seeded_mixing_preserves_every_primary_question_and_age_policy(band):
    authored = {question.id: question for age in BANDS for question in _BANKS["quiz"][age]}
    primary = {question.id: question for question in _BANKS["quiz"][band]}
    assert set(primary) == _quiz_ids(band, range(1, 33)) and len(authored) == 96
    initial_rng = random.getstate()
    try:
        random.seed(78)
        before = random.getstate()
        for seed in range(32):
            deck = build_deck("quiz", band, seed=seed)
            assert len(deck) == 38 and len({question.id for question in deck}) == 38
            assert {question.id: question for question in deck if question.age_band == band} == primary
            adjacent = [question for question in deck if question.age_band != band]
            assert len(adjacent) == 6 and {q.id for q in adjacent} <= _ALLOWED_ADJACENT[band]
            assert all(question == authored[question.id] for question in deck)
            assert tuple(deck) == build_deck("quiz", band, seed=seed)
            if band == "1-3":
                assert {question.display for question in deck} == {"colors"}
            else:
                alias = {"4-5": "3-5", "6-7": "5-7"}[band]
                assert tuple(deck) == build_deck("quiz", alias, seed=seed)
        assert random.getstate() == before
    finally:
        random.setstate(initial_rng)


@pytest.mark.parametrize("band", BANDS)
def test_actual_quiz_entry_mixes_the_normal_eight_round_session_and_varies_questions(band):
    sequences = set()
    for seed in range(32):
        state = start("quiz", sequence=1, now=0., selection_button=2,
                      age_band=band, seed=seed)
        assert state.rounds == 8 and len(state.deck) == 38
        questions = state.deck[:state.rounds]
        expected = {"colors"} if band == "1-3" else {"digits", "colors"}
        assert {question.display for question in questions} == expected
        assert len({question.id for question in questions}) == 8
        sequences.add(tuple(question.id for question in questions))
    assert len(sequences) == 32
