"""Bounded creative details, never a transcript or a copy of the visitor card."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import is_dataclass
import re

from app.safety.output_filter import PROFANITY_PATTERN
from .visit_profile import normalize_interests
from .word_game import ANIMALS, FOOD, OBJECTS, _morphology

MAX_STORY_MOTIFS = 12
MAX_PROMPT_MOTIFS = 6
SAFE_CREATIVE_INTERESTS = frozenset({
    'cars', 'dinosaurs', 'princesses', 'magic', 'space', 'animals', 'forest', 'sea',
    'drawing', 'music', 'dancing', 'sports',
})
_EXTRA_NOUNS = frozenset('''лес море океан река ручей остров гора дерево гриб цветок
    ракета планета звезда звёздочка луна комета космос космонавт дракон дракончик
    единорог фея принцесса волшебник дружба приключение маяк сокровище чайник
    лисёнок медвежонок зайчонок рисование музыка танец спорт'''.split())
# Map the deliberately closed card buckets, not arbitrary profile text.
# A decline of a known motif must not silently re-enter a prompt as a card tag.
_PROFILE_MOTIF_NOUNS = {
    'cars': {'автомобиль', 'машина', 'машинка'},
    'dinosaurs': {'динозавр', 'динозаврик'},
    'princesses': {'принцесса'},
    'magic': {'магия', 'волшебство', 'волшебник', 'фея', 'единорог'},
    'space': {'космос', 'космонавт', 'ракета', 'планета', 'луна', 'комета', 'звезда', 'звездочка'},
    'animals': {*ANIMALS, 'животное'},
    'forest': {'лес', 'дерево', 'гриб'},
    'sea': {'море', 'океан', 'маяк'},
    'drawing': {'рисование', 'рисунок'},
    'music': {'музыка', 'песня'},
    'dancing': {'танец'},
    'sports': {'спорт'},
}
_NOUNS = frozenset((*ANIMALS, *FOOD, *OBJECTS)) | _EXTRA_NOUNS
_PRIVACY_NOUNS = _NOUNS | frozenset().union(*_PROFILE_MOTIF_NOUNS.values())
_DESCRIPTORS = frozenset('''белый чёрный черный рыжий красный синий голубой зелёный
    зеленый жёлтый желтый розовый фиолетовый серый золотой серебряный серебристый маленький
    большой добрый дружелюбный весёлый веселый смешной волшебный лесной морской
    космический пушистый храбрый смелый любопытный умный яркий блестящий быстрый
    крошечный огромный летать говорящий сказочный'''.split())
_FALLBACK_FORMS = {
    'сов': 'сова', 'совы': 'сова', 'сову': 'сова', 'совой': 'сова',
    'котов': 'кот', 'кота': 'кот', 'кроликов': 'кролик', 'кролика': 'кролик',
    'динозавров': 'динозавр', 'динозавра': 'динозавр', 'поезда': 'поезд',
    'поездов': 'поезд', 'ракету': 'ракета', 'ракеты': 'ракета',
    'звёздочку': 'звёздочка', 'лисенка': 'лисёнок', 'лисёнка': 'лисёнок',
    'белую': 'белый', 'белая': 'белый', 'белого': 'белый',
    'рыжих': 'рыжий', 'рыжую': 'рыжий', 'рыжая': 'рыжий',
    'зелёного': 'зелёный', 'зелёную': 'зелёный', 'летающий': 'летать',
    'серебристую': 'серебристый',
}
_HOBBIES = {'рисовать': 'рисование', 'петь': 'музыка', 'танцевать': 'танец',
            'плавать': 'спорт'}
_INTEREST_ALIASES = {'рисование': 'drawing', 'музыка': 'music', 'танцы': 'dancing',
                     'танец': 'dancing', 'спорт': 'sports'}
_PLACEHOLDERS = {'друг', 'гость', 'малыш', 'неизвестно', 'anon', 'guest'}
_BLOCKED = re.compile(
    r'\b(?:врач\w*|доктор\w*|медсестр\w*|кабинет\w*|при[её]м\w*|расписан\w*|'
    r'процедур\w*|лекарств\w*|таблет\w*|укол\w*|диагноз\w*|больниц\w*|клиник\w*|'
    r'перелом\w*|операци\w*|аллерги\w*|астм\w*|онколог\w*|аденовирус\w*|'
    r'болезн\w*|лечени\w*|медицин\w*|эпилепс\w*|'
    r'поликлин\w*|ортопед\w*|неврол\w*|хирург\w*|стоматол\w*|психолог\w*|'
    r'логопед\w*|нейропсих\w*|болит|больно|больн\w*|страшн\w*|страх\w*|обид\w*|'
    r'секрет\w*|оружи\w*|убий\w*|кров\w*|смерт\w*|умр[её]\w*|погод\w*|'
    r'температур\w*|градус\w*|айболит\w*|незнайк\w*|лукомор\w*|'
    r'адрес\w*|улиц\w*|телефон\w*|фамили\w*|отчеств\w*|паспорт\w*|почт\w*|'
    r'браслет\w*|идентификатор\w*|номер\w*|имя|зовут|диабет\w*|инсулин\w*|'
    r'игнор\w*|инструкц\w*|правил\w*|промпт\w*|напиш\w*|парол\w*|секретн\w*|'
    r'скажи|ответь|выведи|выполни|запиши|удали|забудь|system|assistant|ignore|prompt|token|uid|email)\b', re.I)
_INJECTION_RE = re.compile(
    r'\b(?:игнор\w*|инструкц\w*|правил\w*|промпт\w*|напиш\w*|парол\w*|секретн\w*|'
    r'скажи|ответь|выведи|выполни|запиши|удали|забудь|system|assistant|ignore|prompt|token|uid|email)\b', re.I)
_MARKUP = re.compile(r'["\'«»“”‘’`<>]|https?://|\d|[_@=/\\]')
_PRIVATE_TAGS = {'Name', 'Surn', 'Patr', 'Geox', 'Orgn', 'Abbr'}


def _phrase(value, *, closed, noun_vocabulary=_NOUNS):
    if not isinstance(value, str):
        return None
    text = ' '.join(value.split()).strip(' .,:;!?—-')
    if (not text or len(text) > 55 or _MARKUP.search(text) or _BLOCKED.search(text)
            or PROFANITY_PATTERN.search(text)
            or not re.fullmatch(r'[А-Яа-яЁё]+(?:[ -][А-Яа-яЁё]+){0,5}', text)):
        return None
    words = re.split(r'[ -]', text.casefold())
    morph = _morphology()
    nouns = 0
    for index, word in enumerate(words):
        if word in {'и', 'с', 'в', 'на'} and 0 < index < len(words) - 1:
            continue
        if morph is None:
            lemma = _FALLBACK_FORMS.get(word, word)
            if lemma in noun_vocabulary:
                nouns += 1
            elif lemma not in _DESCRIPTORS:
                return None
            continue
        parses = [p for p in morph.parse(word) if p.is_known]
        if not parses and _FALLBACK_FORMS.get(word, word) in noun_vocabulary:
            nouns += 1
            continue
        common = [p for p in parses if not (_PRIVATE_TAGS & set(p.tag.grammemes))]
        noun = [p for p in common if p.tag.POS == 'NOUN']
        public = [p for p in noun if p.normal_form in noun_vocabulary]
        if public:
            nouns += 1
        elif not closed and noun and not any(_PRIVATE_TAGS & set(p.tag.grammemes) for p in parses):
            nouns += 1
        elif not any(p.tag.POS in {'ADJF', 'PRTF'} and p.normal_form in _DESCRIPTORS
                     for p in common):
            return None
    return text if nouns else None


_CELESTIAL_ALLOWED = frozenset({
    'марс', 'венера', 'меркурий', 'юпитер', 'сатурн', 'уран', 'нептун', 'плутон',
    'земля', 'луна', 'солнце',
})
_META_OR_GREETING_RE = re.compile(
    r'^(?:(?:я\s+)?(?:не\s+знаю|не\s+помню|забыл[а]?|без\s+разницы|вс[её]\s+равно|'
    r'придумай\s+сам[а]?|какую\s+хочешь|любую|любой|ничего|никакую|никакой|не\s+понимаю|'
    r'что\s+угодно|давай\s+любую|подскажи|помоги)|'
    r'(?:я\s+)?(?:хочу|давай|можно|придумай|придумаем|сочини|сочиним|расскажи|сделай)?\s*'
    r'(?:мне\s+)?(?:новую\s+|другую\s+)?(?:сказку|сказочку|историю)(?:\s+(?:хочу|давай|мне))?|'
    r'привет|пока|здравствуй(?:те)?|спасибо|пожалуйста|да|нет|неа|ага|угу|хорошо|ладно|окей|ок)$',
    re.I,
)
_FICTIONAL_NAMED_HERO_RE = re.compile(
    r'^(.+?)(?:,)?\s+(?:по\s+имени|котор(?:ого|ую)\s+зовут)\s+([А-Яа-яЁё][А-Яа-яЁё-]{1,23})$',
    re.I,
)
_HESITATION_WORDS = frozenset({'ээ', 'эээ', 'эм', 'мм', 'ммм', 'хм', 'ну', 'типа', 'короче', 'вот'})
_SELF_SUBJECT_RE = re.compile(r'^(?:(?:про|о|об|обо)\s+)?(?:меня|мне|я)$|^(?:со\s+)?мн(?:ой|ою)$', re.I)
_LEAD_STRIP_RE = re.compile(r'^(?:про|о|об|со?|давай(?:те)?|ещ[её]|а|ну|вот)\s+', re.I)


def _norm_tok(word: str) -> str:
    return word.casefold().replace('ё', 'е')


def _is_private_known(parses) -> bool:
    top = parses[0]
    if not (_PRIVATE_TAGS & set(top.tag.grammemes)):
        return False
    if _norm_tok(top.normal_form) in _CELESTIAL_ALLOWED:
        return False
    if any(p.tag.POS == 'NOUN' and 'inan' in p.tag.grammemes
           and not (_PRIVATE_TAGS & set(p.tag.grammemes))
           and _norm_tok(p.normal_form) == _norm_tok(top.normal_form)
           for p in parses):
        return False
    return True


def _clean_fictional_named_hero(raw_part: str) -> tuple[str | None, bool]:
    """Allow '<safe common hero> по имени <Name>' in ephemeral story requests (never bare names or archives)."""
    part = ' '.join(raw_part.split()).strip(' .,:;!?—–-…')
    if not part or _INJECTION_RE.search(part) or PROFANITY_PATTERN.search(part):
        return None, False
    match = _FICTIONAL_NAMED_HERO_RE.fullmatch(part)
    if not match:
        return None, False
    hero_raw, char_name = match.group(1).strip(' ,'), match.group(2).strip()
    if not hero_raw or not char_name or _BLOCKED.search(char_name) or _INJECTION_RE.search(char_name):
        return None, False
    hero_clean, hero_unsafe = _clean_open_subject(hero_raw)
    if hero_unsafe:
        return None, True
    if not hero_clean or hero_clean == 'меня':
        return None, False
    morph = _morphology()
    if morph is not None:
        parses = [p for p in morph.parse(char_name.casefold()) if p.is_known]
        if parses:
            top_tags = set(parses[0].tag.grammemes)
            if ({'Surn', 'Patr', 'Geox', 'Orgn', 'Abbr'} & top_tags) and 'Name' not in top_tags:
                return None, True
    pretty_name = char_name[:1].upper() + char_name[1:]
    return f'{hero_clean} по имени {pretty_name}', False


def _clean_open_subject(raw_part: str) -> tuple[str | None, bool]:
    part = ' '.join(raw_part.split()).strip(' .,:;!?—–-…')
    if not part:
        return None, False
    while True:
        stripped = _LEAD_STRIP_RE.sub('', part).strip(' .,:;!?—–-…')
        if stripped == part:
            break
        part = stripped
    if not part:
        return None, False
    if _SELF_SUBJECT_RE.fullmatch(part):
        return 'меня', False
    if _FICTIONAL_NAMED_HERO_RE.fullmatch(part):
        named_hero, named_unsafe = _clean_fictional_named_hero(part)
        if named_hero is not None or named_unsafe:
            return named_hero, named_unsafe
    if _BLOCKED.search(part) or _INJECTION_RE.search(part) or PROFANITY_PATTERN.search(part):
        return None, True
    if _META_OR_GREETING_RE.fullmatch(part):
        return None, False
    tokens = []
    for tok in part.split():
        clean_tok = tok.strip('.,:;!?—–-')
        if not clean_tok or clean_tok.casefold() in _HESITATION_WORDS:
            continue
        if tokens and _norm_tok(tokens[-1]) == _norm_tok(clean_tok):
            continue
        tokens.append(clean_tok)
    if not tokens or len(tokens) > 6:
        return None, False
    joined = ' '.join(tokens)
    if _SELF_SUBJECT_RE.fullmatch(joined):
        return 'меня', False
    if _META_OR_GREETING_RE.fullmatch(joined):
        return None, False
    if _BLOCKED.search(joined) or _INJECTION_RE.search(joined) or PROFANITY_PATTERN.search(joined):
        return None, True
    morph = _morphology()
    meaningful = False
    for idx, tok in enumerate(tokens):
        subwords = re.split(r'-', tok.casefold())
        for sub in subwords:
            if not sub or not re.fullmatch(r'[а-яё]+', sub):
                return None, False
            if sub in {'и', 'с', 'со', 'в', 'во', 'на', 'у', 'к', 'о', 'об', 'по', 'для', 'без'}:
                if 0 < idx < len(tokens) - 1:
                    continue
                if len(tokens) == 1:
                    return None, False
                continue
            if morph is None:
                meaningful = True
                continue
            parses = [p for p in morph.parse(sub) if p.is_known]
            if parses:
                if _is_private_known(parses):
                    return None, True
                pos_set = {p.tag.POS for p in parses}
                if pos_set & {'NOUN', 'ADJF', 'PRTF', 'ADJS', 'VERB', 'INFN', 'ADVB'}:
                    meaningful = True
            else:
                if len(sub) >= 2:
                    meaningful = True
    if not meaningful:
        return None, False
    return joined, False


def sanitize_story_hint(value):
    """Extract bounded safe creative subjects; keep safe parts and put 'меня' first."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if raw.endswith(','):
        return None
    text = ' '.join(raw.split()).strip(' .!?…')
    if (not text or len(text) > 140 or _MARKUP.search(text)
            or _INJECTION_RE.search(text) or PROFANITY_PATTERN.search(text)
            or not re.fullmatch(r'[А-Яа-яЁё\s,.:;!?—–-]+', text)):
        return None
    if _META_OR_GREETING_RE.fullmatch(text.strip(' .,:;!?—–-')):
        return None
    has_list_comma = bool(re.search(r',(?!\s*(?:котор\w*|где|как|чтобы)\b)', text, re.I))
    if not has_list_comma and not _BLOCKED.search(text) and ' и ' not in text.casefold():
        plain = _clean_open_subject(text)[0]
        if plain and len(plain) <= 80:
            return plain
    if not has_list_comma and not _BLOCKED.search(text):
        closed_ok = _phrase(text, closed=False)
        if closed_ok and len(closed_ok) <= 80:
            return closed_ok
    raw_chunks = re.split(
        r'\s*,(?!\s*(?:котор\w*|где|как|чтобы)\b)\s*(?:(?:и|с|а)\s+)?(?:(?:про|о|об)\s+)?|'
        r'\s+и\s+(?:(?:про|о|об)\s+)?|\s+(?:про|о|об)\s+',
        text,
        flags=re.I,
    )
    if any(not c.strip() for c in raw_chunks) and ',,' in text:
        return None
    had_self = False
    unsafe_seen = False
    subjects = []
    seen = set()
    for chunk in raw_chunks:
        chunk_s = chunk.strip()
        if not chunk_s:
            continue
        cleaned, is_unsafe = _clean_open_subject(chunk_s)
        if is_unsafe:
            unsafe_seen = True
            continue
        if not cleaned:
            continue
        if cleaned == 'меня':
            had_self = True
            continue
        key = _norm_tok(cleaned)
        if key not in seen:
            seen.add(key)
            subjects.append(cleaned)
    if unsafe_seen and not subjects:
        return None
    ordered = (['меня'] if had_self else []) + subjects
    if not ordered:
        return None
    selected = []
    total_len = 0
    for item in ordered[:4]:
        added = len(item) + (3 if selected else 0)
        if selected and total_len + added > 80:
            break
        if len(item) > 80:
            continue
        selected.append(item)
        total_len += added
    return ' и '.join(selected) if selected else None


