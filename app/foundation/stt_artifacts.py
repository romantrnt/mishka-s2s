"""Filter Whisper/ASR subtitle, credit, and video-outro hallucinations."""
from __future__ import annotations

import re

_CREDIT_PHRASES = (
    r"субтитры\s+(?:создавал[аи]?|сделал[аи]?|добавил[аи]?|подготовил[аи]?|"
    r"предоставил[аи]?|перев[её]л[аи]?|написал[аи]?|оформлял[аи]?|делал[аи]?|"
    r"выложил[аи]?|выполнил[аи]?|подогнал[аи]?|делала|создала)\b",
    r"редактор\s+субтитров\b",
    r"корректор\s+(?:субтитров\b|[а-яa-z]\.\s*[а-яa-z]\w*)",
    r"корректор\s*:\s*[^\s,.;!?]+",
    r"перевод\s+и\s+озвуч(?:ка|ивание)\b",
    r"субтитры\s*:\s*[^\s,.;!?]+",
    r"\bsubtitles?\s+by\b",
    r"\btranscribed\s+by\b",
    r"\bamara\.org\b",
    r"\bdimatorzok\b",
)

_BRACKET_NOISE_RE = re.compile(
    r"^\s*[\[(]\s*(?:музыка|аплодисменты|смех|тишина|music|applause)\s*[\])]\s*$", re.I
)

_EXACT_OUTROS = frozenset({
    "продолжение следует",
    "субтитры",
    "редактор субтитров",
    "спасибо за просмотр",
    "подписывайтесь на канал",
    "подписывайся на канал",
    "ставьте лайк",
    "ставьте лайки",
    "подписывайтесь на канал и ставьте лайк",
    "подписывайтесь на канал и ставьте лайки",
    "ставьте лайк и подписывайтесь на канал",
    "ставьте лайки и подписывайтесь на канал",
    "не забудьте подписаться",
})

_CREDIT_RE = re.compile("|".join(_CREDIT_PHRASES), re.I)


def _normalize(text: str) -> str:
    return re.sub(r"[^\w\sа-яёa-z0-9-]", " ", str(text or "")).strip().casefold().replace("ё", "е")


def is_subtitle_hallucination(text: str) -> bool:
    """Return True if text is a known Whisper subtitle/credit/outro hallucination.

    Normal user utterances mentioning the word 'субтитры' (e.g. 'Что такое субтитры?')
    are preserved and return False.
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    if _CREDIT_RE.search(raw.casefold().replace("ё", "е")) or _BRACKET_NOISE_RE.fullmatch(raw):
        return True
    norm = " ".join(_normalize(raw).split())
    if norm in _EXACT_OUTROS:
        return True
    clauses = [" ".join(_normalize(part).split()) for part in re.split(r"[.!?…,\n]+", raw)]
    clauses = [clause for clause in clauses if clause]
    return bool(clauses) and all(clause in _EXACT_OUTROS for clause in clauses)


def contains_subtitle_hallucination(text: str) -> bool:
    """Detect subtitle/credit/outro artifacts anywhere inside generated text."""
    raw = str(text or "").strip()
    if not raw:
        return False
    folded = raw.casefold().replace("ё", "е")
    if _CREDIT_RE.search(folded):
        return True
    norm = " ".join(_normalize(raw).split())
    if norm in _EXACT_OUTROS:
        return True
    for outro in _EXACT_OUTROS:
        if outro != "субтитры" and re.search(rf"(?:^|[.!?\n,]\s*)\b{re.escape(outro)}\b", folded):
            return True
    return False
