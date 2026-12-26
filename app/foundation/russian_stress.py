"""Dictionary-backed Russian stress & contextual homographs for shared TTS preprocessing.

Loads Roman's curated ``replace-rus.txt`` once into O(1) word tables and
first-token-bucketed phrase tables, preserves project pronunciation/ё
exceptions, never pins ambiguous bare homographs globally, and disambiguates
common Russian homographs using local context and an optional cached RUAccent model.
"""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import re
import threading

_DEFAULT_DICT_PATH = Path(__file__).resolve().parents[2] / "content/tts/replace-rus.txt"
_DEFAULT_RUACCENT_CACHE_DIR = Path(__file__).resolve().parents[2] / "runtime/cache/ruaccent"
_ENTRY_RE = re.compile(r'^(\^?)"([^"]*)"\s+"([^"]*)"\s*$')
_ACUTE = "\u0301"
_CYR_VOWELS = frozenset("аеёиоуыэюяАЕЁИОУЫЭЮЯ")
_CYR_VOWEL_ACUTE_RE = re.compile(r"([аеиоуыэюяАЕИОУЫЭЮЯ])\u0301")
_PLUS_CYR_VOWEL_RE = re.compile(r"\+([аеёиоуыэюяАЕЁИОУЫЭЮЯ])")
_YO_ACUTE_RE = re.compile(r"([ёЁ])\u0301")
_WORD_RE = re.compile(
    r"(?:\+(?=[А-Яа-яЁё]))?[A-Za-zА-Яа-яЁё0-9\u0301]+(?:(?:\+(?=[А-Яа-яЁё])|-)[A-Za-zА-Яа-яЁё0-9\u0301]+)*"
)
_MULTIWORD_SPLIT_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9-]+")
_RUACCENT_LOCK = threading.Lock()
_ruaccent_instance: object | None = None
_ruaccent_load_failed = False
_CONTRAST_CONJUNCTIONS = frozenset({"а", "но", "зато", "однако"})
_PROTEIN_SOURCE_STEMS = ("куриц", "курин", "соя", "сои", "соев", "чечевиц", "бобов")
_PROTEIN_SOURCE_RELATIONS = ("получ", "извлек", "выдел", "содерж", "поступ", "источник")
_PROTEIN_FOOD_STEMS = _PROTEIN_SOURCE_STEMS + (
    "яйц", "яиц", "яич", "мяс", "рыб", "молок", "творог", "сыр", "фасол", "горох", "орех", "орешк",
)
_PRESENCE_PARTICLES = frozenset({"и", "не", "только", "тоже", "также", "даже", "ещё", "еще", "уже"})
_SKY_WORD_STRESS = {"небо": "н+ебо", "неба": "н+еба", "небу": "н+ебу",
                    "небом": "н+ебом", "небе": "н+ебе"}
_EXPLICIT_WORD_STRESS = {
    "ого": "ог+о",
    "конешно": "кон+ешно",
    "здоровяк": "здоров+як",
    "здоровяка": "здоровяк+а",
    "здоровяку": "здоровяк+у",
    "здоровяком": "здоровяк+ом",
    "здоровяке": "здоровяк+е",
    "здоровяки": "здоровяк+и",
    "здоровяков": "здоровяк+ов",
    "здоровякам": "здоровяк+ам",
    "здоровяками": "здоровяк+ами",
    "здоровяках": "здоровяк+ах",
}