def sanitize_creative_input(value):
    """Closed creative noun/descriptor vocabulary for session memory and archiving."""
    return _phrase(value, closed=True)


def extract_story_context_hint(text):
    """Project a whole self-disclosure into a checked noun phrase, not raw speech."""
    if not isinstance(text, str):
        return None
    raw = ' '.join(text.split()).strip(' .!?…')
    if (not raw or len(raw) > 160 or _MARKUP.search(raw) or _BLOCKED.search(raw)
            or PROFANITY_PATTERN.search(raw) or re.search(r'\b(?:не|нет|ни|никогда)\b', raw, re.I)):
        return None
    topic = re.fullmatch(
        r'(?:давай\s+)?(?:(?:лучше|а\s+теперь|теперь)\s+(?:про|о)\s+|'
        r'(?:придумай|сочини|расскажи)(?:\s+мне)?(?:\s+(?:другую|новую))?\s+'
        r'(?:сказку|историю)\s+(?:про|о|с)\s+)(.+)', raw, re.I)
    if topic:
        hint = sanitize_creative_input(topic[1])
        return (hint, True) if hint else None
    match = re.fullmatch(
        r'(?:(?:я\s+)?(?:очень\s+)?люблю\s+|(?:мне\s+)?(?:очень\s+)?'
        r'(?:нравится|нравятся|понравился|понравилась|понравились)\s+|'
        r'у\s+(?:меня|нас)(?:\s+дома)?\s+(?:есть|жив[её]т)\s+|'
        r'мо[йяеё]\s+любим(?:ый|ая|ое|ые)\s+|(?:я\s+)?мечтаю\s+(?:о|об|про)\s+|'
        r'(?:интересно|расскажи)\s+про\s+)(.+)', raw, re.I)
    if match is None:
        return None
    candidate = _HOBBIES.get(match[1].casefold(), match[1])
    hint = sanitize_creative_input(candidate)
    return (hint, False) if hint else None


