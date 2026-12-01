"""Dictionary-backed Russian stress & contextual homograph disambiguation for Silero v5.5.

Loads Roman's curated ``replace-rus.txt`` once into O(1) word tables and
first-token-bucketed phrase tables, preserves project pronunciation/ё
exceptions, never pins ambiguous bare homographs globally, and disambiguates
common Russian homographs using sentence context (< 1 ms per utterance).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

_DEFAULT_DICT_PATH = Path(__file__).resolve().parents[2] / "content/tts/replace-rus.txt"
_ENTRY_RE = re.compile(r'^(\^?)"([^"]*)"\s+"([^"]*)"\s*$')
_ACUTE = "\u0301"
_CYR_VOWEL_ACUTE_RE = re.compile(r"([аеиоуыэюяАЕИОУЫЭЮЯ])\u0301")
_PLUS_CYR_VOWEL_RE = re.compile(r"\+([аеёиоуыэюяАЕЁИОУЫЭЮЯ])")
_YO_ACUTE_RE = re.compile(r"([ёЁ])\u0301")
_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:-[A-Za-zА-Яа-яЁё0-9]+)*")
_MULTIWORD_SPLIT_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9-]+")

# Project-verified overrides from voice_pipeline must never be degraded by
# external dictionary entries (e.g. RHVoice phonetic respellings like "тваё́м").
_PROTECTED_TERMS = frozenset({
    "rvc", "stt", "tts", "s2s", "llm", "api", "langgraph", "qwen",
    "еще", "ее", "нем", "идет", "пойдет", "придет", "найдет", "пройдет", "уйдет",
    "ждет", "поет", "живет", "зовет", "берет", "дает", "ведет", "везет", "плывет",
    "цветет", "растет", "теплый", "теплая", "теплое", "веселый", "веселая",
    "легкий", "зеленый", "желтый", "черный", "темный", "звездочка", "ежик", "елка",
    "мед", "лед", "самолет", "вертолет", "котенок", "утенок", "лисенок",
    "медвежонок", "зайчонок", "ребенок", "береза", "слезы", "вдвоем", "втроем",
    "твое", "мое", "свое", "твоем", "моем", "своем", "причем", "счет", "полет",
    "прием", "подъем",
})

# Bare homographs are never globally pinned to one stress in single-word mode.
_HOMOGRAPH_WORDS = frozenset({
    "белка", "белки", "белку", "белок", "белком", "белков", "белке",
    "замок", "замка", "замки", "замку", "замке", "замком", "замков",
    "мука", "муки", "муку", "муке", "мукой", "мукою",
    "кружки", "кружек", "кружка", "кружку",
    "стрелки", "стрелок",
    "хлопок", "хлопка",
    "стоит", "стоят",
    "плачу",
    "мою",
    "духи", "духов",
    "атлас", "атласа",
    "дорога", "дорогой",
    "орган", "органа", "органы",
    "гвоздики", "гвоздик",
    "полки", "полков",
    "пропасть",
    "писать",
    "вина", "вину",
    "пиры",
})

# Safe non-Russian tokens from replace-rus.txt whose orthography intentionally differs.
_SAFE_REWRITE_SOURCES = frozenset({
    "atari", "bmw", "oasis", "fujifilm", "fuji", "pvp",
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x",
})

# (target_forms -> (cues_A, stressed_A, cues_B, stressed_B))
# When cues_A strictly outscore cues_B (or vice versa), emit stressed form.
_HOMOGRAPH_RULES: tuple[tuple[dict[str, tuple[str, str]], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        {"белки": ("б+елки", "белк+и"), "белка": ("б+елка", "белк+а"),
         "белку": ("б+елку", "белк+у"), "белков": ("б+елков", "белк+ов"),
         "белок": ("б+елок", "бел+ок")},
        ("парк", "лес", "дерев", "ветк", "сосн", "елк", "ёлк", "орех", "орешк", "дупл",
         "бега", "прыга", "скач", "пушист", "рыж", "хвост", "звер", "животн", "грыз", "белоч"),
        ("яйц", "яиц", "яич", "желт", "пищ", "продукт", "мяс", "рыб", "молок", "творог",
         "сыр", "пита", "мышц", "организм", "витамин", "углевод", "жир", "глаз", "взгляд",
         "содерж", "состо", "богат"),
    ),
    (
        {"замок": ("з+амок", "зам+ок"), "замка": ("з+амка", "замк+а"),
         "замки": ("з+амки", "замк+и"), "замку": ("з+амку", "замк+у"),
         "замке": ("з+амке", "замк+е"), "замком": ("з+амком", "замк+ом"),
         "замков": ("з+амков", "замк+ов")},
        ("рыцар", "корол", "принц", "принцес", "дракон", "башн", "крепост", "старин",
         "средневек", "сказочн", "дворец", "песча", "песк", "воздушн", "высок"),
        ("двер", "ключ", "откры", "закры", "запер", "взлом", "слом", "почин",
         "висяч", "навесн", "велосипед", "чемодан", "молн", "скважин", "щелч", "щелк", "защел"),
    ),
    (
        {"мука": ("м+ука", "мук+а"), "муки": ("м+уки", "мук+и"),
         "муку": ("м+уку", "мук+у"), "муке": ("м+уке", "мук+е"),
         "мукой": ("м+укой", "мук+ой")},
        ("боль", "страд", "тяж", "невынос", "терп", "сердеч", "адск", "душевн"),
        ("тест", "пирог", "хлеб", "блин", "печ", "выпеч", "пек", "пшенич", "ржано",
         "просе", "мешк", "ложк", "стакан", "сахар", "масл", "яйц", "замес"),
    ),
    (
        {"кружки": ("кр+ужки", "кружк+и")},
        ("ча", "коф", "молок", "вод", "компот", "нали", "пит", "пь", "посуд",
         "кухн", "горяч", "разби", "керамич", "стеклян", "фарфор"),
        ("рисова", "танц", "шахмат", "лепк", "школ", "ходит", "кругл", "бумаг",
         "вырез", "нарисова", "цветн", "интерес"),
    ),
    (
        {"стрелки": ("стр+елки", "стрелк+и")},
        ("час", "циферблат", "будильник", "компас", "весы", "показыва", "минут",
         "секунд", "крут", "указат", "железн", "дорог"),
        ("лук", "руж", "снайпер", "метк", "стреля", "мишен", "тир", "отряд", "солдат"),
    ),
    (
        {"хлопок": ("хл+опок", "хлоп+ок"), "хлопка": ("хл+опка", "хлопк+а"),
         "хлопку": ("хл+опку", "хлопк+у"), "хлопке": ("хл+опке", "хлопк+е"),
         "хлопком": ("хл+опком", "хлопк+ом")},
        ("ткан", "рубаш", "плать", "одежд", "натуральн", "мягк", "волокн", "постель", "полотен",
         "раст", "урожа", "куст", "поле", "полях", "бел"),
        ("ладош", "громк", "звонк", "резк", "услыш", "раздал", "шарик", "петард"),
    ),
    (
        {"стоит": ("ст+оит", "сто+ит"), "стоят": ("ст+оят", "сто+ят")},
        ("рубл", "денег", "дорог", "дешев", "дёшев", "бесплатн", "цен", "скольк",
         "попроб", "того", "помнит", "волнова", "боят", "ждат", "сказат", "сделат", "знат"),
        ("стол", "полк", "шкаф", "окн", "двер", "угл", "дом", "дерев", "очеред",
         "тихо", "неподвижн", "ровно", "прямо", "рядом", "возле", "около", "у", "на", "в"),
    ),
    (
        {"плачу": ("пл+ачу", "плач+у")},
        ("слез", "слёз", "грустн", "обид", "больно", "громк", "горьк"),
        ("касс", "билет", "денег", "рубл", "покупк", "карточк", "магазин", "счет", "счёт"),
    ),
    (
        {"мою": ("м+ою", "мо+ю")},
        ("рук", "лиц", "посуд", "голову", "волос", "овощ", "фрукт", "яблок", "мылом", "водой", "кран"),
        ("игрушк", "книг", "сказк", "комнат", "машин", "кошк", "собак", "кроват", "шапк", "куртк", "любим"),
    ),
    (
        {"духи": ("д+ухи", "дух+и")},
        ("лесн", "злые", "добр", "сказочн", "волшебн", "привид", "горн", "предки"),
        ("пахн", "аромат", "флакон", "брызг", "мамин", "цветоч", "сладк"),
    ),
    (
        {"атлас": ("+атлас", "атл+ас")},
        ("карт", "географ", "мир", "стран", "материк", "книг", "страниц"),
        ("ткан", "шёлк", "шелк", "лент", "блестящ", "плать", "гладк"),
    ),
    (
        {"дорога": ("дор+ога", "дорог+а")},
        ("дальн", "длин", "лесн", "асфальт", "машин", "ведет", "ведёт", "путь", "троп", "домой", "ровн"),
        ("сердц", "очень", "слишком", "покупк", "цен", "стоим", "память"),
    ),
    (
        {"орган": ("+орган", "орг+ан")},
        ("тел", "сердц", "дыхан", "слух", "зрен", "внутрен", "организм", "врач"),
        ("музык", "звуч", "клавиш", "труб", "церк", "концерт", "бах"),
    ),
    (
        {"гвоздики": ("гв+оздики", "гвозд+ики")},
        ("молот", "заби", "доск", "стен", "желез", "инструмент"),
        ("цвет", "букет", "красн", "розов", "пахн", "подари", "ваз"),
    ),
    (
        {"полки": ("п+олки", "полк+и")},
        ("книг", "книжн", "игруш", "шкаф", "стен", "пыль", "постав", "верхн", "нижн"),
        ("солдат", "арм", "войск", "бой", "генерал", "сраж", "марш"),
    ),
    (
        {"пропасть": ("пр+опасть", "проп+асть")},
        ("глубок", "край", "скал", "гор", "ущель", "бездн", "темн"),
        ("может", "могут", "должен", "боится", "чтобы", "совсем", "след"),
    ),
    (
        {"писать": ("пис+ать", "п+исать")},
        ("букв", "слов", "письм", "стих", "сказк", "ручк", "карандаш", "тетрад", "науч", "чита", "школ", "мел"),
        ("туалет", "горшок", "штанишк", "подгуз", "терпеть", "срочно"),
    ),
)

_HOMOGRAPH_INDEX: dict[str, tuple[dict[str, tuple[str, str]], tuple[str, ...], tuple[str, ...]]] = {
    word: rule
    for rule in _HOMOGRAPH_RULES
    for word in rule[0]
}


def acute_to_silero_plus(text: str) -> str:
    """Convert combining acute accents (U+0301) into Silero '+vowel' markers."""
    cleaned = _YO_ACUTE_RE.sub(r"\1", text)
    return _CYR_VOWEL_ACUTE_RE.sub(r"+\1", cleaned)


def silero_plus_to_acute(text: str) -> str:
    """Convert Silero '+vowel' markers into Unicode combining acute (U+0301)."""
    return _PLUS_CYR_VOWEL_RE.sub(
        lambda m: m.group(1) if m.group(1).lower() == "ё" else m.group(1) + _ACUTE,
        text,
    )


def _match_case(template: str, replacement: str) -> str:
    if not template or "+" in template:
        return replacement
    if template.isupper() and len(template) > 1:
        # Preserve acronyms only when replacement isn't explicitly mixed-case phonetic.
        return replacement
    if template[0].isupper():
        idx = 1 if replacement.startswith("+") and len(replacement) > 1 else 0
        if idx == 1:
            return "+" + replacement[1].upper() + replacement[2:]
        return replacement[0].upper() + replacement[1:]
    return replacement


@lru_cache(maxsize=1)
def load_stress_tables(dict_path: str | Path = _DEFAULT_DICT_PATH) -> dict[str, object]:
    """Load replace-rus.txt into fast O(1) word and head-bucketed phrase lookups."""
    path = Path(dict_path)
    ci_words: dict[str, str] = {}
    cs_words: dict[str, str] = {}
    phrases_by_head: dict[str, list[tuple[bool, tuple[str, ...], str]]] = {}
    imported = 0

    if path.is_file():
        for raw_line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            match = _ENTRY_RE.match(raw_line)
            if not match:
                continue
            case_sensitive = match.group(1) == "^"
            src_raw = match.group(2).strip(" ,.!?:;\"'()«»")
            dst_raw = match.group(3).strip(" ,.!?:;\"'()«»")
            if not src_raw or not dst_raw or not any(ch.isalnum() for ch in src_raw):
                continue

            src_tokens = tuple(_MULTIWORD_SPLIT_RE.findall(src_raw))
            dst_tokens = tuple(_MULTIWORD_SPLIT_RE.findall(dst_raw.replace(_ACUTE, "")))
            if not src_tokens or not dst_tokens:
                continue

            src_norm = " ".join(src_tokens).lower().replace("ё", "е")
            dst_norm = " ".join(dst_tokens).lower().replace("ё", "е")
            is_pure_stress = src_norm == dst_norm
            is_safe_non_rus = src_norm in _SAFE_REWRITE_SOURCES

            if not (is_pure_stress or is_safe_non_rus):
                # Skip RHVoice/Balabolka phonetic vowel corruptions & fanfic name overrides.
                continue

            silero_dst = acute_to_silero_plus(dst_raw)
            if len(src_tokens) == 1:
                word_src = src_tokens[0]
                key_ci = word_src.lower()
                if key_ci.replace("ё", "е") in _PROTECTED_TERMS:
                    continue
                if key_ci in _HOMOGRAPH_WORDS:
                    continue
                if case_sensitive:
                    cs_words.setdefault(word_src, silero_dst)
                else:
                    ci_words.setdefault(key_ci, silero_dst)
                imported += 1
            else:
                head = src_tokens[0].lower().replace("ё", "е")
                phrases_by_head.setdefault(head, []).append((case_sensitive, src_tokens, silero_dst))
                imported += 1

    # Prefer longest phrase matches first in each head bucket.
    for head in phrases_by_head:
        phrases_by_head[head].sort(key=lambda item: (-len(item[1]), not item[0]))

    return {
        "imported": imported,
        "ci_words": ci_words,
        "cs_words": cs_words,
        "phrases_by_head": {k: tuple(v) for k, v in phrases_by_head.items()},
    }


def _sentence_token_bounds(text: str, matches: list[re.Match[str]]) -> list[tuple[int, int]]:
    """Map each token index to [start_idx, end_idx) within its sentence boundary."""
    n = len(matches)
    bounds: list[tuple[int, int]] = [(0, n)] * n
    seg_start = 0
    for i in range(n - 1):
        between = text[matches[i].end():matches[i + 1].start()]
        if any(ch in ".!?;…" for ch in between):
            span = (seg_start, i + 1)
            for k in range(seg_start, i + 1):
                bounds[k] = span
            seg_start = i + 1
    span = (seg_start, n)
    for k in range(seg_start, n):
        bounds[k] = span
    return bounds


def _disambiguate_homograph(
    token: str,
    context_tokens: list[str],
    index: int,
    span: tuple[int, int],
) -> str | None:
    key = token.lower()
    rule = _HOMOGRAPH_INDEX.get(key)
    if rule is None:
        return None
    variants, cues_a, cues_b = rule
    stressed_a, stressed_b = variants[key]
    start_idx, end_idx = span

    def score_cues(cues: tuple[str, ...]) -> int:
        best = 0
        for j in range(start_idx, end_idx):
            if j == index:
                continue
            low = context_tokens[j].lower()
            dist = abs(j - index)
            weight = 3 if dist <= 2 else 2 if dist <= 5 else 1
            if any(low.startswith(cue) for cue in cues):
                best += weight
        return best

    sa = score_cues(cues_a)
    sb = score_cues(cues_b)
    if sa == sb:
        return None
    chosen = stressed_a if sa > sb else stressed_b
    return _match_case(token, chosen)


def apply_stress(text: str, dict_path: str | Path = _DEFAULT_DICT_PATH, *, style: str = "acute") -> str:
    """Apply contextual homograph stress and curated Roman dictionary stresses.

    ``style='acute'`` emits Unicode combining acute (``бе́лки``, safe for
    VoxCPM2 and standard text); ``style='silero'`` emits Silero ``+vowel``
    markers (``б+елки``).
    """
    if style not in {"acute", "silero"}:
        raise ValueError(f"unsupported stress style: {style}")
    if not text:
        return text
    tables = load_stress_tables(dict_path)
    ci_words: dict[str, str] = tables["ci_words"]  # type: ignore[assignment]
    cs_words: dict[str, str] = tables["cs_words"]  # type: ignore[assignment]
    phrases_by_head: dict[str, tuple[tuple[bool, tuple[str, ...], str], ...]] = tables["phrases_by_head"]  # type: ignore[assignment]

    matches = list(_WORD_RE.finditer(text))
    if not matches:
        return text

    fmt = silero_plus_to_acute if style == "acute" else (lambda s: s)
    raw_tokens = [m.group(0) for m in matches]
    sent_bounds = _sentence_token_bounds(text, matches)
    resolved: dict[int, str] = {}

    # 1. Contextual homograph pass scoped within sentence boundaries.
    for idx, tok in enumerate(raw_tokens):
        if "+" in tok or _ACUTE in tok:
            continue
        stress_word = _disambiguate_homograph(tok, raw_tokens, idx, sent_bounds[idx])
        if stress_word is not None:
            resolved[idx] = fmt(stress_word)

    # 2. Multi-word dictionary phrase pass (only checking buckets whose head exists).
    idx = 0
    total = len(matches)
    occupied: set[int] = set(resolved)
    phrase_spans: dict[int, tuple[int, str]] = {}
    while idx < total:
        if idx in occupied:
            idx += 1
            continue
        head = raw_tokens[idx].lower().replace("ё", "е")
        candidates = phrases_by_head.get(head)
        matched = False
        if candidates:
            for cs, pat_tokens, dst_phrase in candidates:
                plen = len(pat_tokens)
                if idx + plen > total or any(k in occupied for k in range(idx, idx + plen)):
                    continue
                # Ensure tokens are separated only by simple spaces/punctuation (not sentences).
                gap_ok = all(
                    re.fullmatch(r"[\s,]+", text[matches[k].end():matches[k + 1].start()])
                    for k in range(idx, idx + plen - 1)
                )
                if not gap_ok:
                    continue
                if cs:
                    eq = all(raw_tokens[idx + k] == pat_tokens[k] for k in range(plen))
                else:
                    eq = all(raw_tokens[idx + k].lower() == pat_tokens[k].lower() for k in range(plen))
                if eq:
                    phrase_spans[idx] = (matches[idx + plen - 1].end(), fmt(dst_phrase))
                    for k in range(idx, idx + plen):
                        occupied.add(k)
                    idx += plen
                    matched = True
                    break
        if not matched:
            idx += 1

    # 3. Single-word dictionary lookup for remaining tokens + stitch output.
    out: list[str] = []
    cursor = 0
    idx = 0
    while idx < total:
        m = matches[idx]
        if m.start() < cursor:
            idx += 1
            continue
        out.append(text[cursor:m.start()])
        if idx in phrase_spans:
            end_pos, dst_phrase = phrase_spans[idx]
            out.append(_match_case(text[m.start():end_pos], dst_phrase))
            cursor = end_pos
            while idx < total and matches[idx].start() < end_pos:
                idx += 1
            continue
        tok = m.group(0)
        if idx in resolved:
            out.append(resolved[idx])
        elif "+" in tok or _ACUTE in tok or (m.start() > 0 and text[m.start() - 1] == "+"):
            out.append(tok)
        elif tok in cs_words:
            out.append(fmt(cs_words[tok]))
        else:
            repl = ci_words.get(tok.lower())
            out.append(_match_case(tok, fmt(repl)) if repl is not None else tok)
        cursor = m.end()
        idx += 1
    out.append(text[cursor:])
    return "".join(out)
