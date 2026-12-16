"""Bounded name-question intent and an explicit reversed naming cue; no identity authority."""
from __future__ import annotations

import re


_ADDRESS = r"(?:мишка|здоровяк|медведь|медвежонок)"
_NAME_WORD = r"[A-Za-zА-Яа-яЁё]+(?:-[A-Za-zА-Яа-яЁё]+)*"
NAME_ANSWER_MODES = frozenset({"root_menu", "menu_ready", "bear_dialogue", "exhibition_name_question",
    "exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_selection"})


def name_question(value: str) -> bool:
    text = " ".join(str(value or "").casefold().replace("ё", "е").split())
    if not text or len(text) > 160 or any(mark in text for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
        return False
    text = re.sub(r"[,;:—–-]+", " ", text).strip(" .!?…")
    text = " ".join(text.split())
    text = re.sub(r"^(?:привет|приветик|здравствуй(?:те)?|алло|пожалуйста)\s+", "", text)
    text = re.sub(rf"^{_ADDRESS}(?:\s*(?:[.!?…]\s*)+|\s+)", "", text)
    question = (r"(?:как меня зовут|меня как зовут|какое (?:у меня|мое) имя|"
        r"(?:ты )?(?:помнишь|знаешь) (?:как меня зовут|мое имя)|"
        r"(?:скажи|напомни)(?: мне)? (?:как меня зовут|мое имя))")
    return bool(re.fullmatch(rf"{question}(?: (?:ты )?(?:знаешь|помнишь))?(?: {_ADDRESS})?(?: пожалуйста)?", text))


def reversed_name_declaration(value: str) -> tuple[str, bool] | None:
    """Read 'Меня Сашей зовут'; unknown inflections remain literal and provisional."""
    text = " ".join(str(value or "").strip().split())
    if not text or len(text) > 160 or name_question(text):
        return None
    # A short answer can put the given name before the whole naming cue.
    # Do not fish for this sequence inside another statement or question.
    front = re.fullmatch(r"([A-Za-zА-Яа-яЁёӀӏ]+(?:[‐‑-][A-Za-zА-Яа-яЁёӀӏ]+){0,2})"
                         r"(?:(,)\s*|\s+)меня\s+зовут[.!?…]*", text, re.I)
    if front and front[1].casefold() in {
        "как", "кто", "когда", "что", "зачем", "почему", "куда", "где", "откуда",
        "мама", "папа", "родители", "они", "он", "она", "вы", "мы", "ты", "домой",
        "там", "тут", "уже", "сейчас", "снова", "помоги", "помощь", "пока",
    }:
        return None
    match = front or re.fullmatch(rf"меня\s+({_NAME_WORD})(?:\s+{_NAME_WORD}){{0,2}}\s+зовут[.!?…]*", text, re.I)
    if match is None or not 2 <= len(match[1]) <= 32:
        return None
    literal = match[1]
    from .word_game import _morphology
    try:
        morph = _morphology()
        parses = [part for part in morph.parse(literal) if part.is_known and part.tag.POS == "NOUN"
                  and part.tag.case in {"nomn", "ablt"} and "Abbr" not in part.tag] if morph else []
        candidates = [(part.inflect({"nomn"}), "Name" in part.tag) for part in parses]
    except (ImportError, OSError, ValueError, RuntimeError):
        candidates = []
    forms = {part.word.casefold() for part, _ in candidates if part is not None}
    if len(forms) == 1:
        name = next(iter(forms))
        # A comma may introduce a vocative. Keep it provisional rather than
        # committing an addressee; punctuation never upgrades confidence.
        uncertain = bool(front and front[2]) or not any(is_name for part, is_name in candidates if part is not None)
        return name[:1].upper() + name[1:], uncertain
    return literal[:1].upper() + literal[1:], True
