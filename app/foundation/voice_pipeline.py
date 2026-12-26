"""Pure audio operations for the Silero -> RVC -> PCM voice path.

The module intentionally contains no VAD, trimming, dynamics processing,
equalization, limiter, compressor, or amplitude clipping.  It only performs
text ITN, the two required sample-rate conversions, first-chunk pre-roll, a
bounded edge-only PCM declick, and the post-RVC peak normalization.
"""
from __future__ import annotations

import html
import math
import re
from collections.abc import Iterable
from .russian_stress import acute_to_silero_plus, apply_stress
from .spoken_numbers import normalize_spoken_numbers, preserve_spoken_label_lines

SILERO_SAMPLE_RATE = 48_000
RVC_SAMPLE_RATE = 40_000
DEFAULT_PRE_ROLL_MS = 150
SAFE_PEAK = 0.92

_DASH_PAUSE_RE = re.compile(r"\s+[—–-]\s+")
_ELLIPSIS_RE = re.compile(r"(?:\.\.\.|…)\s*")
_OPENER_PAUSE_RE = re.compile(
    r"^(Знаешь|Слушай|Смотри|Ой|Ого|Хм|Ага|Погоди|Значит|Кстати),\s+",
    re.IGNORECASE,
)

# These are deliberately small and explicit.  They cover terms that can
# appear in the product/runtime dialogue without turning the text normalizer
# into a second language model.  New domain words belong here rather than in
# an ad-hoc prompt or in the audio worker.
_PRONUNCIATION_REPLACEMENTS = (
    (re.compile(r"\bRVC\b", re.IGNORECASE), "эр-ви-си"),
    (re.compile(r"\bSTT\b", re.IGNORECASE), "эс-ти-ти"),
    (re.compile(r"\bTTS\b", re.IGNORECASE), "ти-ти-эс"),
    (re.compile(r"\bS2S\b", re.IGNORECASE), "эс-два-эс"),
    (re.compile(r"\bLLM\b", re.IGNORECASE), "эл-эл-эм"),
    (re.compile(r"\bAPI\b", re.IGNORECASE), "эй-пи-ай"),
    (re.compile(r"\bLangGraph\b", re.IGNORECASE), "лэнг-граф"),
    (re.compile(r"\bQwen\b", re.IGNORECASE), "куэн"),
    (re.compile(r"\bWi-?Fi\b", re.IGNORECASE), "вай-фай"),
    (re.compile(r"\bUSB\b", re.IGNORECASE), "ю-эс-би"),
    (re.compile(r"\b(?:SMS|СМС)\b", re.IGNORECASE), "эс-эм-эс"),
    (re.compile(r"\bМРТ\b"), "эм-эр-тэ"),
    (re.compile(r"\bЭКГ\b"), "э-ка-гэ"),
    (re.compile(r"\bОРВИ\b"), "о-эр-ви"),
    (re.compile(r"\bУЗИ\b"), "узи"),
)

_ABBREVIATION_REPLACEMENTS = (
    (re.compile(r"№\s*"), "номер "),
    (re.compile(r"\bи\s+т\.\s*д\.", re.IGNORECASE), "и так далее"),
    (re.compile(r"\bи\s+т\.\s*п\.", re.IGNORECASE), "и тому подобное"),
    (re.compile(r"\bт\.\s*е\.", re.IGNORECASE), "то есть"),
    (re.compile(r"\bт\.\s*к\.", re.IGNORECASE), "так как"),
    (re.compile(r"\bи\s+др\.", re.IGNORECASE), "и другие"),
    (re.compile(r"\bнапр\.", re.IGNORECASE), "например"),
    (re.compile(r"\b(на|по|в)\s+ул\.\s*", re.IGNORECASE), r"\1 улице "),
    (re.compile(r"\bкаб\.\s*", re.IGNORECASE), "кабинет "),
    # A previous Shtorm pass may put '+' immediately before a vowel.
    # It is part of the word, not the boundary of «ул.» / «эт.» / «просп.».
    (re.compile(r"(?<![\w+\u0301])ул\.\s*", re.IGNORECASE), "улица "),
    (re.compile(r"\bкв\.\s*", re.IGNORECASE), "квартира "),
    (re.compile(r"\bд\.\s*(?=\d)", re.IGNORECASE), "дом "),
    (re.compile(r"\b(?:просп\.?|пр-т\.?)(?![\w+\u0301])\s*", re.IGNORECASE), "проспект "),
    (re.compile(r"\bкорп\.\s*", re.IGNORECASE), "корпус "),
    (re.compile(r"(?<![\w+\u0301])эт\.\s*", re.IGNORECASE), "этаж "),
)