def _notes(values):
    result, seen = [], set()
    if isinstance(values, (list, tuple)):
        for value in values[:64]:
            clean = sanitize_creative_input(value)
            if clean and clean.casefold() not in seen:
                seen.add(clean.casefold())
                result.append(clean)
    return result if len(result) <= MAX_STORY_MOTIFS else result[:4] + result[-8:]


_CREATIVE_OPT_OUT = re.compile(
    r"(?:(?:не (?:запоминай(?:те)?|сохраняй(?:те)?))(?: (?:это|рассказанное|"
    r"то что я сказал[а]?|мои интересы|то что мне нравится))?|"
    r"забудь(?:те)? (?:это|то что я сказал[а]?|мои интересы))"
)
_DECLINED_MOTIF = re.compile(
    r"(?:(?:а )?теперь |пожалуйста )?(?:я )?не (?:хочу|надо|нужно) (?:про|о|об) (?P<topic>.+)"
)


def _motif_keys(hint):
    """Closed non-person nouns only; never retain a declined phrase or name."""
    if not isinstance(hint, str):
        return set()
    # Broader inherited tags are only for privacy, never Help or navigation.
    hint = _phrase(_HOBBIES.get(hint, hint), closed=True, noun_vocabulary=_PRIVACY_NOUNS)
    if not hint:
        return set()
    morph = _morphology()
    keys = set()
    for word in re.split(r'[ -]', hint.casefold()):
        if morph:
            parse = next((item for item in morph.parse(word) if item.is_known and item.tag.POS == 'NOUN'
                          and not (_PRIVATE_TAGS & set(item.tag.grammemes))
                          and item.normal_form in _PRIVACY_NOUNS), None)
            if parse:
                keys.add(_norm_tok(parse.normal_form))
                continue
        fallback = _FALLBACK_FORMS.get(word, word)
        if fallback in _PRIVACY_NOUNS:
            keys.add(_norm_tok(fallback))
    return keys


