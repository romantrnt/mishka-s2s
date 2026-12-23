"""Regressions for P0.3: C21 solo confirmation contour, short-opener chunk merging, and homograph stress."""
from __future__ import annotations

import pytest

from app.foundation.c21_render import c21_spelling
from app.foundation.s2s import SentenceChunker
from app.foundation.voice_pipeline import prepare_shtorm_text


@pytest.mark.parametrize(
    "source,expected",
    [
        ("Т+очно!", "Т+очно."),
        ("Точно!", "Точно."),
        ("В+ерно!", "В+ерно."),
        ("Отл+ично!", "Отл+ично."),
        ("Хорош+о!", "Хорош+о."),
        ("Кон+ечно!", "Кон+ечно."),
        ("Кон+ешно!", "Кон+ешно."),
        ("Л+адно!", "Л+адно."),
        ("Пон+ятно!", "Пон+ятно."),
    ],
)
def test_p03_solo_confirmations_avoid_c21_rising_question_or_stretched_exclamation_glide(source, expected):
    assert c21_spelling(source) == expected
    # Strictly idempotent if passed twice.
    assert c21_spelling(c21_spelling(source)) == expected


@pytest.mark.parametrize(
    "raw_text",
    ["Точно!", "Верно!", "Отлично!", "Хорошо!", "Конечно!", "Ладно!", "Понятно!"],
)
def test_p03_prepare_shtorm_then_c21_spelling_flattens_solo_confirmations(raw_text):
    spoken = c21_spelling(prepare_shtorm_text(raw_text))
    assert spoken.endswith("."), f"expected period after prepare_shtorm_text + c21_spelling for {raw_text!r}, got {spoken!r}"


@pytest.mark.parametrize(
    "preserved",
    [
        "Т+очно?",
        "Молод+ец!",
        "Получ+илось!",
        "Зд+орово!",
        "Пр+авильно!",
        "Прив+ет!",
        "Т+очно! Кот, теп+ерь твоё сл+ово на б+укву тэ.",
        "Зд+орово! Что теб+е понр+авилось?",
    ],
)
def test_p03_questions_joyful_praise_and_multi_sentence_turns_preserve_natural_contour(preserved):
    assert c21_spelling(preserved) == preserved


def test_p03_sentence_chunker_merges_short_opening_exclamations_with_next_sentence():
    chunker = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    # Streaming word-game turn: "Точно!" must NOT split away from "Кот, теперь твоё слово на букву Т."
    out = []
    for tok in ("Точно! ", "Кот, теперь ", "твоё слово на букву Т."):
        out.extend(chunker.feed(tok))
    out.extend(chunker.flush())
    assert out == ["Точно! Кот, теперь твоё слово на букву Т."]

    # Streaming dialogue turn: "Здорово!" merges with following question into one natural breath.
    chunker2 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    out2 = []
    for tok in ("Здорово! ", "Что тебе понравилось? ", "Расскажи подробнее."):
        out2.extend(chunker2.feed(tok))
    out2.extend(chunker2.flush())
    assert out2 == ["Здорово! Что тебе понравилось?", "Расскажи подробнее."]

    # Standalone 1-word turn still flushes cleanly.
    chunker3 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    out3 = chunker3.feed("Точно!") + chunker3.flush()
    assert out3 == ["Точно!"]

    # Genuine question opener does NOT stall waiting for a second sentence.
    chunker4 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    assert chunker4.feed("Точно? ") == ["Точно?"]


def test_p03_odd_one_out_beret_homograph_marks_hat_while_verb_stays_beryot():
    assert "бер+ет" in prepare_shtorm_text("Красный: берет.")
    assert "бер+ет" in prepare_shtorm_text("Два: берет.")
    assert "бер+ет" in prepare_shtorm_text("На голове синий берет.")
    assert "берёт" in prepare_shtorm_text("Папа берет трубку.")
