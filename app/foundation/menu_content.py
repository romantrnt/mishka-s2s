"""Immutable chooser pages shared by routing, lights, narration and operator UI.

Only verified catalogue entries become choices. This module never invokes TTS,
changes session state, or treats a model's claims as a capability declaration.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterable, Mapping

from .age_policy import policy_for_band
from .clinic_content import MENU_BACK_GUIDE

_BAND_ALIASES = {"4-5": "3-5", "6-7": "5-7"}
_BUTTON_WORDS = {1: "один", 2: "два", 3: "три", 4: "четыре", 5: "пять"}
_SCENES = frozenset({"fixed_story_menu", "game_menu", "personal_story_theme", "schedule_weather", "support_menu"})
# Exact existing canonical theme IDs, not a new generated-content whitelist.
STORY_THEME_ITEMS = (
    ("dinosaurs", "Динозавры"),
    ("космос", "Космос"),
    ("лес", "Лес"),
    ("дружелюбные машины", "Дружелюбные машины"),
    ("море", "Море"),
)

STORY_TITLES = {
    'fixed_aibolit_v1': ('Айболит', (
        'айболит', 'айболита', 'айболитик', 'айболитика', 'айболите',
        'доктор айболит', 'доктора айболита', 'про айболита', 'о докторе айболите',
    )),
    'fixed_squirrel_v1': ('Как бельчонок страх преодолел', (
        'бельчонок', 'бельчонка', 'бельчонке', 'про бельчонка', 'о бельчонке',
        'белочка', 'белочку', 'про белочку', 'про белку', 'о белке', 'как бельчонок страх преодолел',
    )),
    'fixed_lukomorye_v1': ('У Лукоморья дуб зелёный', (
        'лукоморье', 'лукоморья', 'лукоморью', 'у лукоморья', 'у лукоморья дуб', 'дуб зеленый',
    )),
    'fixed_soft_paws_star_v1': ('Кролик Мягкие Лапки и Звезда', (
        'кролик мягкие лапки', 'кролика мягкие лапки', 'мягкие лапки', 'мягкие лапки и звезда',
        'мягкие лапки и звезду', 'мягкие лапочки', 'про кролика', 'кролик', 'кролика', 'кролике',
    )),
    'fixed_neznayka_v1': ('Телефон', ('телефон', 'сказка телефон', 'про телефон')),
}
GAME_ALIASES = {
    'free_lights': (
        'живой свет', 'живые огоньки', 'свободный свет', 'огоньки', 'огонечки', 'огонек',
        'игра с огоньками', 'игру с огоньками', 'в игру с огоньками', 'цветные огоньки',
        'игра со светом', 'игру со светом', 'в игру со светом',
    ),
    'quiz': ('вопросы мишки', 'вопросики', 'квиз', 'квизы', 'квизик', 'викторина', 'викторину', 'викторинку'),
    'repeat_pattern': ('повтори огоньки', 'повторять огоньки', 'повторение огоньков', 'повторялка', 'повтори свет', 'повтори за мной'),
    'odd_one_out': ('выбери лишнее', 'найди лишнее', 'лишнее', 'лишний', 'найди лишний', 'четвертый лишний', 'что лишнее'),
    'word_game': ('игра в слова', 'игру в слова', 'в слова', 'слова', 'словечки',
                  'игра в слово', 'игру в слово', 'в слово', 'в игру в слова', 'в игру в слово'),
}
STORY_THEME_ALIASES = {
    'dinosaurs': ('динозавры', 'динозавр', 'динозавров', 'динозаврик', 'динозаврики', 'динозавриков', 'про динозавров'),
    'космос': ('космос', 'космосе', 'про космос', 'звезды', 'звездочки', 'планеты', 'ракета', 'ракеты'),
    'лес': ('лес', 'лесу', 'про лес', 'лесная', 'лесную', 'лесок'),
    'дружелюбные машины': ('дружелюбные машины', 'машины', 'машинки', 'про машины', 'про машинки', 'автомобили', 'тачки'),
    'море': ('море', 'о море', 'про море', 'океан', 'морская', 'рыбки'),
}

_CHANGE_OF_MIND_VERB = (
    r"(?:лучше\s+)?(?:включ\w*|откро\w*|запуст\w*|постав\w*|расскаж\w*|почита\w*|"
    r"поигра\w*|сыгра\w*|послуша\w*|хочу|давай)"
)
_EXPLICIT_CONTRAST_RE = re.compile(
    r"^(?:(?:мишка|здоровяк)[,\s]+)?(?:(?:давай(?:те)?|хочу)\s+)?не\b[^,;.!?]{1,50}[,;]\s*(?:а|но|зато)\s+(.+)$"
)


def strip_self_correction(text: str) -> str:
    """Remove the rejected prior option in explicit change-of-mind phrasing."""
    raw = str(text or "")
    # Handle "Хочу играть… нет, лучше сказку" / "Игры, ой нет, сказки" -> keep post-correction tail.
    m = re.search(
        r"(?:^|[,.;…—–-]+|\s+)(?:ой,?\s+нет|хотя\s+нет|а\s+нет|нет(?:[,\s]+(?:давай(?:те)?|хочу|включи|открой|покажи))?)[,.;…:\s—–-]+(.+)$",
        raw,
        flags=re.I,
    )
    if m and m.group(1).strip():
        raw = m.group(1).strip()
    value = re.sub(
        rf"\bпередумал[аи]?[,\s]+(?={_CHANGE_OF_MIND_VERB}\b)",
        "",
        raw,
        flags=re.I,
    )
    value = re.sub(
        rf"\bвместо\s+\S+(?:\s+в\s+\S+)?(?=\s+{_CHANGE_OF_MIND_VERB}\b)",
        "",
        value,
        flags=re.I,
    )
    value = re.sub(r"\bвместо\s+(?:игр[ыу]?\s+в\s+\S+|\S+)", "", value, flags=re.I)
    return re.sub(r"\s+", " ", value).strip()


_ALTERNATIVE = re.compile(r'\b(?:или|либо)\b', re.I)


def has_alternative(value: str) -> bool:
    """After any explicit correction, choices still joined by 'or' are not consent."""
    return bool(_ALTERNATIVE.search(value))


_NEGATIVE_OR_OPINION = re.compile(
    r'\b(?:не|нет|ничего|или|либо|вместо|наверное|может|передумал|передумала|'
    r'нравится|нравятся|понравил\w*|видел\w*|смотрел\w*|читал\w*|любил\w*|люблю|'
    r'что\s+такое|кто\s+такой|зачем|почему|как\s+устроен\w*|вчера|раньше|давно)\b'
)
_QUERY_WRAPPER_RE = re.compile(
    r'^(?:(?:мишка|здоровяк|пожалуйста|ну|а|да|давай|давайте|можно|мне|нам|бы|'
    r'я|мы|хочу|хотим|хочется|хотелось|хотел|хотела|хотели|лучше|теперь|'
    r'сыграем|поиграем|поиграть|сыграть|играть|послушаем|послушаю|послушать|слушать|'
    r'включи|включим|включить|поставь|поставим|поставить|запусти|запустим|запустить|'
    r'открой|откроем|открыть|расскажи|расскажем|рассказать|почитай|почитаем|почитать|'
    r'выбери|выберем|выбрать|покажи|покажем|показать|попробуем|попробовать|предложи|'
    r'про|о|об|в|во|на|к|по|тему|тема|'
    r'сказку|сказка|сказки|сказке|историю|история|истории|игру|игра|игры|игре|вариант)\b\s*)+'
)
_QUERY_TAIL_RE = re.compile(r'(?:\s*,?\s*\b(?:пожалуйста|спасибо|можно|давай|скорее)\b)+$')
_GENERIC_STOP_TOKENS = frozenset({
    'в', 'во', 'и', 'на', 'о', 'об', 'от', 'по', 'про', 'с', 'со', 'у', 'к',
    'игра', 'игру', 'игры', 'игре', 'сказка', 'сказку', 'сказки', 'сказке',
    'история', 'историю', 'истории', 'тема', 'тему', 'вариант', 'как', 'что',
    'мишка', 'здоровяк', 'доктор', 'доктора', 'докторе', 'пожалуйста',
})
_AMBIGUOUS_DIALOGUE_TOKENS = frozenset({'белка', 'белку', 'белке', 'белкой', 'белки', 'телефон', 'телефона', 'телефону', 'телефоном', 'звезда', 'звезду'})
_STORY_PLAY_CUE_RE = re.compile(r'\b(?:сказк\w*|истор\w*|послуш\w*|слуша\w*|расскаж\w*|почита\w*|включ\w*|постав\w*|запуст\w*)\b')
_EXPLICIT_STORY_NOUN_RE = re.compile(r'\b(?:сказк\w*|истор\w*|послуш\w*|расскаж\w*|почита\w*)\b')

_CHOICE_ASIDE = re.compile(
    r'^(?:(?:мишка|здоровяк|пожалуйста)[, ]+)*(?:я )?(?:хочу |давай )?'
    r'(?:включи|послушать|послушаем|поставь|расскажи|почитай|открой|запусти|'
    r'поиграем|сыграем|поиграть|можно|хочу)(?: мне| нам)?'
    r'(?P<aside>(?:,\s*|\s+)(?:пожалуйста|э{2,4}|эм+)(?:,\s*|\s+))(?=[а-яё«"])',
    re.I)


def mask_choice_aside(text: str, scene: str) -> str:
    """Keep offsets into the original request, including its literal evidence."""
    match = _CHOICE_ASIDE.match(text)
    if not match:
        return text
    start, end = match.span('aside')
    if _NEGATIVE_OR_OPINION.search(text[end:].casefold().replace('ё', 'е')):
        return text
    masked = text[:start] + ' ' * (end - start) + text[end:]
    # Never join the first half of a longer statement before clause splitting.
    return masked if _EXACT_CHOICES[scene].fullmatch(_choice_text(masked)) else text


def _choice_text(text):
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split()).strip(' .!?…,«»"')
    return value


_SLOT_WORDS = {
    word: number for number, words in enumerate((
        'один одна первый первая первую первое', 'два две второй вторая вторую второе',
        'три третий третья третью третье', 'четыре четвертый четвертая четвертую четвертое',
        'пять пятый пятая пятую пятое', 'шесть шестой шестая шестую шестое',
        'семь седьмой седьмая седьмую седьмое',
    ), 1) for word in words.split()
}
_CHOICE_PREFIX = (
    r'(?:(?:мишка|здоровяк|пожалуйста)[, ]+)*'
    r'(?:(?:я )?(?:хочу|бы хотел[а]?|хотел[а]? бы|хотелось бы) )?'
    r'(?:можно (?:мне )?)?'
    r'(?:(?:лучше|теперь) )?'
    r'(?:(?:послушать|послушаем|слушать|включи|включим|включить|поставь|поставим|'
    r'расскажи|расскажем|почитай|почитаем|запусти|запустим|открой|откроем|'
    r'покажи|покажем|выбери|выберем|выбрать|попробуем|давай(?:те)?'
    r'(?: (?:сыграем|поиграем|послушаем|включим|поставим|запустим|откроем|расскажем|почитаем|покажем|выберем|попробуем))?|'
    r'сыграем|поиграем|поиграть) )?'
    r'(?:мне |нам )?'
    r'(?:(?:в |про |о |об )?(?:сказку |историю |игру ))?'
)


def _exact_choices(aliases):
    alternatives = '|'.join(re.escape(_choice_text(alias)) for alias in aliases)
    return re.compile(_CHOICE_PREFIX + r'[«"]?(?:' + alternatives + r')[»"]?(?:,? пожалуйста)?')


_EXACT_CHOICES = {
    'fixed_story_menu': _exact_choices(alias for title, names in STORY_TITLES.values()
                                       for alias in (title, *names)),
    'game_menu': _exact_choices(alias for names in GAME_ALIASES.values() for alias in names),
}


def direct_activity_command(value: str) -> bool:
    """Only a complete command can coexist with a distinct personal plea."""
    if not re.match(r'(?:включи|поставь|запусти|почитай|открой|хочу послушать|хочу поиграть)\b', value):
        return False
    return any(pattern.fullmatch(_choice_text(mask_choice_aside(value, scene)))
               for scene, pattern in _EXACT_CHOICES.items())


def _edit_distance_within(a: str, b: str, limit: int) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        min_row = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            # Adjacent transposition counts as 1 edit for ASR slips.
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                val = min(val, prev_prev[j - 2] + 1)
            curr.append(val)
            if val < min_row:
                min_row = val
        if min_row > limit:
            return False
        prev_prev, prev = prev, curr
    return prev[-1] <= limit


def _rus_stem(token: str) -> str:
    value = token.casefold().replace('ё', 'е')
    for suffix in (
        'очками', 'ечками', 'онька', 'енька', 'очек', 'ечек', 'онок', 'енок',
        'енка', 'онка', 'енке', 'онке', 'очку', 'ечку', 'очка', 'ечка', 'очки', 'ечки',
        'чика', 'чику', 'чик', 'ика', 'ику', 'ике', 'ик', 'ями', 'ами', 'ого', 'его',
        'ому', 'ему', 'ой', 'ей', 'ем', 'ом', 'ым', 'им', 'ую', 'юю', 'ия', 'ие',
        'ья', 'ье', 'ию', 'ов', 'ев', 'ам', 'ям', 'ах', 'ях', 'а', 'у', 'ю', 'е', 'и', 'ы', 'я',
    ):
        if len(value) - len(suffix) >= 3 and value.endswith(suffix):
            return value[:-len(suffix)]
    return value


def _content_tokens(text: str) -> list[str]:
    words = re.findall(r'[a-zа-яё0-9]+', _choice_text(text).replace('ё', 'е'))
    return [w for w in words if w not in _GENERIC_STOP_TOKENS]


def _token_matches(query_tok: str, alias_tok: str) -> bool:
    q = query_tok.replace('ё', 'е')
    a = alias_tok.replace('ё', 'е')
    if q == a:
        return True
    sq, sa = _rus_stem(q), _rus_stem(a)
    if len(sq) >= 3 and len(sa) >= 3 and (sq == sa or sq.startswith(sa) or sa.startswith(sq)):
        if min(len(sq), len(sa)) >= max(3, max(len(sq), len(sa)) - 2):
            return True
    if q[0:1] != a[0:1] or min(len(q), len(a)) < 5:
        return False
    limit = 1 if max(len(q), len(a)) <= 8 else 2
    return _edit_distance_within(q, a, limit)


def _strip_query_wrappers(value: str) -> str:
    cleaned = value.replace('ё', 'е')
    cleaned = _QUERY_TAIL_RE.sub('', cleaned).strip(' ,.!?…,«»"')
    cleaned = _QUERY_WRAPPER_RE.sub('', cleaned).strip(' ,.!?…,«»"')
    cleaned = _QUERY_TAIL_RE.sub('', cleaned).strip(' ,.!?…,«»"')
    return cleaned


def _catalogue_aliases(item_id: str, title: str, scene: str) -> list[str]:
    aliases = [title]
    if scene == 'game_menu':
        aliases.extend(GAME_ALIASES.get(item_id, ()))
    elif scene == 'personal_story_theme':
        aliases.extend(STORY_THEME_ALIASES.get(item_id, ()))
    else:
        curated = STORY_TITLES.get(item_id)
        if curated and _choice_text(curated[0]) == _choice_text(title):
            aliases.extend(curated[1])
    return aliases


def _fuzzy_catalogue_choice(value: str, scene: str, choices: tuple[tuple[str, str], ...],
                            *, dialogue_context: bool = False) -> str | None:
    stripped = _strip_query_wrappers(value)
    q_tokens = _content_tokens(stripped)
    if not q_tokens:
        return None
    if dialogue_context and len(q_tokens) == 1 and q_tokens[0] in _AMBIGUOUS_DIALOGUE_TOKENS:
        # "Хочу белку" without story/playback cue stays ambiguous in open conversation;
        # require an explicit story/listen/tell cue to auto-launch.
        if q_tokens[0].startswith('телефон') and not _EXPLICIT_STORY_NOUN_RE.search(value):
            return None
        if q_tokens[0].startswith('белк') and not _STORY_PLAY_CUE_RE.search(value):
            return None
    scored: list[tuple[int, int, str]] = []
    for item_id, title in choices:
        aliases = _catalogue_aliases(item_id, title, scene)
        best_cov = 0
        best_exact = 0
        for alias in aliases:
            a_norm = _choice_text(alias).replace('ё', 'е')
            if stripped == a_norm:
                best_cov = max(best_cov, 100)
                best_exact = max(best_exact, 100)
                continue
            a_tokens = _content_tokens(a_norm)
            if not a_tokens:
                continue
            if all(any(_token_matches(qt, at) for at in a_tokens) for qt in q_tokens):
                # Avoid tiny 1-token overlap when alias needs more words unless distinctive >= 5 chars
                if len(q_tokens) == 1 and len(a_tokens) > 1 and len(q_tokens[0]) < 5:
                    continue
                exact_cnt = sum(1 for qt in q_tokens if any(qt == at for at in a_tokens))
                score = len(q_tokens) * 10 - max(0, len(a_tokens) - len(q_tokens))
                if score > best_cov or (score == best_cov and exact_cnt > best_exact):
                    best_cov, best_exact = score, exact_cnt
        if best_cov > 0:
            scored.append((best_cov, best_exact, item_id))
    if not scored:
        return None
    max_score = max(s[:2] for s in scored)
    winners = [item_id for cov, ex, item_id in scored if (cov, ex) == max_score]
    return winners[0] if len(winners) == 1 else None


def numbered_choice(text, *, objects=()):
    """Parse a complete choice; the caller must authorize its current number."""
    if any(mark in str(text or '') for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
        return None
    value = _choice_text(text)
    if not set(re.findall(r'\b(?:игру|сказку|историю|тему)\b', value)).issubset(objects):
        return None
    slot = re.fullmatch(_CHOICE_PREFIX
        + r'(?:(?:ну|да)[, ]+)?(?:(?:я )?(?:выбираю|беру|возьму) (?:(?:игру|сказку|историю|тему) )?)?'
        + r'(?:кнопк[ау]|вариант|номер)?\s*([1-7]|' + '|'.join(_SLOT_WORDS) + r')'
        + r'(?: (?:вариант|кнопк[ау]|игру|сказку|историю|тему))?(?:,? пожалуйста)?', value)
    if not slot:
        return None
    return int(slot[1]) if slot[1].isdigit() else _SLOT_WORDS[slot[1]]


def numbered_activity(text):
    """A position in a list is not a Home button or permission to open that list."""
    value = _choice_text(text)
    match = re.search(r'\b(игру|сказку|историю|тему)\b', value)
    if match and numbered_choice(text, objects=(match[1],)) is not None:
        return {'игру': 'game_menu', 'сказку': 'fixed_story_menu',
                'историю': 'fixed_story_menu', 'тему': 'personal_story_theme'}[match[1]]
    return None


def catalogue_slot(text, descriptor):
    """A full numeric choice names an actual item on the admitted page."""
    if not isinstance(descriptor, Mapping):
        return None
    scene = descriptor.get('scene')
    number = numbered_choice(text, objects={
        'game_menu': ('игру',), 'fixed_story_menu': ('сказку', 'историю'),
        'personal_story_theme': ('сказку', 'историю', 'тему'),
    }.get(scene, ()) if isinstance(scene, str) else ())
    if number not in range(1, 6):
        return None
    items = descriptor.get('items')
    buttons = descriptor.get('buttons')
    if (not isinstance(items, (list, tuple))
            or (buttons is not None and (not isinstance(buttons, (list, tuple)) or number not in buttons))):
        return None
    return number if any(isinstance(item, Mapping) and type(item.get('slot')) is int
                         and item['slot'] == number for item in items) else None


def catalogue_items(scene, band, *, stories=None, game_specs=()):
    if scene == 'fixed_story_menu':
        return _story_items(stories, normalized_age_band(band))
    if scene == 'game_menu':
        return tuple((spec.game_id, spec.display_title) for spec in game_specs if spec.available)
    return ()


# A request for free button play describes an affordance, not necessarily
# the catalogue title. Match a whole voluntary action with its object; never
# a passive mention, a single button command, shopping, or someone else's act.
_BUTTON_REQUEST = (r"(?:(?:ну|а|мишка)[ ,]+)*"
                   r"(?:(?:я )?(?:хочу|хочется|(?:бы )?хотел[аи]?(?: бы)?) |"
                   r"(?:можно|давай) (?:я |мне )?)")
_PLAY_MODIFIER = r"(?:(?:немного|немножко|чуть-чуть|просто|еще) )?"
_BUTTON_ACTION = (r"(?:по(?:тыка(?:ть|ю)|нажима(?:ть|ю)|щелка(?:ть|ю))|нажима(?:ть|ю))")
_BUTTON_OBJECT = r"(?:на |по )?(?:кнопки|кнопочки|кнопкам|кнопочкам|клавиши)"
_LIGHT_PLAY_ACTION = r"(?:поигра(?:ть|ю|ем)|игра(?:ть|ю|ем))"
_LIGHT_PLAY_OBJECT = r"(?:с кнопками|с кнопочками|с огоньками|со светом)"
_BUTTON_PLAY = re.compile(
    r"(?:" + _BUTTON_REQUEST + _PLAY_MODIFIER + r"(?:"
    + _BUTTON_ACTION + " " + _BUTTON_OBJECT + "|"
    + _BUTTON_OBJECT + " " + _BUTTON_ACTION + "|"
    + _LIGHT_PLAY_ACTION + " " + _LIGHT_PLAY_OBJECT + "|"
    + _LIGHT_PLAY_OBJECT + " " + _LIGHT_PLAY_ACTION
    + r")|(?:(?:ну|а|мишка)[ ,]+)*(?:я )?поигра(?:ю|ем) "
    + _LIGHT_PLAY_OBJECT + r")(?:,? пожалуйста)?"
)


def catalogue_choice(text, scene, band, *, stories=None, game_specs=(), descriptor=None,
                     dialogue_context: bool = False):
    """Resolve a complete current catalogue choice, never a negated/title substring."""
    value = _choice_text(text)
    cleaned = strip_self_correction(value.replace('ё', 'е')).strip(' ,.!?…,«»"')
    contrast = _EXPLICIT_CONTRAST_RE.fullmatch(cleaned)
    if contrast:
        cleaned = contrast.group(1).strip(' ,.!?…,«»"')
    # The past-tense guard читал* also matches the noun in «Облачная читальня».
    # Only an exact current title may proceed, never a correction or fuzzy alias.
    blocked = _NEGATIVE_OR_OPINION.search(cleaned)
    if blocked and (scene != 'personal_story_theme' or blocked[0] != 'читальня' or cleaned != value):
        return None
    if any(mark in str(text or '') for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
        # Allow a single quoted title inside a direct request ("Мишка, включи «викторину»"),
        # never bare full-quoted text ("«Викторина»") or reported speech ("Герой сказал «викторина»").
        if (re.match(r'^["\'«“]', str(text or '').strip())
                or re.search(r'\b(?:сказал[аи]?|говорил[аи]?|спросил[аи]?|прочитал[аи]?|цитировал[аи]?|написал[аи]?)\b', value)):
            return None
    # An ASR comma around a polite aside must not split the verb from
    # its title. Apply only to exact titles, never to numbers or fuzzy guesses.
    exact = _choice_text(mask_choice_aside(cleaned, scene)) if scene in {'fixed_story_menu', 'game_menu'} else cleaned
    prefix = _CHOICE_PREFIX
    number = catalogue_slot(text, descriptor)
    if number is not None:
        return next((item.get('id') for item in descriptor.get('items', ())
                     if isinstance(item, Mapping) and type(item.get('slot')) is int and item['slot'] == number), None)
    matches = []
    choices = catalogue_items(scene, band, stories=stories, game_specs=game_specs)
    if scene == 'personal_story_theme' and descriptor:
        choices = tuple((item['id'], item['title']) for item in descriptor.get('items', ()))
    if (scene == 'game_menu' and any(key == 'free_lights' for key, _ in choices)
            and _BUTTON_PLAY.fullmatch(cleaned) and not re.search(r'[«»"“”]', str(text or ''))):
        return 'free_lights'
    for item_id, title in choices:
        aliases = [title] if blocked else _catalogue_aliases(item_id, title, scene)
        if any(re.fullmatch(prefix+r'[«"]?'+re.escape(_choice_text(alias))+r'[»"]?(?:,? пожалуйста)?', exact) for alias in aliases):
            matches.append(item_id)
    if len(matches) == 1:
        return matches[0]
    if blocked or len(matches) > 1 or not choices:
        return None
    return _fuzzy_catalogue_choice(cleaned, scene, choices, dialogue_context=dialogue_context)


def normalized_age_band(band: str) -> str:
    """Map the existing exhibition labels to equivalent catalogue labels."""
    policy_for_band(band)  # Unknown labels must not silently pick an age policy.
    return _BAND_ALIASES.get(band, band)


@dataclass(frozen=True)
class MenuItem:
    slot: int
    id: str
    title: str

    def as_dict(self) -> dict[str, Any]:
        return {"slot": self.slot, "id": self.id, "title": self.title}


@dataclass(frozen=True)
class MenuPage:
    scene: str
    page: int
    page_count: int
    items: tuple[MenuItem, ...]
    buttons: tuple[int, ...]
    spoken_text: str

    def as_dict(self) -> dict[str, Any]:
        return {"scene": self.scene, "page": self.page,
                "page_count": self.page_count,
                "items": [item.as_dict() for item in self.items],
                "buttons": list(self.buttons), "spoken_text": self.spoken_text}

    def action_for(self, button: int) -> tuple[str, str | None] | None:
        """Resolve only controls advertised by this exact page."""
        if type(button) is not int or button not in self.buttons:
            return None
        # The game chooser has five stable activities; its fifth slot is play.
        for item in self.items:
            if item.slot == button:
                return "select", item.id
        if button == 6:
            if self.scene == 'personal_story_theme':
                return "individual_story", None
            return "next_page", None
        if button == 7:
            return "back", None
        return None


def _label(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("menu_title_invalid")
    # Catalogue titles are data, not speech markup or hardware instructions.
    if any(character in value for character in "<>{}\x00"):
        raise ValueError("menu_title_invalid")
    return " ".join(value.split())


def _story_items(stories: Any, band: str) -> tuple[tuple[str, str], ...]:
    if stories is None:
        return ()
    catalog = getattr(stories, "stories", None)
    verify = getattr(stories, "get_verified", None)
    if not isinstance(catalog, Mapping) or not callable(verify):
        return ()
    selected = []
    for story_id in catalog:
        if not isinstance(story_id, str) or not story_id:
            continue
        item = verify(story_id)
        if not isinstance(item, Mapping) or item.get("availability") != "available":
            continue
        eligible = item.get("eligible_age_bands")
        if not isinstance(eligible, (list, tuple)):
            continue
        # Unknown eligibility labels do not make an entry eligible.
        if band not in {_BAND_ALIASES.get(value, value)
                        for value in eligible if isinstance(value, str)}:
            continue
        selected.append((story_id, _label(item.get("display_title"))))
    return tuple(selected)


def build_menu_page(scene: str, band: str, page: int = 0, *,
                    stories: Any = None, individual_story_available: bool = True,
                    game_specs: Iterable[Any] = (), personal_story_available: bool = True, personal_story_items: Iterable[tuple[str,str]] | None = None, day_items: Iterable[tuple[str,str]] = ()) -> MenuPage:
    """Build a bounded page; the game chooser owns slots 1..5.

    ``stories`` is the current FixedStoryManifest, ``game_specs`` comes from the
    actual implemented-game registry. Rendering callers still verify that owned
    speech is available; the descriptor itself promises only these choices.
    """
    if scene not in _SCENES:
        raise ValueError("menu_scene_invalid")
    if type(page) is not int or page < 0:
        raise ValueError("menu_page_invalid")
    policy = policy_for_band(band)
    normalized_band = normalized_age_band(band)
    if scene == "fixed_story_menu":
        choices = _story_items(stories, normalized_band)
    elif scene == "game_menu":
        choices = tuple((spec.game_id, _label(spec.display_title))
                        for spec in game_specs if getattr(spec, "available", False) is True)
        if any(not isinstance(item_id, str) or not item_id for item_id, _ in choices):
            raise ValueError("menu_item_invalid")
    elif scene == "support_menu":
        from .clinic_content import SUPPORT_MENU_ITEMS
        choices = SUPPORT_MENU_ITEMS
    elif scene == "schedule_weather":
        approved = {'schedule':'Расписание','date':'Дата','weather':'Погода','what_next':'Следующее занятие','where_now':'Текущее занятие', 'card_doctors':'Врачи в моей карточке'}
        choices = tuple((item_id, title) for item_id,title in day_items
                        if approved.get(item_id) == title)
    else:
        choices = (tuple(personal_story_items) if personal_story_items is not None else STORY_THEME_ITEMS) if personal_story_available else ()
    if len({item_id for item_id, _ in choices}) != len(choices):
        raise ValueError("menu_duplicate_item")
    size = 5 if scene in {"game_menu", "fixed_story_menu", "personal_story_theme"} else 3 if scene in {"schedule_weather", "support_menu"} else min(4, policy.max_choices)
    count = max(1, (len(choices) + size - 1) // size)
    page %= count
    items = tuple(MenuItem(slot, item_id, title)
                  for slot, (item_id, title) in enumerate(choices[page * size:(page + 1) * size], 1))
    custom = scene == 'personal_story_theme' and personal_story_available and individual_story_available
    buttons = tuple(item.slot for item in items) + ((6,) if count > 1 or custom else ()) + (7,)
    parts = [f"{_BUTTON_WORDS[item.slot].capitalize()} — {item.title}." for item in items]
    if not items:
        parts.append("Сейчас здесь нет доступных вариантов.")
    if items and scene == "game_menu":
        parts.append("Нажми кнопку или назови игру.")
    elif items and scene == "fixed_story_menu":
        parts.append("Нажми кнопку или назови сказку.")
    elif scene == "personal_story_theme":
        if custom:
            parts.append("Шесть — своя сказка.")
        elif items:
            parts.append("Своя сказка сейчас недоступна.")
    if count > 1:
        parts.append("Шесть — следующие варианты.")
    parts.append(MENU_BACK_GUIDE)
    spoken_text = " ".join(parts)
    if scene == 'support_menu':
        from .clinic_content import SUPPORT_MENU_TEXT
        spoken_text = SUPPORT_MENU_TEXT
    if scene == 'schedule_weather':
        available = {item_id for item_id, _ in choices}
        prefix = ('Расписания сейчас не вижу. ' if not {'schedule','what_next','where_now'}.intersection(available) else '')
        if 'weather' not in available:
            prefix += 'Погоду сейчас не могу проверить. '
        spoken_text = prefix + spoken_text
    from .scene_menus import SCENE_SECTION_AUDIO, SECTION_TEXTS
    if scene in SCENE_SECTION_AUDIO and scene != 'support_menu':
        if scene == 'personal_story_theme' and items:
            spoken_text = 'Выбери готовую историю. ' + spoken_text
        spoken_text = SECTION_TEXTS[SCENE_SECTION_AUDIO[scene]] + ' ' + spoken_text
    if len(spoken_text) > 320:
        # Never truncate a title or omit a control while routing still offers it.
        raise ValueError("menu_narration_too_long")
    return MenuPage(scene, page, count, items, buttons, spoken_text)
