"""End-to-end tests for Words game canonical letter across rules, hints, and Shtorm speech."""
from __future__ import annotations

import pytest

from app.foundation.voice_pipeline import prepare_shtorm_text
from app.foundation.word_game import (
    OPENING_WORD,
    WordState,
    introduction,
    next_letter,
    noun,
    opening_state,
    play,
    spelling,
)
from app.foundation.word_game_hints import hint_for


def test_mishka_starts_and_canonical_next_letter_skips_trailing_soft_hard_y():
    state = opening_state()
    assert state.used == (spelling(OPENING_WORD),)
    assert state.required == next_letter(OPENING_WORD) == "т"
    assert "Моё слово — кот. Теперь твоё слово на букву Т." in introduction("5-7")
    assert "на букву Т" in introduction("5-7")

    assert next_letter("ветвь") == "в"
    assert next_letter("объект") == "т"
    assert next_letter("мышь") == "ш"
    assert next_letter("часы") == "с"
    for word, expected in [("ветвь", "в"), ("объект", "т"), ("мышь", "ш"), ("часы", "с")]:
        lemma, err = noun(word, "5-7")
        assert err is None
        assert next_letter(lemma) == expected


@pytest.mark.parametrize("child_word,expected_next", [
    ("ветвь", "в"),
    ("объект", "т"),
    ("мышь", "ш"),
    ("часы", "с"),
])
def test_full_turn_after_child_word_uses_canonical_next_letter_both_ways(child_word, expected_next):
    start_letter = spelling(child_word)[0]
    state = WordState(used=("кот",), required=start_letter)
    turn = play(child_word, state, "5-7")
    assert turn.accepted is True
    mishka_word = turn.state.used[-1]
    assert mishka_word.startswith(expected_next), f"{mishka_word!r} should start with {expected_next!r}"
    assert turn.state.required == next_letter(mishka_word)
    assert f"на букву {turn.state.required.upper()}." in turn.text


def test_yo_e_equivalence_and_short_i_and_repeats_and_wrong_answer_and_dead_end():
    # Ё/Е equivalence: child can play 'ёж' when required is 'е', and 'елка' repeats 'ёлка'.
    st_e = WordState(used=("кот", "елка"), required="е")
    rep_yo = play("ёлка", st_e, "5-7")
    assert rep_yo.accepted is False
    assert rep_yo.state == st_e  # Repeat must not change turn.

    ok_yo = play("ёж", st_e, "5-7")
    assert ok_yo.accepted is True
    assert ok_yo.state.used[-1].startswith("ж")

    # Wrong starting letter must NOT change turn or required letter.
    wrong = play("арбуз", st_e, "5-7")
    assert wrong.accepted is False
    assert wrong.state == st_e
    assert "на букву Е." in wrong.text

    # Й handling: child says 'воробей' -> Mishka answers on 'й' ('йогурт').
    st_v = WordState(used=("кот",), required="в")
    turn_y = play("воробей", st_v, "5-7")
    assert turn_y.accepted is True
    assert turn_y.state.used[-1].startswith("й")

    # Dead-end word (no available continuation left on 'й' once 'йогурт' is used):
    # state must remain unchanged and Mishka asks for another word.
    st_dead = WordState(used=("кот", "йогурт"), required="в")
    dead = play("воробей", st_dead, "5-7")
    assert dead.accepted is False
    assert dead.state == st_dead
    assert "попробуй другое" in dead.text.casefold()


@pytest.mark.parametrize("letter,spoken_name", [
    ("В", "вэ"),
    ("Т", "тэ"),
    ("Ш", "ша"),
    ("С", "эс"),
    ("Й", "и кр+аткое"),
])
def test_shtorm_expands_spoken_letter_names_across_rules_and_hints(letter, spoken_name):
    # Test with real apply_stress (including RUAccent if loaded) so stressed 'б+укву' / 'теб+е' are covered.
    state = WordState(used=("кот",), required=letter.lower())
    h0, _ = hint_for(state, "5-7", 0)
    h1, _ = hint_for(state, "5-7", 1)
    h2, _ = hint_for(state, "5-7", 2)
    hrep, _ = hint_for(state, "5-7", 0, reason="repeat")
    samples = [
        f"Твой ход на {letter}.",
        f"Мышь, теперь твоё слово на букву {letter}.",
        h0,
        hrep,
    ]
    if f"на {letter}" in h1:
        samples.append(h1)
    if f"На {letter}" in h2:
        samples.append(h2)
    for phrase in samples:
        prepared = prepare_shtorm_text(phrase)
        assert spoken_name in prepared, f"Expected {spoken_name!r} in {prepared!r} (from {phrase!r})"
        assert prepare_shtorm_text(prepared) == prepared


@pytest.mark.parametrize("band", ["1-3", "3-5", "4-5", "5-7", "6-7"])
def test_opening_cue_names_roles_then_the_letter_and_c21_speaks_it(band):
    from app.foundation.c21_render import c21_spelling

    intro = introduction(band)
    assert intro.count("Моё слово — кот.") == 1
    assert intro.endswith("Теперь твоё слово на букву Т.")
    assert opening_state().required == "т"
    # The actual speech-only preprocessing retains the ownership cue and
    # pronounces the Cyrillic letter, rather than leaving a bare glyph.
    spoken = c21_spelling(prepare_shtorm_text(intro)).replace("+", "")
    assert "Моё слово — кот." in spoken
    assert spoken.endswith("Теперь твоё слово на букву тэ.")
    continued = introduction(band, opening=False)
    assert "Продолжаем" in continued
    assert "кот" not in continued and "Моё слово" not in continued


@pytest.mark.parametrize("band", ["1-3", "3-5", "4-5", "5-7", "6-7"])
def test_regular_moves_are_short_with_occasional_praise_and_no_cadence_advance_on_error(band):
    state = opening_state()
    for i, child in enumerate(("трактор", "сыр", "сова"), 1):
        turn = play(child, state, band)
        assert turn.accepted
        name = turn.state.used[-1].capitalize()
        letter = turn.state.required.upper()
        cue = f"Тебе на букву {letter}." if band == "1-3" else f"Твоё слово на букву {letter}."
        if i < 3:
            expected = f"{name}, тебе на букву {letter}." if band == "1-3" else f"{name}. {cue}"
            assert turn.text == expected
        else:
            assert turn.text.startswith("Верно")
            assert name in turn.text and f"на букву {letter}." in turn.text
        assert letter == next_letter(turn.state.used[-1]).upper()
        if band == "1-3":
            assert len(turn.text.split()) <= 8
        rejected = play(child, turn.state, band)
        assert not rejected.accepted and rejected.state == turn.state
        state = rejected.state
