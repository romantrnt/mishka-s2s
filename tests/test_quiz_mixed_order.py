"""Quiz sessions mix existing question types without changing their content."""
from collections import Counter
from itertools import groupby
import math
import random

import pytest

from app.foundation.game_content import BANDS, build_deck
from app.foundation.game_engine import start


@pytest.mark.parametrize("band", ("4-5", "6-7"))
def test_mixed_quiz_types_are_spread_across_the_whole_seeded_deck(band):
    for seed in range(128):
        deck = build_deck("quiz", band, seed=seed)
        counts = Counter(question.display for question in deck)
        majority, minority = sorted(counts.values(), reverse=True)
        longest_run = max(len(tuple(group)) for _, group in groupby(q.display for q in deck))
        assert longest_run <= math.ceil(majority / (minority + 1)), (seed, counts)


@pytest.mark.parametrize("band", BANDS)
def test_seeded_mixing_preserves_every_primary_question_and_age_policy(band):
    primary = {question.id: question for question in build_deck("quiz", band, seed=1)
               if question.age_band == band}
    random.seed(78)
    before = random.getstate()
    for seed in range(32):
        deck = build_deck("quiz", band, seed=seed)
        assert len(deck) == 29 and len({question.id for question in deck}) == 29
        assert {question.id: question for question in deck if question.age_band == band} == primary
        assert tuple(deck) == build_deck("quiz", band, seed=seed)
        if band == "1-3":
            assert {question.display for question in deck} == {"colors"}
    assert random.getstate() == before


def test_actual_quiz_entry_mixes_the_normal_eight_round_session_and_varies_questions():
    sequences = set()
    for seed in range(32):
        state = start("quiz", sequence=1, now=0., selection_button=2,
                      age_band="6-7", seed=seed)
        questions = state.deck[:state.rounds]
        assert {question.display for question in questions} == {"digits", "colors"}
        sequences.add(tuple(question.id for question in questions))
    assert len(sequences) == 32