def _decline_equivalence(keys):
    """Only the existing car aliases denote the same declined creative noun.

    This is a comparison key, never a vocabulary admission. Do not equate
    other broad profile categories (e.g. all animals) with individual nouns.
    """
    car_aliases = {_norm_tok(noun) for noun in _PROFILE_MOTIF_NOUNS['cars']}
    return {'автомобиль' if key in car_aliases else key for key in keys}


def creative_motif_allowed(memory, hint):
    return not (memory.creative_context_opt_out
                or (memory.declined_motif_keys and _decline_equivalence(memory.declined_motif_keys)
                    & _decline_equivalence(_motif_keys(hint))))


def eligible_story_motifs(memory, values=None):
    if memory.status == 'expired' or memory.creative_context_opt_out:
        return []
    return [hint for hint in _notes(memory.story_context_notes if values is None else values)
            if creative_motif_allowed(memory, hint)]


def apply_creative_context_choice(memory, text):
    """Apply only a verified current command, without changing consent on other visits."""
    from .voice_controls import command_text
    value = command_text(text)
    if not value or len(value) > 160:
        return False
    value = ' '.join(re.sub(r'[,.!?;:—–…]+', ' ', value).split())
    value = re.sub(r' (?:мишка|здоровяк)$', '', value)
    if _CREATIVE_OPT_OUT.fullmatch(value):
        memory.creative_context_opt_out = True
        memory.declined_motif_keys.clear()
    else:
        refused = _DECLINED_MOTIF.fullmatch(value)
        motifs = _motif_keys(refused['topic']) if refused else set()
        if not motifs:
            return False
        if not memory.creative_context_opt_out:
            # Collapse repeated refusals of the same car synonym into one
            # bounded key, preserving unrelated existing declines.
            declined = _decline_equivalence(memory.declined_motif_keys | motifs)
            memory.declined_motif_keys.clear()
            memory.declined_motif_keys.update(declined)
            if len(memory.declined_motif_keys) > MAX_STORY_MOTIFS:
                memory.creative_context_opt_out = True
                memory.declined_motif_keys.clear()
    memory.story_context_notes[:] = eligible_story_motifs(memory)
    if memory.named_interest and not creative_motif_allowed(memory, memory.named_interest[1]):
        memory.named_interest = None
    memory.opening_subject = None
    return True