# Silero's automatic accentor is good, but these high-frequency product
# words benefit from the explicit spelling used by the Russian voice model.
_YO_REPLACEMENTS = {
    "еще": "ещё", "ее": "её",
    "идет": "идёт", "пойдет": "пойдёт", "придет": "придёт", "найдет": "найдёт",
    "пройдет": "пройдёт", "уйдет": "уйдёт", "ждет": "ждёт", "поет": "поёт",
    "живет": "живёт", "зовет": "зовёт", "дает": "даёт",
    "ведет": "ведёт", "везет": "везёт", "плывет": "плывёт", "цветет": "цветёт", "несет": "несёт",
    "растет": "растёт", "теплый": "тёплый", "теплая": "тёплая", "теплое": "тёплое",
    "веселый": "весёлый", "веселая": "весёлая", "легкий": "лёгкий", "зеленый": "зелёный",
    "желтый": "жёлтый", "черный": "чёрный", "темный": "тёмный", "звездочка": "звёздочка",
    "ежик": "ёжик", "елка": "ёлка", "мед": "мёд", "лед": "лёд",
    "самолет": "самолёт", "вертолет": "вертолёт", "котенок": "котёнок",
    "утенок": "утёнок", "лисенок": "лисёнок", "медвежонок": "медвежонок",
    "зайчонок": "зайчонок", "ребенок": "ребёнок", "береза": "берёза",
    "слезы": "слёзы", "вдвоем": "вдвоём", "втроем": "втроём",
    "твое": "твоё", "мое": "моё", "свое": "своё", "твоем": "твоём",
    "своем": "своём", "причем": "причём", "счет": "счёт",
    "полет": "полёт", "прием": "приём", "подъем": "подъём",
}


def _prepare_clean_text(text: str, *, clock_units: bool = False) -> str:
    """Expand abbreviations, numbers/dates/units, and 'ё' before accentuation."""
    value = preserve_spoken_label_lines(str(text))
    if not value:
        raise ValueError("Silero cannot synthesize empty text")
    value = re.sub(r"!+", "!", value)
    value = re.sub(r"\?+", "?", value)

    for pattern, replacement in _ABBREVIATION_REPLACEMENTS:
        value = pattern.sub(replacement, value)
    value = normalize_spoken_numbers(value, flatten_whitespace=True, clock_units=clock_units)
    for pattern, replacement in _PRONUNCIATION_REPLACEMENTS:
        value = pattern.sub(replacement, value)

    def restore_yo(match: re.Match[str]) -> str:
        word = match.group(0)
        target = _YO_REPLACEMENTS[word.lower()]
        return target.capitalize() if word[0].isupper() else target

    yo_pattern = re.compile(r"(?<![\w+\u0301])(" + "|".join(map(re.escape, _YO_REPLACEMENTS)) + r")(?![\w+\u0301])", re.IGNORECASE)
    value = yo_pattern.sub(restore_yo, value)
    # «нем» is also a short adjective («он нем от удивления»).
    # Restore the pronoun only when its governing preposition is explicit.
    def restore_nyom(match: re.Match[str]) -> str:
        source = match.group(2)
        word = "НЁМ" if source.isupper() else "Нём" if source[0].isupper() else "нём"
        return match.group(1) + word

    return re.sub(r"(?<![\w+\u0301])((?:в|во|на|о|об|обо|при)\s+)(нем)(?![\w+\u0301])",
                  restore_nyom, value, flags=re.IGNORECASE)


def normalize_text(text: str) -> str:
    """Normalize Russian text for stock Silero and acute-stress inference."""
    value = apply_stress(_prepare_clean_text(text), style="acute")
    return re.sub(r"\s+", " ", value).strip()


def _ensure_terminal_punctuation(value: str) -> str:
    """Preserve already complete quoted/bracketed prosody at the TTS wire."""
    if value.endswith(","):
        value = value[:-1].rstrip()
    # Russian direct speech/questions can legitimately end in a closing
    # quotation mark or parenthesis. The preceding terminal mark is already
    # the model's contour cue. Do not append a second, competing period.
    terminal = value.rstrip("»”’“)]}" + chr(34) + chr(39)).rstrip()
    if value and (not terminal or terminal[-1] not in ".!?…:;"):
        value += "."
    return value


def prepare_vox_text(text: str) -> str:
    """Normalize Russian text for VoxCPM2 and ensure clean terminal punctuation."""
    return _ensure_terminal_punctuation(normalize_text(text))