_SHTORM_PRODUCT_WORD_STRESS = {
    # Exact unambiguous forms frequently spoken by the telephone. The
    # curated external dictionary has no entries for these forms; avoid
    # relying on an optional accentor or guessing stresses from inflection.
    # Manual source stress still has precedence. No ё/monosyllables marked.
    "точно": "т+очно", "верно": "в+ерно", "отлично": "отл+ично",
    "хорошо": "хорош+о", "ладно": "л+адно", "понятно": "пон+ятно",
    "правильно": "пр+авильно", "молодец": "молод+ец",
    "нажми": "нажм+и", "подними": "подним+и", "положи": "полож+и",
    "назови": "назов+и", "повтори": "повтор+и", "расскажи": "расскаж+и",
    "трубку": "тр+убку", "кнопку": "кн+опку", "пожалуйста": "пож+алуйста",
    "продолжим": "прод+олжим", "попробуем": "попр+обуем",
    "получится": "пол+учится", "услышал": "усл+ышал",
    "мишка": "м+ишка", "миша": "м+иша",
    "прививка": "прив+ивка", "капельница": "к+апельница",
    "педиатр": "педи+атр", "регистратура": "регистрат+ура",
    "поликлиника": "поликл+иника",
    "кружек": "кр+ужек",  # genitive plural of a cup, not кружок
}
# Canonical exact familiar Russian vocatives only; not a name recognizer or
# arbitrary stress correction for an unknown child name. Existing recorded
# name clips are selected before this private TTS fallback.
_SHTORM_PRODUCT_NAME_STRESS = {
    "Саша": "С+аша", "Маша": "М+аша", "Рома": "Р+ома", "Вика": "В+ика",
    "Соня": "С+оня", "Дима": "Д+има", "Ваня": "В+аня", "Кирилл": "Кир+илл",
}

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
    "кружки", "кружек", "кружка", "кружку", "ирис",
    "стрелки", "стрелок",
    "хлопок", "хлопка",
    "стоит", "стоят",
    "плачу", "мою", "дома", "моем", "берет",
    "духи", "духов",
    "атлас", "атласа",
    "дорога", "дорогой",
    "орган", "органа", "органы",
    "гвоздики", "гвоздик",
    "полки", "полков",
    "пропасть",
    "писать",
    "вина", "вину",
    "пиры", "поля", "все",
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
         "бега", "прыга", "скач", "пушист", "рыж", "хвост", "звер", "животн", "грыз", "белоч", "метелк", "метёлк", "ели"),
        ("яйц", "яиц", "яич", "желт", "пищ", "продукт", "мяс", "рыб", "молок", "творог",
         "сыр", "пита", "мышц", "организм", "витамин", "углевод", "жир", "глаз", "взгляд",
         "содерж", "состо", "богат", "полез", "фасол", "горох", "протеин", "аминокисл"),
    ),
    (
        {"замок": ("з+амок", "зам+ок"), "замка": ("з+амка", "замк+а"),
         "замки": ("з+амки", "замк+и"), "замку": ("з+амку", "замк+у"),
         "замке": ("з+амке", "замк+е"), "замком": ("з+амком", "замк+ом"),
         "замков": ("з+амков", "замк+ов")},
        ("рыцар", "корол", "принц", "принцес", "дракон", "башн", "крепост", "старин",
         "средневек", "сказочн", "дворец", "песча", "песк", "воздушн", "высок",
         "рек", "речк", "гор", "холм", "озер", "озёр", "мост", "стен"),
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


def _has_yo(word: str) -> bool:
    return "ё" in word or "Ё" in word


def _cyrillic_vowel_count(word: str) -> int:
    return sum(1 for ch in word if ch in _CYR_VOWELS)


def _is_russian_polysyllable(word: str) -> bool:
    clean = word.replace("+", "").replace(_ACUTE, "")
    if not clean or _has_yo(clean):
        return False
    has_cyr = any("а" <= ch <= "я" or "А" <= ch <= "Я" for ch in clean)
    has_lat = any("a" <= ch <= "z" or "A" <= ch <= "Z" for ch in clean)
    return has_cyr and not has_lat and _cyrillic_vowel_count(clean) >= 2


def _strip_stress_marks(text: str) -> str:
    return text.replace("+", "").replace(_ACUTE, "")


def _sanitize_word_stress(word: str) -> str:
    """Never place '+' or combining acute on monosyllabic words or words with 'ё'."""
    if not word or ("+" not in word and _ACUTE not in word):
        return word
    parts = word.split("-")
    cleaned: list[str] = []
    for part in parts:
        if _has_yo(part) or _cyrillic_vowel_count(part) <= 1:
            cleaned.append(_strip_stress_marks(part))
        else:
            cleaned.append(part)
    return "-".join(cleaned)


def ruaccent_cache_dir() -> Path:
    configured = os.environ.get("MISHKA_RUACCENT_CACHE_DIR", "").strip()
    return Path(configured).expanduser() if configured else _DEFAULT_RUACCENT_CACHE_DIR


def _ruaccent_enabled() -> bool:
    return os.environ.get("MISHKA_RUACCENT_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def _has_cached_ruaccent_files(cache_dir: Path) -> bool:
    try:
        return cache_dir.is_dir() and any(cache_dir.iterdir())
    except OSError:
        return False


def prewarm_ruaccent(
    *,
    cache_dir: str | Path | None = None,
    allow_download: bool = True,
    omograph_model_size: str = "turbo3.1",
    use_dictionary: bool = True,
    device: str = "CPU",
) -> bool:
    """Load RUAccent into memory; offline-safe by default unless allow_download=True."""
    global _ruaccent_instance, _ruaccent_load_failed
    if not _ruaccent_enabled():
        return False
    target = Path(cache_dir).expanduser() if cache_dir is not None else ruaccent_cache_dir()
    with _RUACCENT_LOCK:
        if _ruaccent_instance is not None:
            return True
        if not allow_download and not _has_cached_ruaccent_files(target):
            return False
        try:
            from ruaccent import RUAccent
            if allow_download:
                target.mkdir(parents=True, exist_ok=True)
            accentizer = RUAccent()
            try:
                accentizer.load(
                    omograph_model_size=omograph_model_size,
                    use_dictionary=use_dictionary,
                    workdir=str(target),
                    device=device,
                )
            except TypeError:
                accentizer.load(
                    omograph_model_size=omograph_model_size,
                    use_dictionary=use_dictionary,
                    workdir=str(target),
                )
            _ruaccent_instance = accentizer
            _ruaccent_load_failed = False
            return True
        except Exception:
            if not allow_download:
                _ruaccent_load_failed = True
            return False


def _get_ruaccent() -> object | None:
    if _ruaccent_instance is not None:
        return _ruaccent_instance
    if _ruaccent_load_failed or not _ruaccent_enabled():
        return None
    if prewarm_ruaccent(allow_download=False):
        return _ruaccent_instance
    return None


def ruaccent_available() -> bool:
    return _get_ruaccent() is not None


@lru_cache(maxsize=2048)
def _ruaccent_process_cached(accentizer: object, plain_text: str) -> str:
    return str(accentizer.process_all(plain_text))


def _ruaccent_token_map(text: str, raw_tokens: list[str]) -> dict[int, str]:
    accentizer = _get_ruaccent()
    if accentizer is None:
        return {}
    plain = _strip_stress_marks(text)
    try:
        stressed = _ruaccent_process_cached(accentizer, plain)
    except TypeError:
        try:
            stressed = str(accentizer.process_all(plain))
        except Exception:
            return {}
    except Exception:
        return {}
    ru_tokens = _WORD_RE.findall(stressed)
    if len(ru_tokens) != len(raw_tokens):
        return {}
    result: dict[int, str] = {}
    for idx, (orig, cand) in enumerate(zip(raw_tokens, ru_tokens)):
        orig_clean = _strip_stress_marks(orig)
        cand_clean = _strip_stress_marks(cand)
        if orig_clean.lower().replace("ё", "е") != cand_clean.lower().replace("ё", "е"):
            continue
        result[idx] = _sanitize_word_stress(cand)
    return result


def _match_case(template: str, replacement: str) -> str:
    if not template or "+" in template:
        return replacement
    if template.isupper() and len(template) > 1:
        # Preserve acronyms only when replacement isn't explicitly mixed-case phonetic.
        return replacement
    idx = 1 if replacement.startswith("+") and len(replacement) > 1 else 0
    if template[0].isupper():
        if idx == 1:
            return "+" + replacement[1].upper() + replacement[2:]
        return replacement[0].upper() + replacement[1:]
    if template[0].islower() and len(replacement) > idx:
        return replacement[:idx] + replacement[idx].lower() + replacement[idx + 1:]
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

            # After legitimate vowel+acute pairs have been converted, any
            # leftover combining mark is an unattached legacy editor artefact.
            silero_dst = acute_to_silero_plus(dst_raw).replace(_ACUTE, "").strip()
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
                silero_dst = _WORD_RE.sub(lambda m: _match_case(m.group(0),
                    _SKY_WORD_STRESS.get(m.group(0).lower(), m.group(0))), silero_dst)
                phrases_by_head.setdefault(head, []).append((case_sensitive, src_tokens, silero_dst))
                imported += 1

    # Written sky е stays stressed е before RUAccent; explicit palate ё stays literal.
    ci_words.update(_SKY_WORD_STRESS)
    ci_words.update(_EXPLICIT_WORD_STRESS)

    # Prefer longest phrase matches first in each head bucket.
    for head in phrases_by_head:
        phrases_by_head[head].sort(key=lambda item: (-len(item[1]), not item[0]))

    return {
        "imported": imported,
        "ci_words": ci_words,
        "cs_words": cs_words,
        "phrases_by_head": {k: tuple(v) for k, v in phrases_by_head.items()},
    }


def _sentence_token_bounds(text: str, matches: list[re.Match[str]], *, split_clauses: bool = False) -> list[tuple[int, int]]:
    """Map tokens to sentence/clause spans without crossing an explicit contrast."""
    n = len(matches)
    bounds: list[tuple[int, int]] = [(0, n)] * n
    seg_start = 0
    seps = ".!?;…,:—" if split_clauses else ".!?;…"
    for i in range(n - 1):
        between = text[matches[i].end():matches[i + 1].start()]
        contrast = matches[i + 1].group(0).lower() in _CONTRAST_CONJUNCTIONS
        if any(ch in seps for ch in between) or contrast or (split_clauses and " - " in between):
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
    sentence_span: tuple[int, int] | None = None,
) -> str | None:
    if "-" in token and token.lower() not in _HOMOGRAPH_INDEX:
        parts = token.split("-")
        changed = False
        rebuilt: list[str] = []
        for part_idx, part in enumerate(parts):
            siblings = [p for j, p in enumerate(parts) if j != part_idx]
            extended = list(context_tokens) + siblings
            sib_span = (span[0], len(extended))
            sib_sent = (sentence_span[0], len(extended)) if sentence_span is not None else None
            # Only search siblings when scoring the part, without shifting original index.
            resolved_part = _disambiguate_homograph(
                part,
                context_tokens[:span[1]] + siblings + context_tokens[span[1]:],
                index,
                (span[0], span[1] + len(siblings)),
                (sentence_span[0], sentence_span[1] + len(siblings)) if sentence_span is not None else None,
            )
            if resolved_part is not None:
                rebuilt.append(resolved_part)
                changed = True
            else:
                rebuilt.append(part)
        return "-".join(rebuilt) if changed else None
    key = token.lower()
    rule = _HOMOGRAPH_INDEX.get(key)
    if rule is None:
        return None
    variants, cues_a, cues_b = rule
    stressed_a, stressed_b = variants[key]
    protein_family = "белки" in variants

    def score_in_span(active_span: tuple[int, int]) -> tuple[int, int]:
        start_idx, end_idx = active_span
        clause_lows = [_strip_stress_marks(context_tokens[j]).lower() for j in range(start_idx, end_idx)]
        has_source_relation = any(w.startswith(_PROTEIN_SOURCE_RELATIONS) for w in clause_lows)
        relative_index = index - start_idx
        has_presence = protein_family and any(
            word == "есть" and all(w in _PRESENCE_PARTICLES for w in clause_lows[
                min(j, relative_index) + 1:max(j, relative_index)
            ])
            for j, word in enumerate(clause_lows)
        )
        has_quantity = protein_family and key != "белок" and relative_index > 0 and clause_lows[
            relative_index - 1
        ] in {"много", "немало", "мало", "достаточно"}
        source_positions = {
            start_idx + j for j, word in enumerate(clause_lows)
            if protein_family and word.startswith(_PROTEIN_FOOD_STEMS)
            and (has_source_relation or ((has_presence or has_quantity) and any(
                clause_lows[k] in {"из", "в", "во"}
                and all(w.endswith(("ых", "их", "ом", "ем", "ой", "ей")) for w in clause_lows[k + 1:j])
                for k in range(max(0, j - 3), j)
            )))
        }

        def score_cues(cues: tuple[str, ...], *, is_b: bool = False) -> int:
            best = 0
            for j in range(start_idx, end_idx):
                if j == index:
                    continue
                low = clause_lows[j - start_idx]
                dist = abs(j - index)
                weight = 5 if dist == 1 else 3 if dist <= 2 else 2 if dist <= 5 else 1
                if is_b and j in source_positions:
                    # Protein in/from a food source; bare nuts can instead be an animal's food.
                    best += weight * 2
                    continue
                if any(low == cue if cue in {"у", "на", "в"} else low.startswith(cue) for cue in cues):
                    best += weight
            return best

        return score_cues(cues_a), score_cues(cues_b, is_b=True)

    sa, sb = score_in_span(span)
    # A second occurrence may have the opposite meaning; never borrow its cues.
    repeated_family = sentence_span is not None and any(
        j != index and _strip_stress_marks(context_tokens[j]).lower() in variants
        for j in range(*sentence_span)
    )
    if sa == sb and sentence_span is not None and sentence_span != span and not repeated_family:
        sa, sb = score_in_span(sentence_span)
    if sa == sb:
        return None
    chosen = stressed_a if sa > sb else stressed_b
    return _match_case(token, chosen)


# A bare word or a cut chunk is not enough to choose a reading. Retain the
# original spelling in that case, even if the dictionary has a punctuated alias.
_LOCAL_READINGS = {"дома", "плачу", "мою", "моем", "берет", "стоит", "поем",
                   "кружка", "кружку", "ирис"}

# Explicit amount + currency outranks a nearby object's location («этот дом
# стоит пять рублей»). Only consume a direct, bounded monetary complement in
# the same clause, not an arbitrary mention of money farther away.
_PRICE_NUMERALS = frozenset({
    "ноль", "один", "одна", "одно", "одного", "одной", "два", "две", "двух",
    "три", "трёх", "трех", "четыре", "четырёх", "четырех", "пять", "пяти",
    "шесть", "шести", "семь", "семи", "восемь", "восьми", "девять", "девяти",
    "десять", "десяти", "одиннадцать", "одиннадцати", "двенадцать", "двенадцати",
    "тринадцать", "тринадцати", "четырнадцать", "четырнадцати", "пятнадцать", "пятнадцати",
    "шестнадцать", "шестнадцати", "семнадцать", "семнадцати", "восемнадцать", "восемнадцати",
    "девятнадцать", "девятнадцати", "двадцать", "двадцати", "тридцать", "тридцати",
    "сорок", "сорока", "пятьдесят", "пятидесяти", "шестьдесят", "шестидесяти",
    "семьдесят", "семидесяти", "восемьдесят", "восьмидесяти", "девяносто", "девяноста",
    "сто", "ста", "двести", "двухсот", "триста", "трёхсот", "трехсот",
    "четыреста", "четырёхсот", "четырехсот", "пятьсот", "пятисот",
    "шестьсот", "шестисот", "семьсот", "семисот", "восемьсот", "восьмисот",
    "девятьсот", "девятисот", "тысяча", "тысячи", "тысяч", "миллион", "миллиона", "миллионов",
    "полтора", "полторы", "полутора",
})
_PRICE_CURRENCY = frozenset({"рубль", "рубля", "рублей", "копейка", "копейки", "копеек",
                            "доллар", "доллара", "долларов", "евро"})
_PRICE_PARTICLES = frozenset({"всего", "ровно", "примерно", "около", "почти", "только", "лишь",
                             "целых", "аж", "порядка"})


def _explicit_price(words: list[str], i: int, end: int) -> bool:
    # Immediate currency or a cardinal amount followed by currency; never
    # skip a noun/verb/preposition to reach a distant price.
    j = i + 1
    while j < min(end, i + 3) and words[j] in _PRICE_PARTICLES:
        j += 1
    if j + 1 < end and words[j:j + 2] in (["не", "более"], ["не", "меньше"], ["не", "больше"]):
        j += 2
    for _ in range(9):
        if j >= end:
            return False
        word = words[j]
        if word in _PRICE_CURRENCY:
            return True
        if word not in _PRICE_NUMERALS and not re.fullmatch(r"[0-9]{1,12}", word):
            return False
        j += 1
    return False

# A local adjective is stronger than a remote «дверь» in a comparison:
# «Чем дворцовый замок отличается от замка на двери?». Do not add a
# sentence-wide дворц* cue or assume that a bare «замок» names a palace.
_PALACE_CASTLE = {
    "замок": "дворцовый", "замка": "дворцового", "замку": "дворцовому",
    "замком": "дворцовым", "замке": "дворцовом", "замки": "дворцовые",
    "замков": "дворцовых", "замкам": "дворцовым", "замками": "дворцовыми",
    "замках": "дворцовых",
}


def _palace_reading(words: list[str], i: int, end: int) -> bool:
    if i == 0 or _PALACE_CASTLE.get(words[i]) != words[i - 1]:
        return False
    # Keep explicit lock contexts local, including «на двери» and «ключом».
    if i + 1 < end and words[i + 1] in {"ключом", "ключами"}:
        return False
    return not (i + 2 < end and words[i + 1] in {"на", "в", "от", "для"}
                and words[i + 2].startswith(("двер", "чемодан", "велосипед")))


_ROOM_PAIRS = {
    "сенсорная": {"комната"}, "сенсорную": {"комнату"},
    "сенсорной": {"комнаты", "комнате", "комнатой", "комнатою"},
    "сенсорною": {"комнатой", "комнатою"}, "сенсорные": {"комнаты"},
    "сенсорных": {"комнат", "комнатах"}, "сенсорным": {"комнатам"},
    "сенсорными": {"комнатами"},
}


def _unambiguous_yo(source: str) -> str | None:
    """Use dictionary spelling only when е admits no exact reading.

    Called after curated words, explicit accents and protected forms. Never
    choose a top-ranked parse, rewrite names or cache any visit's words.
    """
    word = source.casefold()
    if ("е" not in word or not (source.islower() or source.istitle())
            or re.fullmatch("[а-я]{3,}", word) is None):
        return None
    from .word_game import _morphology
    try:
        morph = _morphology()
        if morph is None or morph.word_is_known(word, strict=True) or not morph.word_is_known(word):
            return None
        parses = [p for p in morph.parse(word) if p.is_known]
        if not parses or any({"Name", "Surn", "Patr", "Abbr", "Geox", "Orgn"}.intersection(
                p.tag.grammemes) for p in parses):
            return None
        forms = {p.word for p in parses}
        if len(forms) == 1:
            form = forms.pop()
            if "ё" in form and form.replace("ё", "е") == word:
                return _match_case(source, form)
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return None


def _local_reading(key, words, i, bounds, after, before=""):
    """Only commit a pronunciation where nearby Russian grammar supports it.

    The optional morphology dictionary is already used by spoken numbers.
    Never treat its top-ranked parse (or a guessed unknown word) as truth.
    Ambiguous standalone forms keep the speaker's spelling.
    """
    from .spoken_numbers import _known_tags

    start, end = bounds
    prev = words[i - 1] if i > start else ""
    nxt = words[i + 1] if i + 1 < end else ""
    left = words[max(start, i - 2):i]
    right = words[i + 1:min(end, i + 4)]
    if key in {"кружка", "кружку"}:
        # cup (крУжка/крУжку) vs genitive/dative of кружОк
        # (кружкА/кружкУ). Require local semantic cues, never bare spelling.
        liquid = {"чай", "чая", "чаю", "вода", "воды", "водой", "молоко", "молока",
                  "молоком", "какао", "сок", "сока", "компот", "компота"}
        cup = (nxt in liquid or (nxt in {"для", "с"} and len(right) >= 2 and right[1] in liquid)
               or (prev in {"поставь", "поставил", "поставила", "возьми", "взял", "взяла",
                            "помой", "вымой", "разбил", "разбила"} and nxt in {"на", "в", "со", "с"}))
        club = (prev in {"руководитель", "участник", "участница", "педагог",
                         "занятие", "занятия", "расписание", "учитель"}
                or nxt in {"рисования", "лепки", "танцев", "шахмат", "робототехники"}
                or (key == "кружку" and prev in {"школьному", "детскому", "театральному",
                                                "танцевальному", "музыкальному", "спортивному"}))
        if cup != club:
            return ("кр+ужка" if key == "кружка" else "кр+ужку") if cup else (
                "кружк+а" if key == "кружка" else "кружк+у")
        return None
    if key == "ирис":
        # Plant (Ирис) vs sweet (ирИс). Do not assign a stress to a word
        # alone in a word-game, to a name, or across a clause boundary.
        flower = (prev in {"цветок", "садовый", "цветущий", "вырастили",
                           "посадили", "посадил", "посадила"}
                  or nxt in {"расцвёл", "расцвел", "зацвёл", "зацвел", "вырос", "цветёт", "цветет"})
        candy = (prev in {"конфета", "конфету", "сладкий", "сладкого", "съел", "съела", "съешь",
                          "жевал", "жевала"}
                 or right[:2] == ["к", "чаю"])
        if flower != candy:
            return "+ирис" if flower else "ир+ис"
        return None
    if key == "дома":
        # «Три высоких дома» has the singular genitive, unlike «высокие дома».
        counts = {"два", "три", "четыре", "оба", "полтора"}
        if prev in counts or (len(left) == 2 and left[0] in counts
                              and any(t.POS == "ADJF" for t in _known_tags(prev))):
            return "д+ома"
        if prev in {"эти", "новые", "высокие", "красивые", "строят", "стоят", "наши",
                    "строить", "нарисовали", "нарисуй", "видны", "виднеются", "вижу"}:
            return "дом+а"
        if prev in {"ты", "мы", "я", "он", "она", "вы", "они", "уже", "быть", "остаться", "сидим",
                    "у", "из", "около", "крыша", "возле", "остался", "осталась",
                    "остались", "останься", "живём", "живем", "играть", "играю", "играем",
                    "делаешь", "делаете", "мама", "папа", "бабушка", "дедушка"}:
            return "д+ома"
        if len(left) == 2 and left[0] == "у" and prev in {"нас", "вас", "меня", "тебя", "него", "неё", "нее", "них"}:
            return "д+ома"
        if i == start and nxt in {"я", "ты", "он", "она", "мы", "вы"}:
            return "д+ома"
        if i == start and nxt in {"бывают", "стояли", "построены", "видны", "похожи"}:
            return "дом+а"
        if prev in {"все", "всё", "одни", "другие"}:
            return None
        for tag in _known_tags(prev):
            if tag.POS == "ADJF" and tag.number == "plur" and tag.case in {"nomn", "accs"}:
                return "дом+а"
            if tag.POS == "ADJF" and tag.number == "sing" and tag.case == "gent" and tag.gender == "masc":
                return "д+ома"
    if key == "стоит":
        tail = words[i + 1:min(end, i + 6)]
        if tail and tail[0] == "ли":
            tail = tail[1:]
        if tail and tail[0] in {"мне", "нам", "тебе", "вам", "ему", "ей", "им"}:
            tail = tail[1:]
        # Optional time particles in «стоит ли нам сейчас идти домой».
        # Never cross a clause or borrow the locative cue «домой».
        if tail[:2] in (["всё", "же"], ["все", "же"]):
            tail = tail[2:]
        elif tail and tail[0] in {"сейчас", "сегодня", "завтра", "сначала", "сразу", "пока", "так", "это", "здесь"}:
            tail = tail[1:]
        # "Кровать", "мать" and numerals like "пять" are not infinitives.
        # Leave the price/location decision to the surrounding words.
        if tail and (tail[0] in {"кровать", "мать", "пять", "девять", "десять"}
                     or tail[0].endswith("дцать")
                     or (nxt == "печь" and tail == ["печь"]
                         and (prev in {"доме", "углу", "кухне", "избе", "комнате", "рядом"}
                              or (len(left) == 2 and left[0] in {"в", "на", "у", "около", "возле"}
                                  and any(t.POS == "NOUN" for t in _known_tags(prev)))))):
            return None
        if tail:
            tags = _known_tags(tail[0])
            if tags and all(t.POS == "INFN" for t in tags):
                return "ст+оит"
            if tags and not any(t.POS == "INFN" for t in tags):
                return None
        if tail and (tail[0].endswith(("ать", "ять", "ить", "еть", "уть", "ыть", "ться", "тись", "чь"))
                     or tail[0] in {"пойти", "идти", "уйти", "выйти", "прийти"}):
            return "ст+оит"
    if key == "мою":
        washing = {"руки", "ладошки", "ладони", "ручки", "лицо", "овощи", "волосы", "яблоко",
                   "посуду", "окна", "полы", "ноги", "ушки", "зубы", "тарелки", "зеркало"}
        if prev in {"дай", "верни", "возьми", "покажи", "про", "на", "в", "за", "под", "через",
                    "берёт", "берет", "берёшь", "берешь", "беру"}:
            return "мо+ю"
        if nxt and right[1:2] == ["зовут"] and nxt in {"маму", "сестру", "бабушку", "подругу", "кошку", "собаку"}:
            return "мо+ю"
        if prev == "я" and nxt in {"игрушку", "машинку", "куклу", "посуду", "чашку", "голову", "пол", "мою", "свою"}:
            return "м+ою"
        if prev and nxt:
            tags = _known_tags(prev)
            noun = _known_tags(nxt)
            feminine = any(t.POS in {"ADJF", "NOUN"} and t.gender == "femn" and t.case == "accs"
                           for t in noun)
            if feminine and tags and all(t.POS in {"VERB", "INFN"} and t.transitivity == "tran" for t in tags):
                return "мо+ю"
            if prev == "я" and feminine and any(t.POS == "ADJF" for t in noun):
                return "м+ою"
        if nxt in washing:
            return "м+ою"
    if key == "моем":
        if prev in {"в", "во", "на", "о", "об", "при"}:
            return "моём"
        if prev == "мы" or nxt in {"руки", "ладошки", "ладони", "ручки", "лицо", "посуду", "окна",
                                  "полы", "яблоки", "ноги", "овощи", "волосы", "тарелки"}:
            return "м+оем"
    if key == "берет":
        if not prev and not nxt:
            # Only the actual one-word game-option construction identifies the
            # noun. A bare «Берет.» can also be the verb «Берёт»; an absent
            # neighbour is not evidence, and an arbitrary colon is not a label.
            label_context = _strip_stress_marks(before).casefold().replace("ё", "е")
            if (re.search(r"(?:^|[.!?;…\n])\s*(?:один|два|три|четыре|пять|шесть|семь|"
                          r"красный|оранжевый|желтый|зеленый|голубой|синий|фиолетовый)\s*:\s*$",
                          label_context)
                    and re.match(r"^\s*(?:[.!?…]|$)", after)):
                return "бер+ет"
        if prev == "берёт" or (prev == "берет" and i > start + 1):
            return "бер+ет"
        if prev in {"красный", "синий", "белый", "мой", "этот", "надел", "надень", "надела",
                    "надевает", "надеваю", "шерстяной", "носит", "лежит", "вязаный", "носить", "висит"}:
            return "бер+ет"
        if prev in {"он", "она", "мишка", "миша", "мама", "папа", "дедушка", "бабушка", "ребёнок", "ребенок"} or nxt in {
                "книгу", "мяч", "игрушку", "за", "меня", "руку", "трубку", "мою", "свою", "карандаш"}:
            return "берёт"
        if (prev and nxt and any(t.POS == "NOUN" and t.animacy == "anim" and t.case == "nomn"
                                and t.number == "sing" for t in _known_tags(prev))
                and any(t.case == "accs" for t in _known_tags(nxt))):
            return "берёт"
        if any(t.POS == "ADJF" and t.gender == "masc" and t.case in {"nomn", "accs"}
               for t in _known_tags(prev)) and nxt in {"", "лежит", "висит", "упал", "потерялся"}:
            return "бер+ет"
    if key == "поем":
        if prev == "мы" or nxt in {"песню", "песенку", "песни", "песенки", "хором"}:
            return "поём"
        if prev == "я" or nxt in {"кашу", "суп", "яблоко", "хлеб", "обед"}:
            return "по+ем"
    if key == "плачу":
        # A causal phrase or a first-person companion clause is narrow evidence.
        # Never reach back across a period or classify "за маму" as a payment.
        if (nxt == "от" and len(right) > 1
                and right[1] in {"радости", "счастья", "боли", "страха", "грусти", "обиды", "смеха"}):
            return "пл+ачу"
        after = _strip_stress_marks(after)
        if re.match(r",\s*а потом (?:буду улыбаться|улыбнусь|засмеюсь)\b", after, re.I):
            return "пл+ачу"
        if re.match(r",\s*(?:потому что|когда) мне (?:грустно|больно|обидно|страшно)\b", after, re.I):
            return "пл+ачу"
        if nxt in {"картой", "наличными", "деньги"} or (nxt == "за" and len(right) > 1 and right[1] in {
                "хлеб", "проезд", "обед", "билет", "покупку", "покупки", "такси", "мороженое", "товар"}):
            return "плач+у"
        if not nxt and re.search(
                r"\bмне (?:грустно|больно|обидно|страшно),\s*(?:и\s+)?я\s+$", _strip_stress_marks(before), re.I):
            return "пл+ачу"
    return None


def apply_stress(
    text: str,
    dict_path: str | Path = _DEFAULT_DICT_PATH,
    *,
    style: str = "acute",
    use_ruaccent: bool | None = None,
    restore_yo: bool = False,
    shtorm_product_terms: bool = False,
) -> str:
    """Apply contextual homograph stress, curated Roman dictionary, and optional RUAccent.

    Merge precedence:
    1. Contextual homograph rules
    2. Multi-word curated dictionary phrases
    3. Single-word curated dictionary & project-protected terms
    4. Optional dictionary-only restoration of unambiguous ё for Shtorm
    5. Optional RUAccent on remaining unresolved polysyllabic non-'ё' Russian words

    ``style='acute'`` emits Unicode combining acute (``бе́лки``);
    ``style='silero'`` emits ``+vowel`` markers before the stressed vowel (``б+елки``).
    Monosyllabic words and words containing ``ё``/``Ё`` never receive stress marks.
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

    def fmt(word: str) -> str:
        silero_form = acute_to_silero_plus(word) if _ACUTE in word else word
        clean = _sanitize_word_stress(silero_form)
        return silero_plus_to_acute(clean) if style == "acute" else clean

    raw_tokens = [m.group(0) for m in matches]
    words = [_strip_stress_marks(word).lower() for word in raw_tokens]
    sent_bounds = _sentence_token_bounds(text, matches)
    clause_bounds = _sentence_token_bounds(text, matches, split_clauses=True)
    resolved: dict[int, str] = {}

    # 1. Contextual homograph pass scoped within clause boundaries (falling back to sentence).
    for idx, tok in enumerate(raw_tokens):
        if "+" in tok or _ACUTE in tok:
            continue
        key = words[idx]
        # The dictionary's «Здорово как!» would swallow the greeting's comma.
        if (key == "здорово" and idx == sent_bounds[idx][0]
                and re.match(r",\s*как\s+(?:у\s+(?:тебя|вас)\s+)?дела(?:\s+у\s+(?:тебя|вас))?\s*\?",
                             text[matches[idx].end():], re.I)):
            resolved[idx] = fmt(tok[:4] + "+" + tok[4:])
            continue
        # Historical «Ну все» alias must not turn a plural subject into
        # singular «всё». Require actual adjacent explicit plural predicate;
        # unknown/bare continuations retain existing contextual policy.
        if (key == "все" and idx > 0 and words[idx - 1] == "ну"
                and idx + 1 < len(words)
                and words[idx + 1] in {"готовы", "согласны", "рады", "пришли", "сидят",
                                       "встали", "собрались", "улыбаются", "помнят", "знают"}
                and re.fullmatch(r"[\s,]+", text[matches[idx - 1].end():matches[idx].start()])
                and text[matches[idx].end():matches[idx + 1].start()].isspace()):
            resolved[idx] = tok
            continue
        # Keep the speaker's comma in «Все, что ...».
        if key == "все" and re.match(r",\s*что\b", text[matches[idx].end():], re.I):
            particle = re.match(r",\s*что\s+ли\b", text[matches[idx].end():], re.I)
            resolved[idx] = tok if particle else _match_case(tok, "всё")
            continue
        # A legacy phrase alias «Все у тебя» -> «Всё у тебя» is only
        # valid when the continuation actually selects the singular.
        # «Все у тебя дома сидят?» has a plural subject. Never let the
        # imported prefix force ё in plural or unresolved contexts.
        if key == "все" and words[idx + 1:idx + 3] == ["у", "тебя"] and all(
                re.fullmatch(r"[\s,]+", text[matches[k].end():matches[k + 1].start()])
                for k in range(idx, idx + 2)):
            end = clause_bounds[idx][1]
            singular = idx + 3 < end and (
                words[idx + 3] in {"получилось", "получается", "получится", "готово",
                    "было", "будет", "осталось", "исправилось", "сработало", "сошлось",
                    "вышло", "закончено", "сделано", "собрано"}
                or (idx + 4 == end and words[idx + 3] in {"хорошо", "отлично", "нормально"}))
            resolved[idx] = _match_case(tok, "всё") if singular else tok
            continue
        # The dictionary's capitalized Поля means fields. Restrict the name
        # reading to a direct greeting, preserving both fields and manual marks.
        if tok == "Поля" and (
                re.search(r"\b(?:привет|здравствуй|доброе утро),\s*$", text[:matches[idx].start()], re.I)
                or re.match(r",\s*(?:привет|здравствуй|как дела)\b", text[matches[idx].end():], re.I)):
            resolved[idx] = fmt("П+оля")
            continue
        # In "ели белки и жиры" the verb is not evidence for squirrels.
        if key == "белки" and re.match(r"(?:,\s*|\s+и\s+)(?:жиры|углеводы)\b", text[matches[idx].end():], re.I):
            resolved[idx] = fmt(_match_case(tok, "белк+и"))
            continue
        if key in {"стоит", "стоят"} and _explicit_price(words, idx, clause_bounds[idx][1]):
            resolved[idx] = fmt(_match_case(tok, "ст+оит" if key == "стоит" else "ст+оят"))
            continue
        if key in _LOCAL_READINGS:
            end = matches[idx].end()
            reading = _local_reading(key, words, idx, clause_bounds[idx],
                                     text[end:end + 64], text[max(0, matches[idx].start() - 64):matches[idx].start()])
            if not reading and key in {"плачу", "стоит"}:
                reading = _disambiguate_homograph(tok, raw_tokens, idx, clause_bounds[idx])
            resolved[idx] = fmt(_match_case(tok, reading)) if reading else tok
            continue
        if (_palace_reading(words, idx, clause_bounds[idx][1])
                and text[matches[idx - 1].end():matches[idx].start()].isspace()):
            resolved[idx] = fmt(tok[:1] + "+" + tok[1:])
            continue
        # Clinic-specific preference, only for the full room name.
        if (key in _ROOM_PAIRS and idx + 1 < len(words) and words[idx + 1] in _ROOM_PAIRS[key]
                and text[matches[idx].end():matches[idx + 1].start()].isspace()):
            resolved[idx] = fmt(tok[:1] + "+" + tok[1:])
            continue
        stress_word = _disambiguate_homograph(tok, raw_tokens, idx, clause_bounds[idx], sent_bounds[idx])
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
        head = words[idx].replace("ё", "е")
        candidates = phrases_by_head.get(head)
        matched = False
        if candidates:
            for cs, pat_tokens, dst_phrase in candidates:
                # Old engine aliases like «Все' четыре» are not TTS punctuation.
                if head == "все" and "'" in dst_phrase:
                    continue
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
                end_pos = matches[idx + plen - 1].end()
                span = text[matches[idx].start():end_pos]
                if not eq:
                    # A second (provider/worker) pass must not split an
                    # already rendered phrase into shorter, different entries.
                    # Never overwrite non-matching author-supplied accents.
                    if "+" not in span and _ACUTE not in span:
                        continue
                    if not all(words[idx + k].replace("ё", "е") ==
                               pat_tokens[k].lower().replace("ё", "е") for k in range(plen)):
                        continue
                # Eligibility is per word: «всё» must not erase «зав+исит».
                # Legacy engine apostrophes are not speech punctuation.
                rendered = " ".join(fmt(p) for p in dst_phrase.replace("'", "").split(" "))
                # A legacy phrase alias can change stress/ё, but not silently
                # remove or shift an authored comma. The original gaps may
                # separate a response from a new clause («Нет, дела ...»),
                # in which case the alias's homograph reading is invalid.
                source_commas = tuple(text[matches[k].end():matches[k + 1].start()].count(",")
                                      for k in range(idx, idx + plen - 1))
                if any(source_commas):
                    rendered_tokens = list(_WORD_RE.finditer(rendered))
                    if len(rendered_tokens) != plen:
                        continue
                    target_commas = tuple(rendered[rendered_tokens[k].end():rendered_tokens[k+1].start()].count(",")
                                          for k in range(plen - 1))
                    if source_commas != target_commas:
                        continue
                if not eq:
                    if span != rendered and (cs or span.lower() != rendered.lower()):
                        continue
                    rendered = span
                elif ("ё" in rendered.lower() and "ё" not in span.lower()
                      and rendered.lower().replace("ё", "е") == span.lower()
                      and len(rendered.split()) == plen
                      and all(_WORD_RE.fullmatch(w) for w in rendered.split())):
                    # A spelling-only ё alias owns just those changed words.
                    # Let unchanged neighbours (e.g. «дело» in «в чём дело»)
                    # use the same local dictionary/optional pass as on replay.
                    for k, word in enumerate(rendered.split(), idx):
                        if "ё" in word.lower():
                            resolved[k] = _match_case(raw_tokens[k], word)
                            occupied.add(k)
                    idx += 1
                    matched = True
                    break
                phrase_spans[idx] = (end_pos, rendered)
                for k in range(idx, idx + plen):
                    occupied.add(k)
                idx += plen
                matched = True
                break
        if not matched:
            idx += 1

    # 3. Single-word lookup table check to see whether RUAccent is needed at all.
    single_dict_resolved: dict[int, str] = {}
    needs_ruaccent = False
    for idx, m in enumerate(matches):
        if idx in resolved or idx in occupied:
            continue
        tok = m.group(0)
        if "+" in tok or _ACUTE in tok or (m.start() > 0 and text[m.start() - 1] == "+"):
            continue
        # Shtorm supports explicit lexical stress; keep this small
        # product-only fallback out of stock Vox/Silero and preserve prior
        # contextual/dictionary phrase resolution and manual accents.
        if shtorm_product_terms:
            term = _SHTORM_PRODUCT_NAME_STRESS.get(tok) or _SHTORM_PRODUCT_WORD_STRESS.get(tok.lower())
            if term is not None:
                single_dict_resolved[idx] = _match_case(tok, fmt(term))
                continue
        if tok in cs_words:
            single_dict_resolved[idx] = fmt(cs_words[tok])
            continue
        repl = ci_words.get(tok.lower())
        if repl is not None:
            single_dict_resolved[idx] = _match_case(tok, fmt(repl))
            continue
        if tok.lower().replace("ё", "е") in _PROTECTED_TERMS:
            continue
        if restore_yo and (spelling := _unambiguous_yo(tok)):
            single_dict_resolved[idx] = spelling
            continue
        if _is_russian_polysyllable(tok):
            needs_ruaccent = True

    # 5. Optional RUAccent pass only on remaining unresolved polysyllabic Russian words.
    ru_map: dict[int, str] = {}
    if needs_ruaccent and use_ruaccent is not False:
        ru_map = _ruaccent_token_map(text, raw_tokens)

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
            out.append(fmt(tok))
        elif idx in single_dict_resolved:
            out.append(single_dict_resolved[idx])
        elif idx in ru_map and tok.lower().replace("ё", "е") not in _PROTECTED_TERMS and _is_russian_polysyllable(tok):
            out.append(_match_case(tok, fmt(ru_map[idx])))
        else:
            out.append(_sanitize_word_stress(tok))
        cursor = m.end()
        idx += 1
    out.append(text[cursor:])
    return "".join(out)