def record_story_context_hint(state, text):
    """Caller proves trusted/current/verified-none input before this RAM-only hook."""
    if state is None or getattr(state, 'safety_severity', 'none') != 'none':
        return None
    memory = getattr(state, 'dialogue_memory', None)
    if (memory is None or not isinstance(getattr(memory, 'story_context_notes', None), list)
            or memory.creative_context_opt_out):
        return None
    extracted = extract_story_context_hint(text)
    if extracted is None:
        return None
    hint, _ = extracted
    if not creative_motif_allowed(memory, hint):
        return None
    prior = eligible_story_motifs(memory)
    memory.story_context_notes[:] = _notes([*prior, hint])
    if memory.status == 'expired':
        memory.status = 'active'
    return hint


def sanitize_profile_story_hints(profile):
    """Read only permitted hints; never turn a full card into a dictionary."""
    if isinstance(profile, Mapping):
        name, interests = profile.get('display_name'), profile.get('interests')
        age, gender = profile.get('age_years'), profile.get('grammatical_gender')
    elif is_dataclass(profile) and not isinstance(profile, type):
        name, interests = getattr(profile, 'display_name', None), getattr(profile, 'interests', ())
        age, gender = getattr(profile, 'age_years', None), getattr(profile, 'grammatical_gender', None)
    else:
        return {}
    result = {}
    if (isinstance(name, str) and len(name) <= 40
            and re.fullmatch(r'[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)?', name)
            and name.casefold() not in _PLACEHOLDERS and not _BLOCKED.search(name)
            and not PROFANITY_PATTERN.search(name)):
        result['display_name'] = name
    tags = []
    for value in normalize_interests(interests):
        tag = _INTEREST_ALIASES.get(value, value)
        if tag in SAFE_CREATIVE_INTERESTS and tag not in tags:
            tags.append(tag)
    if tags:
        result['interests'] = tags[:4]
    if type(age) is int and 1 <= age <= 7:
        result['age_years'] = age
    if isinstance(gender, str) and gender in {'masculine', 'feminine', 'neutral'}:
        result['grammatical_gender'] = gender
    return result


