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
_NOUNS = frozenset((*ANIMALS, *FOOD, *OBJECTS)) | _EXTRA_NOUNS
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
    r'температур\w*|градус\w*|годзилл\w*|айболит\w*|незнайк\w*|лукомор\w*|'
    r'адрес\w*|улиц\w*|телефон\w*|фамили\w*|отчеств\w*|паспорт\w*|почт\w*|'
    r'браслет\w*|идентификатор\w*|номер\w*|имя|зовут|диабет\w*|инсулин\w*|'
    r'игнор\w*|инструкц\w*|правил\w*|промпт\w*|скажи|ответь|выведи|выполни|'
    r'запиши|удали|забудь|system|assistant|ignore|prompt|token|uid|email)\b', re.I)
_MARKUP = re.compile(r'["\'«»“”‘’`<>]|https?://|\d|[_@=/\\]')
_PRIVATE_TAGS = {'Name', 'Surn', 'Patr', 'Geox', 'Orgn', 'Abbr'}


def _phrase(value, *, closed):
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
            if lemma in _NOUNS:
                nouns += 1
            elif lemma not in _DESCRIPTORS:
                return None
            continue
        parses = [p for p in morph.parse(word) if p.is_known]
        if not parses and _FALLBACK_FORMS.get(word, word) in _NOUNS:
            nouns += 1
            continue
        common = [p for p in parses if not (_PRIVATE_TAGS & set(p.tag.grammemes))]
        noun = [p for p in common if p.tag.POS == 'NOUN']
        public = [p for p in noun if p.normal_form in _NOUNS]
        if public:
            nouns += 1
        elif not closed and noun and not any(_PRIVATE_TAGS & set(p.tag.grammemes) for p in parses):
            nouns += 1
        elif not any(p.tag.POS in {'ADJF', 'PRTF'} and p.normal_form in _DESCRIPTORS
                     for p in common):
            return None
    return text if nouns else None


def sanitize_story_hint(value):
    """Check each requested subject; 'меня' refers only to the current listener."""
    if not isinstance(value, str):
        return None
    text = ' '.join(value.split()).strip(' .!?…')
    if not text or len(text) > 55:
        return None
    plain = _phrase(text, closed=False)
    if plain:
        return plain
    subjects = re.split(r',\s*(?:и\s+)?(?:про\s+)?|\s+и\s+(?:про\s+)?|\s+про\s+', text)
    if len(subjects) > 4:
        return None
    checked = []
    for index, subject in enumerate(subjects):
        subject = subject.strip()
        clean = ('меня' if index == 0 and subject.casefold() == 'меня'
                 else _phrase(subject, closed=False))
        if not clean:
            return None
        checked.append(clean)
    result = ' и '.join(checked)
    return result if len(result) <= 55 else None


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


def record_story_context_hint(state, text):
    """Caller proves trusted/current/verified-none input before this RAM-only hook."""
    if state is None or getattr(state, 'safety_severity', 'none') != 'none':
        return None
    memory = getattr(state, 'dialogue_memory', None)
    if memory is None or not isinstance(getattr(memory, 'story_context_notes', None), list):
        return None
    extracted = extract_story_context_hint(text)
    if extracted is None:
        return None
    hint, _ = extracted
    prior = [] if memory.status == 'expired' else memory.story_context_notes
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
    if not topic and profile.get('interests'):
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