_SHTORM_LETTER_NAMES = {
    "б": "бэ", "в": "вэ", "г": "гэ", "д": "дэ", "ж": "жэ", "з": "зэ",
    "й": "и кр+аткое", "к": "ка", "л": "эль", "м": "эм", "н": "эн",
    "п": "пэ", "р": "эр", "с": "эс", "т": "тэ", "ф": "эф", "х": "ха",
    "ц": "цэ", "ч": "че", "ш": "ша", "щ": "ща",
    "ъ": "твёрдый знак", "ь": "мягкий знак",
}
_SHTORM_LETTER_RE = re.compile(
    r'((?:б\+?укв[аеуы]|(?:ход|теб\+?е|сл\+?ов\+?[ао]?)\s+на)\s+["«\']?|^На\s+["«\']?)([БВГДЖЗЙКЛМНПРСТФХЦЧШЩЪЬбвгджзйклмнпрстфхцчшщъь])(?=(?:["»\']?(?:$|\s|[.,!?…:;—–-])))',
    re.IGNORECASE,
)
_SHTORM_OGO_RE = re.compile(
    r"(?<![\w+\u0301-])([Оо])-?г\+?о(?![\w+\u0301-])"
)
_SHTORM_ZDOROVYAK_RE = re.compile(
    r"(?<![\w+\u0301-])([Зз])дор\+?о-?в\+?я\+?к(?:\+?(а|у|ом|е|и|ов|ам|ами|ах))?(?![\w+\u0301-])",
    re.IGNORECASE,
)
_SHTORM_KONECHNO_RE = re.compile(
    r"(?<![\w+\u0301-])([Кк])он\+?ечн\+?о(?![\w+\u0301-])",
)
_KONECHNO_INTRO_BEFORE_RE = re.compile(
    r"(?:^|[.!?,;:…—–(\[«\"'])\s*(?:ну|да|а|ой|ох)$",
    re.IGNORECASE,
)
_KONECHNO_NEG_BEFORE_RE = re.compile(r"(?:^|\s)не$", re.IGNORECASE)
_KONECHNO_PARTICLE_AFTER_RE = re.compile(r"^(?:же|да|нет)(?![а-яё])", re.IGNORECASE)
_KONECHNO_LI_AFTER_RE = re.compile(r"^ли(?![а-яё])", re.IGNORECASE)


def _is_parenthetical_konechno(value: str, start: int, end: int) -> bool:
    """Return True when 'конечно' means 'разумеется' ([шн]), False for predicate adjective ([чн])."""
    before_clean = value[:start].rstrip().replace("+", "")
    after_clean = value[end:].lstrip().replace("+", "")
    if _KONECHNO_NEG_BEFORE_RE.search(before_clean) or _KONECHNO_LI_AFTER_RE.match(after_clean):
        return False
    if not before_clean or before_clean[-1] in ".!?,;:…—–([«'\"":
        return True
    if _KONECHNO_INTRO_BEFORE_RE.search(before_clean):
        return True
    if _KONECHNO_PARTICLE_AFTER_RE.match(after_clean):
        return True
    return False


def _apply_shtorm_pronunciation(value: str) -> str:
    """Fix live Shtorm-VoxCPM2-RU G2P stress/reduction without altering upstream rules."""
    value = re.sub(r"\bARCHIDIGITAL\b", "Архид+иджитал", value, flags=re.IGNORECASE)
    value = re.sub(r"\bКрокус\s+Экспо\b", "Кр+окус +Экспо", value, flags=re.IGNORECASE)
    value = _SHTORM_OGO_RE.sub("О-г+о", value)
    def _zd_sub(m: re.Match[str]) -> str:
        prefix = "Здоро-" if m.group(1).isupper() else "здоро-"
        suffix = (m.group(2) or "").lower()
        return f"{prefix}в+як" if not suffix else f"{prefix}вяк+{suffix}"
    value = _SHTORM_ZDOROVYAK_RE.sub(_zd_sub, value)
    def _kon_sub(m: re.Match[str]) -> str:
        if not _is_parenthetical_konechno(value, m.start(), m.end()):
            return m.group(0)
        return ("Кон+ешно" if m.group(1).isupper() else "кон+ешно")
    value = _SHTORM_KONECHNO_RE.sub(_kon_sub, value)
    value = _SHTORM_LETTER_RE.sub(
        lambda m: f"{m.group(1)}{_SHTORM_LETTER_NAMES.get(m.group(2).lower(), m.group(2))}",
        value,
    )
    return value


def prepare_shtorm_text(text: str, *, ensure_terminal_period: bool = True) -> str:
    """Prepare Russian text for Shtorm-VoxCPM2-RU: expanded words + '+' before vowel, no SSML."""
    value = _apply_shtorm_pronunciation(apply_stress(_prepare_clean_text(text, clock_units=True), style="silero", restore_yo=True, shtorm_product_terms=True))
    value = re.sub(r"\s+", " ", value).strip()
    return _ensure_terminal_punctuation(value) if ensure_terminal_period else value