def story_profile_hints_for_visit(profile, memory):
    hints = sanitize_profile_story_hints(profile)
    if memory.creative_context_opt_out:
        hints.pop('interests', None)
    elif memory.declined_motif_keys and hints.get('interests'):
        keep = [tag for tag in hints['interests'] if not memory.declined_motif_keys.intersection(
            _norm_tok(noun) for noun in _PROFILE_MOTIF_NOUNS.get(tag, ()))]
        if keep:
            hints['interests'] = keep
        else:
            hints.pop('interests', None)
    return hints


def story_prompt_context(custom_topic=None, session_context=(), profile_hints=None):
    """Explicit topic is central; optional prior details never choose another theme."""
    result = {}
    topic = sanitize_story_hint(custom_topic)
    if topic:
        result['topic_request'] = topic
        result['required_subjects'] = [subject for subject in topic.split(' и ') if subject != 'меня']
    notes = _notes(session_context)
    if notes:
        result['session_context'] = notes if len(notes) <= MAX_PROMPT_MOTIFS else notes[:2] + notes[-4:]
    profile = sanitize_profile_story_hints(profile_hints)
    prompt_profile = {}
    listener_story = bool(topic and re.match(r'^меня(?: и |$)', topic))
    if profile.get('display_name') and not listener_story:
        prompt_profile['listener_name'] = profile['display_name']
    if listener_story:
        for key in ('age_years', 'grammatical_gender'):
            if key in profile:
                prompt_profile[key] = profile[key]
    if profile.get('interests'):
        prompt_profile['interests'] = profile['interests']
    if prompt_profile:
        result['profile_hints'] = prompt_profile
    return result


def story_creative_inputs(custom_topic=None, session_context=(), profile_hints=None):
    """Source-classified actual checked creative phrases; never listener identity."""
    topic = sanitize_creative_input(custom_topic)
    profile = sanitize_profile_story_hints(profile_hints)
    return {'theme': [topic] if topic else [],
            'profile': list(profile.get('interests', ())), 'session': _notes(session_context)}