def _format_sentence_ssml(sentence: str) -> str:
    escaped = html.escape(sentence, quote=False)
    escaped = _OPENER_PAUSE_RE.sub(lambda m: f'{m.group(1)}, <break time="90ms"/>', escaped, count=1)
    escaped = _DASH_PAUSE_RE.sub(' <break time="160ms"/> ', escaped)
    escaped = _ELLIPSIS_RE.sub('… <break time="170ms"/> ', escaped).strip()
    return f"<s>{escaped}</s>"


def plan_prosody(text: str) -> str:
    """Add natural SSML sentence boundaries and conversational micro-pauses.

    Preserves Silero's native punctuation-driven pitch and tempo while giving
    sentences, dashes, ellipses, and conversational openers human breathing room.
    """
    normalized = acute_to_silero_plus(normalize_text(text))
    sentences = [part.strip() for part in re.findall(r".+?(?:[.!?…]+|$)", normalized, re.S) if part.strip()]
    if not sentences:
        raise ValueError("Silero cannot build prosody for empty text")
    parts: list[str] = []
    for idx, sentence in enumerate(sentences):
        if idx > 0:
            prev = sentences[idx - 1].rstrip()
            pause_ms = "220ms" if prev.endswith(("?", "!", "…")) else "180ms"
            parts.append(f'<break time="{pause_ms}"/>')
        parts.append(_format_sentence_ssml(sentence))
    return "<speak>" + "".join(parts) + "</speak>"


def prepend_pre_roll(samples: Iterable[float], sample_rate: int, milliseconds: int = DEFAULT_PRE_ROLL_MS) -> tuple[float, ...]:
    """Add exactly one leading silent buffer, expressed in source samples."""
    if milliseconds < 0:
        raise ValueError("pre-roll must be non-negative")
    source = tuple(float(value) for value in samples)
    count = round(sample_rate * milliseconds / 1000)
    return (0.0,) * count + source


def declick_pcm_onset(samples: Iterable[float], sample_rate: int) -> tuple[float, ...]:
    """Protect the PCM attack; taper only a real discontinuity at sample zero.

    Speech that already begins at the noise floor needs no attack envelope.
    A sub-millisecond ramp on an abrupt edge avoids a click without erasing
    an entire unvoiced stop burst. It neither drops nor inserts PCM.
    """
    source = tuple(samples)
    if not source or abs(source[0]) <= 0.002:
        return source
    count = min(len(source) // 2, max(2, round(sample_rate * .0005)))
    if count <= 1:
        return source
    return tuple(value * (i / (count - 1)) for i, value in enumerate(source[:count])) + source[count:]


def resample_mono(samples: Iterable[float], source_rate: int, target_rate: int) -> tuple[float, ...]:
    """High-quality mono resampling through torchaudio's band-limited kernel, with pure-Python fallback."""
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    source = tuple(float(value) for value in samples)
    if source_rate == target_rate or not source:
        return source

    try:
        import torch
        import torchaudio.functional as F
    except ModuleNotFoundError:
        target_len = max(1, round(len(source) * target_rate / source_rate))
        if len(source) == 1:
            return (source[0],) * target_len
        ratio = source_rate / target_rate
        last = len(source) - 1
        out: list[float] = []
        for idx in range(target_len):
            pos = idx * ratio
            left = int(pos)
            if left >= last:
                out.append(source[last])
            else:
                frac = pos - left
                out.append(source[left] * (1.0 - frac) + source[left + 1] * frac)
        return tuple(out)

    tensor = torch.tensor(source, dtype=torch.float32)
    converted = F.resample(tensor, source_rate, target_rate)
    return tuple(float(value) for value in converted.cpu().tolist())


def peak_normalize(samples: Iterable[float], safe_peak: float = SAFE_PEAK) -> tuple[float, ...]:
    """Normalize audio to a safe peak."""
    values = tuple(float(value) for value in samples)
    if not values:
        return values
    max_val = max(abs(value) for value in values)
    if max_val > 0:
        values = tuple((value / max_val) * safe_peak for value in values)
    return values


def validate_audio(samples: Iterable[float], *, name: str = "audio") -> tuple[float, ...]:
    """Validate a model buffer without changing its dynamics."""
    values = tuple(float(value) for value in samples)
    if not values:
        raise ValueError(f"{name} is empty")
    if not all(math.isfinite(value) for value in values):
        raise ValueError(f"{name} contains non-finite samples")
    if max(abs(value) for value in values) > 1.0:
        raise ValueError(f"{name} exceeds [-1, 1]")
    return values
