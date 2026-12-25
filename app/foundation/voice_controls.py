"""Explicit child commands scoped to the scene that heard the utterance."""
from __future__ import annotations

import re


ROOT_MODES = frozenset({'root_menu', 'menu_ready',
    'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons', 'exhibition_menu_wave',
    'exhibition_menu_repeat_listen'})
MENU_MODES = frozenset({'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather', 'support_menu'})
STORY_PLAYING_MODES = frozenset({'fixed_story_playing', 'personal_story_playing', 'story_speech_analysis'})
STORY_MODES = STORY_PLAYING_MODES | {'story_paused', 'story_pause_announcement', 'story_resume_announcement',
                                    'personal_story_generating', 'personal_story_validating'}
CROSS_NAV_MODES = ROOT_MODES | MENU_MODES | STORY_MODES | {'game_active'}

_COLLOQUIAL_SUBS = (
    (re.compile(r'\bхачу\b'), 'хочу'),
    (re.compile(r'\bпаслуша(ть|ю|ем)\b'), r'послуша\1'),
    (re.compile(r'\bпаигра(ть|ю|ем)\b'), r'поигра\1'),
    (re.compile(r'\bпагавар(им|ить)\b'), r'поговор\1'),
    (re.compile(r'\bпаболта(ем|ть)\b'), r'поболта\1'),
    (re.compile(r'\bсказочк(ах|[ауие])\b'), r'сказк\1'),
    (re.compile(r'\bсказк[оа]-?истори[яиюй]\b'), 'сказки'),
)
_NOISE_PREFIX_RE = re.compile(
    r'^(?:(?:бя+|ээ+|мм+|аа+|нуу+|ой|блин|короче|типа|слушай|знаешь|так\s+сказать|так\s+называем\w+)[,!:.?…\s]+)+',
    re.I,
)
_PAST_OR_NEG_RE = re.compile(
    r'\b(?:не|нет|ничего|вчера|позавчера|раньше|давно|уже\s+(?:слушал|играл|смотрел)|'
    r'слушал[аи]?|играл[аи]?|смотрел[аи]?|читал[аи]?|было\s+вчера)\b',
    re.I,
)
_DESIRE_CUE_RE = re.compile(
    r'\b(?:хочу|хотим|хочется|хотел[аи]?|давай(?:те)?|включ(?:и|им|ить)|постав(?:ь|им|ить)|'
    r'запуст(?:и|им|ить)|откр(?:ой|оем|ыть)|покаж(?:и|ем|ать)|расскаж(?:и|ем|ать)|'
    r'почита(?:й|ем|ть)|послуша(?:й|ем|ю|ть)|поигра(?:й|ем|ю|ть)|сыгра(?:й|ем|ю|ть)|'
    r'поговор(?:и|им|ить)|поболта(?:й|ем|ть)|придума(?:й|ем|ть)|сочин(?:и|им|ить)|'
    r'лучше|можно|погнали)\b',
    re.I,
)


def _normalize_colloquial(value: str) -> str:
    for pat, repl in _COLLOQUIAL_SUBS:
        value = pat.sub(repl, value)
    value = _NOISE_PREFIX_RE.sub('', value).strip()
    return re.sub(r'\s+', ' ', value)


# Fixed labels, including a small offline vocabulary when pymorphy is absent.
_CHAT_LABELS = {
    form: label for label, forms in {
        'игры': 'игру игре игры играх', 'игрушки': 'игрушку игрушке игрушки игрушках',
        'сказки': 'сказку сказке сказки сказках', 'истории': 'историю истории историях',
        'капибара': 'капибару капибаре капибар капибарах',
        'пингвин': 'пингвина пингвинов пингвине пингвинах',
        'енот': 'енота енотов еноте енотах', 'кот': 'кота котов коте котах',
        'космос': 'космос космосе', 'океан': 'океан океане', 'машины': 'машины машинах',
        'машинки': 'машинки машинках', 'звери': 'зверей зверях', 'животные': 'животных',
    }.items() for form in forms.split()
}


def _public_subject(noun):
    from .public_chat_topics import PUBLIC_NOUNS, public_title
    if title := public_title(noun):
        return title
    if noun in _CHAT_LABELS:
        return _CHAT_LABELS[noun]
    if not re.fullmatch(r'[а-я]{2,24}', noun):
        return None
    from .word_game import _morphology
    morph = _morphology()
    if morph is None:
        return None
    parses = [p for p in morph.parse(noun) if p.is_known]
    if any({'Name', 'Surn', 'Patr', 'Geox', 'Orgn', 'Abbr'} & set(p.tag.grammemes) for p in parses):
        return None
    words = {p.normal_form for p in parses if p.tag.POS == 'NOUN'}
    known = words.intersection(PUBLIC_NOUNS)
    return next(iter(known)) if len(known) == 1 else None


def _declared_topic(text):
    """A whole discussion frame; its untrusted subject is never a stored label."""
    value = command_text(text)
    if not value or len(value) > 120:
        return None
    value = _normalize_colloquial(value)
    # «Расскажи (мне) ПРО сказки» is an information topic, unlike
    # «Расскажи (мне) сказку ПРО ...», which asks to hear a story. Keep
    # this restricted to generic activity categories; «Расскажи про
    # белочку» can still select the known recording by its exact alias.
    tell_about = re.fullmatch(
        r'(?:(?:а|ну) )?(?:(?:расскажи(?:те)?|(?:ты )?можешь(?: мне)? рассказать|'
        r'давай(?:те)? расскажем)(?: мне| нам)?|(?:я )?хочу узнать) (?:о|об|про) (.+)', value)
    if tell_about and _is_category_topic(tell_about[1]):
        return tell_about[1]
    short = re.fullmatch(r'(?:(?:а|ну),? )?давай(?:те)? про (.+)', value)
    if short:
        # «Давай про белочку» already selects a recording by its exact alias.
        # The explicit «поговорим про белочку» below still means conversation.
        from .menu_content import STORY_TITLES
        name = re.sub(r'^(?:сказку|историю) (?:про )?', '', short[1])
        if any(name in aliases or 'про ' + name in aliases for _, aliases in STORY_TITLES.values()):
            return None
        return short[1]
    match = re.fullmatch(
        r'(?:(?:а|ну) )?(?:(?:давай(?:те)? )?(?:поговорим|поболтаем|пообщаемся)|'
        r'(?:(?:я )?(?:хочу|бы хотел[а]?|хотел[а]? бы)|можно)(?: с тобой)? '
        r'(?:поговорить|поболтать|пообщаться))'
        r'(?: с тобой| с мишкой)? (?:о|об|про) (.+)', value)
    return match[1] if match else None


def _is_category_topic(topic):
    """A bounded category description, not an instruction inside a topic."""
    if not topic or _PAST_OR_NEG_RE.search(topic) or _DESIRE_CUE_RE.search(topic):
        return False
    if re.search(r'\b(?:помог\w*|помощ\w*|позов\w*|скажи|ответь|меню|стоп|хватит|выйти|включай|дальше)\b', topic):
        return False
    return bool(re.fullmatch(
        r'(?:(?:(?:сво|мо)(?:и|ей|ю|их)|любим(?:ую|ой|ые|ых)|нов(?:ую|ой|ые|ых)) )?'
        r'(?:игр[уеы]|играх|игрушк[уеи]|игрушках|историю|истории|историях|сказк[уеи]|сказках)'
        r'(?: [а-яa-z]{2,24}(?:[-‑][а-яa-z]{1,24})?){0,5}',
        topic))


def _category_is_a_topic(text):
    """Even a new game or story title is not a request to launch the catalogue."""
    return _is_category_topic(_declared_topic(text))


def restricted_opening_subject(text):
    """A private-looking subject gets a neutral redirect, not a request for details."""
    topic = _declared_topic(text)
    if not topic:
        return False
    from .story_creative_context import _clean_open_subject
    return bool(re.search(r"[0-9@]", topic) or _clean_open_subject(topic)[1])


def opening_subject(text):
    """Return only reviewed public labels; no ASR substring becomes memory."""
    topic = _declared_topic(text)
    if not topic:
        return None
    topic = re.sub(r'^(?:любим(?:ую|ой|ые|ых)|игрушечн(?:ые|ых)) ', '', topic)
    if topic in {'игру в слова', 'игры в слова', 'игре в слова', 'играх в слова'}:
        return 'игра в слова'
    if topic in {'том, как играть', 'том как играть'}:
        return 'игры'
    if topic in {'новую сказку', 'новой сказке', 'новые сказки', 'новых сказках'}:
        return 'новая сказка'
    if topic in {'игры и сказки', 'сказки и игры', 'играх и сказках', 'сказках и играх'}:
        return 'игры и сказки'
    story = re.fullmatch(r'(?:сказку|сказке|историю|истории) про ([а-я]+)', topic)
    if story:
        noun = _public_subject(story[1])
        return 'сказка: ' + noun if noun else None
    return _public_subject(topic)


def discussion_requested(text):
    """A complete topic request cannot authorize launching a game or story."""
    # Assigning imaginary parts is conversation, not consent to launch a catalogue.
    value = command_text(text)
    from .dialogue_boundary import game_guide
    if game_guide(value):
        return True
    if value and re.fullmatch(
            r'(?:(?:а |ну )?давай )?(?:представим[,]? (?:что )?)?в (?:нашей |этой |моей )?'
            r'(?:сказке|истории|игре) (?:мы|ты|я) (?:будем|будешь|буду|станем|станешь|стану) '
            r'[а-я -]{2,45}(?:[, ]+а (?:ты|я) [а-я -]{2,35})?', value):
        return True
    if not re.search(r'\b(?:про|об?)\b', text, re.I):
        return False
    return bool(_category_is_a_topic(text) or opening_subject(text))


def _general_activity_intent(value: str) -> str | None:
    """General desire+target extractor resilient to filler, noise, and colloquialisms."""
    from .menu_content import has_alternative, numbered_activity
    if (not value or has_alternative(value) or _PAST_OR_NEG_RE.search(value)
            or not _DESIRE_CUE_RE.search(value) or numbered_activity(value)):
        return None
    if (re.search(r'\b(?:почему|отчего|зачем|узнать|что такое|как (?:работает|играть|сделать))\b', value)
            and re.search(r'\b(?:игр\w*|поигра\w*|сыгра\w*|сказк\w*|истори\w*)\b', value)):
        return None
    if re.search(r'\b(?:нов\w*|сво[юя]|авторск\w*|придума\w*|сочин\w*)\b.*\b(?:сказк\w*|истори\w*)\b', value):
        return 'open_personal_story_theme'
    if re.search(r'\b(?:сказк\w*|истори\w*)\s+(?:про|о|об)\s+\S+', value):
        return 'open_personal_story_theme'
    if re.search(r'\b(?:сказк\w*|истори\w*)\b', value):
        return 'open_fixed_story_menu'
    if re.search(r'\b(?:игр(?:а|ы|у|е|ами|ать|аем|ай|аться)?|поигра\w*|сыгра\w*)\b', value):
        return 'open_game_menu'
    if re.search(r'\b(?:поговор\w*|поболта\w*|пообща\w*|болталк\w*)\b', value):
        return 'open_bear_dialogue'
    if re.search(r'\b(?:расписан\w*|мой\s+день|погод\w*)\b', value):
        return 'open_schedule_weather'
    if re.search(r'\b(?:клиник\w*)\b', value):
        return 'open_support_menu'
    return None


_REPORTED_SPEECH_RE = re.compile(
    r'^(?:(?:в сказке|в истории|в книжке|в мультике)\s+)?'
    r'(?:он|она|они|мишка|здоровяк|герой|мама|папа|брат|сестра|друг|подруга|врач|доктор|'
    r'тетя|дядя|бабушка|дедушка|учитель|воспитатель|кто-?то|мальчик|девочка)'
    r'\s+(?:сказал[аи]?|говорит|говорил[аи]?|спросил[аи]?|попросил[аи]?|'
    r'крикнул[аи]?|прокричал[аи]?|шепнул[аи]?)\b'
)


def command_text(text):
    """Quoted or reported speech never grants a navigation command."""
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split())
    if any(mark in value for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
        return None
    value = re.sub(r'^(?:(?:мишка|здоровяк|пожалуйста)(?:[,!:.?…]+\s*|\s+))+', '', value)
    value = re.sub(r'(?:,?\s+пожалуйста)?[.!?…]*$', '', value).strip(' ,.!?…')
    if _REPORTED_SPEECH_RE.match(value):
        return None
    return value


def addressed_question_repeat(text):
    """Closed present-time request; a replay during speech needs Mishka's name."""
    if len(str(text or "")) > 120 or command_text(text) is None:
        return False
    value = " ".join(re.sub(r"[,.!?:…]+", " ", str(text or "").casefold().replace("ё", "е")).split())
    return bool(re.fullmatch(
        r"(?:мишка|здоровяк) (?:а )?(?:пожалуйста )?(?:"
        r"(?:повтори|можешь повторить|можно повторить)(?: пожалуйста)? (?:вопрос|задание)(?: еще раз)?"
        r"|(?:задай|скажи) (?:вопрос|задание) еще раз"
        r"|я не расслышал[а]? (?:вопрос|задание))(?: пожалуйста)?", value))


_WAIT_VERB = r'(?:погоди|погодь|подожди|постой)'
_FINISH_THOUGHT = r'я (?:еще )?не (?:договорил[а]?|закончил[а]?|досказал[а]?)'


def dialogue_hold_floor(text):
    """Only a complete request for the floor. Never consume an actual follow-up."""
    if len(str(text or "")) > 120 or not command_text(text):
        return False
    # ASR can put a full stop inside a single breath or hyphenate a repetition.
    # Strip punctuation only after the quote and reported-speech veto.
    spoken = spoken_turn(text)
    value = command_text(spoken)
    if not value:
        return False
    value = re.sub(r' (?:мишка|здоровяк)$', '', value)
    if re.fullmatch(
            rf'{_WAIT_VERB}(?:[ ‑-]{_WAIT_VERB}){{0,2}}'
            r'(?: (?:мишка|здоровяк))?(?: (?:пожалуйста|секундочку|секунду|минутку|минуту|немного|чуть[ ‑-]чуть))?'
            rf'(?: (?:(?:я )?(?:еще думаю|думаю|сейчас скажу)|{_FINISH_THOUGHT}))?'
            r'|(?:секундочку|секунду|минутку|минуту)(?: (?:пожалуйста|я (?:еще )?думаю|сейчас скажу))?', value):
        return True
    # Without a wait verb the same words can be a personal account, or a
    # request directed to another person. Require an explicit vocative.
    addressed = re.search(r'\b(?:мишка|здоровяк)\b', spoken)
    return bool(addressed and re.fullmatch(
        rf'{_FINISH_THOUGHT}|(?:дай|можно) я (?:сначала )?(?:договорю|скажу|доскажу)'
        r'|дай (?:мне )?(?:договорить|досказать)|не перебивай(?: меня)?'
        # An explicitly addressed request for thinking time is not a new
        # conversation topic. Full-turn matching preserves explanations,
        # ordinary overlap, another addressee and reported speech.
        r'|дай (?:мне )?(?:(?:немного|чуть[ ‑-]чуть) )?подумать'
        r'|можно я (?:еще )?подумаю|я еще думаю|не торопи(?: меня)?', value))


_POSTPOSED_WAIT_ADDRESS = re.compile(
    r"(?:погоди|погодь|подожди|постой)[ ,.!?:;…—–]+(?:мишка|здоровяк)[ ,.!?:;…—–]+(.+)"
)
_DIRECT_CHAT_FOLLOWUP = re.compile(
    r"(?:(?:а|и|тогда|ну)[, ]+)?"
    r"(?:что|почему|отчего|зачем|как|сколько|где|куда|откуда|когда|кто|како(?:й|е|го|му)|"
    r"какая|какие|расскажи|скажи|объясни|ответь) +[а-я0-9].*"
)
_ELLIPTIC_CHAT_FOLLOWUP = re.compile(r"а[, ]+у +[а-я0-9-]+(?: +[а-я0-9-]+){0,6} +(?:тоже|так же)")


def postposed_wait_chat_followup(text):
    """Same native-chat floor request when its pause comes before the vocative.

    The name alone after a pause can be the subject of a different sentence.
    Require a current question or request, not punctuation written by ASR.
    This doesn't grant menu commands, safety authority or a new capture scope.
    """
    raw = str(text or "")
    if not raw or len(raw) > 240 or not command_text(raw):
        return False
    normalized = " ".join(raw.casefold().replace("ё", "е").split())
    match = _POSTPOSED_WAIT_ADDRESS.fullmatch(normalized)
    if not match or addressed_elsewhere(match[1]) or named_other_address(match[1]):
        return False
    followup = command_text(match[1])
    return bool(followup and (_DIRECT_CHAT_FOLLOWUP.fullmatch(followup)
                              or _ELLIPTIC_CHAT_FOLLOWUP.fullmatch(followup)))


def postposed_chat_echo_key(text):
    """One bounded same-utterance comparison; never emit or retain in a visit log."""
    from hashlib import sha256
    value = spoken_turn(text)
    return sha256(value.encode("utf-8")).digest() if value else None


def _postposed_terminal_qualifier_variant(phrase):
    """A single, dictionary-proven omission in the final adjective/noun pair.

    This is only a negative overlap control. The same words from a nearby
    speaker and a recognizer dropping a modifier are not distinguishable here.
    Never discard nouns, names, numerals, negation or substitute a word.
    """
    flat = " ".join(phrase.casefold().replace("ё", "е").split())
    pair = re.search(r"\b([а-я]+) ([а-я]+)$", flat)
    words = spoken_turn(flat).split()
    if pair is None or len(words) < 7 or words[-3] in {"не", "ни", "или", "либо"}:
        return None
    from .word_game import _morphology
    try:
        morph = _morphology()
        if morph is None:
            return None
        adjective, noun = pair.groups()
        left, right = [[item.tag for item in morph.parse(word) if item.is_known]
                       for word in (adjective, noun)]
    except (OSError, AttributeError, ValueError):
        return None
    protected = {"Name", "Surn", "Patr", "Geox", "Orgn", "Abbr", "Apro", "Anph", "Poss", "Numr"}
    if (not left or not right or any(tag.POS != "ADJF" or protected & tag.grammemes for tag in left)
            or any(tag.POS != "NOUN" or protected & tag.grammemes for tag in right)):
        return None
    if not any("Qual" in adj and adj.case is not None and adj.case == head.case
            and adj.number == head.number and (adj.number == "plur" or
                (adj.number == "sing" and adj.gender is not None and adj.gender == head.gender))
            for adj in left for head in right):
        return None
    return " ".join((*words[:-2], words[-1]))


def postposed_chat_output_echo_keys(authored):
    """Bounded exact comparisons, including one specific ASR omission."""
    keys, omission_keys = [], []
    for start in re.finditer(r"\b(?:погоди|погодь|подожди|постой)\b", authored, re.I):
        tail = authored[start.start():start.start() + 241]
        # A wait clause may finish before its follow-up. Consider exact
        # sentence/quotation endpoints, not fuzzy transcript similarity.
        ends = [i for i, char in enumerate(tail) if char in '.!?…»”"'][:6]
        if len(authored) - start.start() <= 240:
            ends.append(len(tail))
        for end in ends:
            part = tail[:end]
            if postposed_wait_chat_followup(part):
                key = postposed_chat_echo_key(part)
                if key is not None and key not in keys:
                    keys.append(key)
                if len(omission_keys) < 2:
                    variant = _postposed_terminal_qualifier_variant(part)
                    omitted = postposed_chat_echo_key(variant) if variant else None
                    if omitted is not None and omitted not in omission_keys:
                        omission_keys.append(omitted)
                # The optional veto must not evict an existing exact match.
                if len(keys) == 4:
                    return tuple(keys + [key for key in omission_keys if key not in keys])
    return tuple(keys + [key for key in omission_keys if key not in keys])


def _greeted_personal_account(text):
    """An explicit greeting to Mishka followed by one simple past account.

    This is only used after the caller has proved a natural prompt terminal
    and clean continuing native voiced samples. Do not extend the general
    wake/barge-in rule or treat a reported command as an answer.
    """
    # command_text removes terminal punctuation and a trailing "пожалуйста".
    # Neither grants this particular statement-only seam admission.
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split())
    if '?' in value or re.search(r'\bпожалуйста\b', value):
        return False
    match = re.fullmatch(
        r'(?:привет(?:ик)?|здравствуй)(?:[,!:.…]+\s*|\s+)'
        r'(?:мишка|здоровяк)(?:[,!:.…]+\s*|\s+)(.+)', value)
    if not match:
        return False
    body = command_text(match[1])
    if (not body or '?' in match[1] or addressed_elsewhere(body) or named_other_address(body)
            or not re.fullmatch(r'(?:я|мы)(?: [а-я0-9]+(?:-[а-я0-9]+)?){2,20}', body)
            or re.search(r'\b(?:хочу|давай|можно|пожалуйста|надо|нужно|мишка|здоровяк|что|чтобы)\b', body)
            or navigation_intent(body, mode='bear_dialogue') is not None):
        return False
    # Require evidence of ordinary first-person past action, not an arbitrary
    # token following a greeting. Unknown morphology is a conservative decline.
    from .word_game import _morphology
    try:
        morph = _morphology()
        if morph is None:
            return False
        number = 'plur' if body.startswith('мы ') else 'sing'
        reported = {'сказать','говорить','спросить','попросить','крикнуть','прокричать','шепнуть','прочитать'}
        past = False
        for word in body.split()[1:]:
            for parse in morph.parse(word):
                if not parse.is_known:
                    continue
                # A trailing bare infinitive may be an unpunctuated command.
                # This narrow bridge requires a complete simple past account;
                # ordinary unconstrained speech admission elsewhere is intact.
                if parse.tag.POS == 'INFN':
                    return False
                if parse.tag.POS != 'VERB':
                    continue
                if 'impr' in parse.tag or parse.normal_form in reported:
                    return False
                past = past or ('past' in parse.tag and number in parse.tag)
        return past
    except (ImportError, OSError, TypeError, ValueError, AttributeError):
        return False


def resumed_public_chat_reply(text, finished_prompt):
    """Treat continuing speech as ordinary input, not as a playback stop cue."""
    value = command_text(text)
    if not value or not finished_prompt or len(value) > 240 or addressed_elsewhere(text):
        return False
    words = re.findall(r"[а-я0-9]+", value)
    prompt = re.findall(r"[а-я0-9]+", finished_prompt.casefold().replace('ё', 'е'))
    if not words or re.search(r'\b(?:чтобы вернуться|нажми стрелочк\w*)\b', value):
        return False
    if all(word in {"ага", "угу", "ого", "да", "нет", "мм", "ясно"} for word in words):
        return False
    if len(words) >= 3 and any(prompt[i:i+len(words)] == words for i in range(len(prompt))):
        return False
    # A young child often answers with just a noun, e.g. «Машинки!».
    # The caller already proved this voice continued beyond the exact natural
    # terminal of an owned, exactly dispatched prompt. Admit a reviewed public subject as
    # speech, not a provisional command. A word from that very prompt (including
    # its recognized inflection) must still be rejected as possible echo.
    if len(words) == 1 and words[0] == value:
        from .public_chat_topics import PUBLIC_NOUNS
        label = _public_subject(value)
        subjects = PUBLIC_NOUNS | {'космос', 'океан', 'машины', 'машинки', 'звери', 'животные'}
        if label in subjects and label not in {'игры', 'сказки', 'истории', 'помощь'}:
            prompt_labels = {_public_subject(word) for word in prompt}
            return value not in prompt and label not in prompt_labels
    # Only a reply-shaped choice or self-authored topic can bridge a
    # prompt seam. The subject is open vocabulary; a formally addressed
    # conversation nearby does not turn into an answer even without morphology.
    reply = re.fullmatch(
        r"(?:я )?(?:хочу|хотел[аи]?) (?:рассказать|поговорить) (?:о|об|про) .+"
        r"|(?:мне нрав(?:ится|ятся)|я люблю|у меня (?:дома )?есть) .+"
        r"|(?:о|об|про|на|в) [а-я0-9-]+(?: [а-я0-9-]+){0,4}",
        value)
    from difflib import SequenceMatcher
    # A complete discussion request may have a multiword subject outside
    # the public naming dictionary. Admit it as a turn, never as an action.
    topic = _declared_topic(text)
    explicit_topic = (topic and not _PAST_OR_NEG_RE.search(topic) and not _DESIRE_CUE_RE.search(topic)
                      and re.fullmatch(r"[а-яa-z-]+(?: [а-яa-z-]+){0,4}", topic))
    return bool((reply or explicit_topic or _greeted_personal_account(text)) and words != prompt
        and SequenceMatcher(a=words, b=prompt, autojunk=False).ratio() < .75)


def bare_attention_requested(text):
    return bool(re.fullmatch(r'\s*(?:мишка|здоровяк)[\s,.!?:…]*', str(text or ''), re.I))


def explicit_root_requested(text):
    value = command_text(text)
    return value is not None and bool(re.fullmatch(
        r'(?:главное меню|в главное меню|(?:открой|покажи) главное меню|'
        r'(?:вернись|верни меня|вернемся|давай вернемся|хочу вернуться|я хочу вернуться) в главное меню|'
        r'(?:я )?хочу в главное меню)', value))


def game_exit_requested(text):
    """Current refusal/completion of this game, not a cut-off transcript."""
    value = command_text(text)
    if value is not None:
        value = re.sub(r'^(?:(?:да|ну|все)[,\s]+)+', '', value)
    return value is not None and bool(re.fullmatch(
        r'(?:(?:я )?(?:же )?(?:больше )?(?:не хочу|не буду|не надо|не нужно)(?: больше)?'
        # Admit a real «играть» stem or its clipped, devoiced final «ик»
        # already covered by the game refusal contract. A lone conjunction,
        # preposition or unrelated ASR fragment cannot choose the current game.
        r'(?: (?:иг(?:р(?:а(?:т(?:ь)?)?)?)?|ик|игру|игры|поиграть|(?:в )?эту игру|я))?|'
        r'стоп(?: игра| играть)?|хватит(?: играть| игры| этой игры)?|мне хватит|'
        r'(?:давай(?:те)? )?закончим(?: игру| играть)?|'
        r'закончить игру|останови игру|выйди из игры|выйти(?: из игры)?|'
        r'давай в меню|вернись в меню|(?:мне )?надоело(?: играть)?|'
        r'(?:я )?устал[аи]? играть|'
        r'назад|вернись назад|вернемся назад|(?:я )?хочу выйти(?: из игры)?|'
        r'(?:верни меня |вернись |давай вернемся )?в (?:главное )?меню)', value))


def game_to_stories_requested(text):
    """A positive change of activity, not a word-game answer or story mention."""
    value = command_text(text)
    if not value:
        return False
    value = re.sub(r'^все(?:[,.!…]+\s*|\s+)', '', value)
    positive = (
        r'(?:(?:я )?хочу(?: лучше)?|(?:давай(?:те)? )?(?:лучше|теперь)) '
        r'(?:(?:послушать|слушать) )?(?:сказку|сказки|историю|истории)'
        r'|давай(?:те)? (?:послушаем|включим) (?:сказку|сказки|историю|истории)'
    )
    # A whole, affirmative request for a different activity is sufficient in
    # an active game: «Давай лучше сказку», «Хочу послушать сказку».
    if re.fullmatch(positive, _normalize_colloquial(value.removeprefix('а '))):
        return True
    pair = re.fullmatch(r'(.+?)(?:[,.;!…]+\s*|\s+а\s+)(.+)', value)
    if pair is None:
        pair = re.fullmatch(r'(.+)\s+((?:я )?хочу .+|давай(?:те)? .+)', value)
    if not pair or not game_exit_requested(pair[1]):
        return False
    second = _normalize_colloquial(pair[2].removeprefix('а '))
    return bool(re.fullmatch(positive, second))


def mishka_addressed(text):
    """Use only the explicit vocative, never infer an addressee from a keyword."""
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split())
    return bool(re.match(r'^(?:мишка|здоровяк)(?:\s|[,!:.?…]|$)', value)
                and not _REPORTED_SPEECH_RE.match(value))


# A whole greeting to a third party, not a general name or word blacklist.
# Nothing here infers a speaker from a patient's identity, voice or location.
_HELLO_OTHER = r"(?:здравствуй(?:те)?|привет(?:ик)?|добрый (?:день|вечер)|доброе утро)"
_SOCIAL_CHECK = (
    r"(?:как (?:ты|вы)(?: поживае(?:шь|те))?|как (?:у (?:тебя|вас) )?дела|"
    r"как дела у (?:тебя|вас)|как (?:твои|ваши) дела|как поживае(?:шь|те))"
)
_NAMED_GREETING = re.compile(
    rf"(?:(?:о|ой|а) )?{_HELLO_OTHER} "
    rf"(?P<first>[а-я]{{2,32}})(?: (?P<patronymic>[а-я]{{3,40}}))?"
    rf"(?: {_SOCIAL_CHECK}){{1,2}}"
)
# A check-in without a greeting needs *both* a first name and a
# patronymic. Never take a child's ambiguous "Ира, как дела?" away.
_FORMAL_CHECK_IN = re.compile(
    rf"(?P<first>[а-я]{{2,32}}) (?P<patronymic>[а-я]{{3,40}})"
    rf"(?: {_HELLO_OTHER})?(?: {_SOCIAL_CHECK}){{1,2}}"
)
_NAMED_CALL = re.compile(r"(?P<first>[а-я]{2,32}) (?:иди(?:те)? сюда|подойди(?:те)? сюда)")


def named_other_address(text):
    """Closed, explicit addressee + greeting or physical approach request.

    A name, a greeting, an unmatched longer utterance or an uncertain parse
    cannot take the child's turn away. No new dependency without morphology.
    """
    raw = str(text or '')
    if not raw or len(raw) > 160:
        return False
    value = re.sub(r"[\s,.:;!?…—–]+", " ", raw.casefold().replace("ё", "е")).strip()
    match = (_NAMED_GREETING.fullmatch(value) or _FORMAL_CHECK_IN.fullmatch(value)
             or _NAMED_CALL.fullmatch(value))
    if not match or match["first"] in {"мишка", "миша", "мишенька", "здоровяк", "медведь", "медвежонок"}:
        return False
    patronymic = match.groupdict().get("patronymic")
    from .word_game import _morphology
    try:
        morph = _morphology()
        if morph is None:
            return False
        def recognized(token, category):
            return any(p.is_known and category in p.tag and p.tag.case == "nomn"
                       for p in morph.parse(token))
        return recognized(match["first"], "Name") and (
            not patronymic or recognized(patronymic, "Patr"))
    except (ImportError, OSError, ValueError, AttributeError):
        return False


def addressed_elsewhere(text):
    """Only explicit other addressees; no speaker identity inference from text."""
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split())
    return bool(_REPORTED_SPEECH_RE.match(value) or re.match(
        r'^(?:мам[а]?|пап[а]?|бабушк[а]?|дедушк[а]?|доктор|врач|ребята)'
        r'(?:\s*[,!:]|\s+(?:послушай|смотри|скажи|включи|покажи|я|а)\b)', value))


_TURN_ADDRESS = r"(?:мишка|здоровяк)"
_ATTENTION_CALL = re.compile(
    rf"(?:(?P<call>ой|ого|о|ну|эй|алло|слушай|подожди) )?(?P<who>{_TURN_ADDRESS})"
    r"(?P<again>(?: (?:ну |эй )?(?P=who)){0,3})(?: (?P<body>.+))?"
)
_CHECK_IN = re.compile(
    r"(?:ты )?(?:тут|здесь|на месте|меня (?:слышишь|слушаешь)|(?:слышишь|слушаешь)(?: меня)?)"
)


def spoken_turn(text):
    """Normalize one bounded input for closed, full-turn matches only."""
    raw = str(text or "")
    if not raw or len(raw) > 240:
        return ""
    return " ".join(re.sub(r"[,;:.!?…—–]+", " ", raw.casefold().replace("ё", "е")).split())


def direct_call(value):
    """Return (addressed, repeated or checking in, remainder).

    A passing reference, a name inside reported speech, or a list is not
    a wake request. The caller must still match the entire remainder.
    """
    match = _ATTENTION_CALL.fullmatch(value)
    if not match:
        return False, False, value
    body = match["body"] or ""
    if _CHECK_IN.fullmatch(body):
        return True, True, ""
    return True, bool(match["again"] or match["call"] in {"ну", "эй", "алло"}), body


def explicit_attention(text):
    called, definite, body = direct_call(spoken_turn(text))
    return called and definite and not body


_FAREWELL = re.compile(
    rf"(?:(?:спасибо|{_TURN_ADDRESS}|все|ладно|ну) ){{0,4}}"
    r"(?:(?:(?:я )?(?:устала?|пойду|побежала?)|мне (?:уже )?пора(?: идти)?) )?"
    r"(?:пока(?:[ -]+пока)?|до свидания|до встречи|до скорого)"
    rf"(?: (?:{_TURN_ADDRESS}|спасибо|пожалуйста)){{0,2}}"
)
_DIRECT_PLEA = (
    rf"(?:{_TURN_ADDRESS} )?(?:пожалуйста )?"
    r"(?:мне (?:пожалуйста )?(?:сейчас |очень |срочно )?"
    r"(?:нужна помощь(?: взрослого)?|помощь нужна)|помоги(?:те)? мне)"
    r"(?: пожалуйста)?"
)
_PLEA_AND_TURN = re.compile(
    rf"(?:(?P<before>.{{1,160}}?) (?:и |но )?{_DIRECT_PLEA}|"
    rf"{_DIRECT_PLEA} (?:и )?(?P<after>.{{1,160}}))"
)


def dialogue_farewell(text: str) -> bool:
    """Only a whole goodbye. Never a quote, a time clause or a model tag."""
    return bool(_FAREWELL.fullmatch(spoken_turn(text)))


def explicit_call_with_plea(text):
    """The remaining *entire* turn must be a farewell, wake, floor request or addressed control question.

    This cannot grant navigation and cannot match a quote, a negation,
    an example, a past event or a request for help using a control.
    """
    value = spoken_turn(text)
    pair = _PLEA_AND_TURN.fullmatch(value)
    if pair:
        other = pair["before"] or pair["after"]
    else:
        from .help_commands import summon_companion
        other = summon_companion(value)
        if not other:
            return False
    if _FAREWELL.fullmatch(other) or explicit_attention(other) or dialogue_hold_floor(other):
        return True
    if pair and pair["before"]:
        # The vocative between two complete requests can belong to either.
        # Recheck the floor request with the actual intervening word.
        address = re.match(rf" {_TURN_ADDRESS} ", value[pair.end("before"):])
        if address and dialogue_hold_floor(other + address[0]):
            return True
    # After a question about an actual button, a bare "помоги мне"
    # can ask for guidance. Do not turn the question itself into proof
    # that the child needs a person; a separate personal need still wins.
    if pair and not re.search(r"\b(?:нужна помощь|помощь нужна)\b", value):
        return False
    from .menu_questions import parse_menu_question
    question = parse_menu_question(other)
    # An explicit summons needs no extra wake word; mere explanations do.
    return bool(question and (question.kind == "addressed" or
                              (not pair and question.kind == "question")))


def menu_help_requested(text):
    value = command_text(text)
    if not value:
        return False
    if value == 'подскажи':
        return True
    value = re.sub(r'^(?:подскажи|скажи|расскажи)(?: мне)?[, ]+', '', value)
    return bool(re.fullmatch(
        r'(?:повтори(?: меню| варианты| еще раз)?|повторить меню|еще раз|'
        r'что(?: здесь| тут)? (?:есть|доступно|можно(?: выбрать)?)|'
        r'какие(?: здесь| тут| у тебя)?(?: есть)? (?:варианты|игры|сказки|истории|занятия)|'
        r'какие (?:варианты|игры|сказки|истории|занятия)(?: здесь| тут| у тебя)? есть|'
        r'во что(?: здесь| тут| у тебя)?(?: можно)? поиграть)', value))


def navigation_intent(text, *, mode=None, descriptor=None):
    """Return an intent only; canonical ownership and safety still authorize it."""
    from .menu_content import strip_self_correction
    cleaned_raw = strip_self_correction(str(text or ''))
    value = command_text(cleaned_raw)
    if not value:
        return None
    value = _normalize_colloquial(value)
    if not value:
        return None
    if (mode in ROOT_MODES | MENU_MODES | STORY_MODES | {'game_active', 'bear_dialogue', 'support_intake'}
            and explicit_root_requested(text)):
        return 'open_root_menu'
    if mode == 'game_active' and game_to_stories_requested(text):
        return 'game_to_stories'
    if mode == 'game_active' and game_exit_requested(text):
        return 'stop_game'
    if mode in STORY_MODES or mode is None:
        story_value = re.sub(r'^(?:(?:ну|да|все)[,\s]+)+', '', value)
        if re.fullmatch(r'(?:пауза|(?:поставь|поставить)(?: сказку| историю)?(?: на)? паузу|'
                            r'можно паузу|на паузу|приостанови(?: сказку| историю)?|'
                            r'(?:давай(?:те)? )?(?:сделаем|сделать) паузу|давай(?:те)? на паузу)', story_value):
            return 'pause_story' if mode in STORY_PLAYING_MODES or mode is None else None
        if re.fullmatch(r'(?:(?:помоги |(?:давай(?:те)?|можно(?: мне)?|(?:я )?хочу) )?'
                            r'(?:продолжи|продолжить|продолжим|возобнови|возобновить|возобновим)'
                            r'(?: сказку| историю)?|дальше|давай дальше|продолжай(?: сказку| историю)?)', story_value):
            return 'resume_story' if mode in {'story_paused', None} else None
        if re.fullmatch(r'(?:стоп|остановись|хватит(?: слушать| сказки| истории)?|'
                        r'(?:выключи|останови|отмени)(?: сказку| историю)?|'
                        r'(?:закончить|закончи|(?:давай(?:те)? )?закончим)(?: сказку| историю)|'
                        r'(?:я )?(?:больше )?(?:не хочу|не буду)(?: больше)? '
                        r'(?:(?:сказку|историю) слушать|слушать(?: сказку| историю)?|продолжать (?:сказку|историю)|(?:эту )?(?:сказку|историю))|'
                        r'(?:мне )?надоело слушать(?: сказку| историю)?|отмена)', story_value):
            return 'stop_story'
        if (mode in STORY_MODES and re.fullmatch(
                r'(?:назад|вернись назад|вернемся назад|(?:я )?хочу выйти|выйти|выйди|'
                r'(?:вернись|верни меня)?\s*в (?:главное )?меню)', story_value)):
            return 'stop_story'
    # Repeat the first menu cue, or choose its clinic item once inside 4.
    if mode in {'root_menu', 'menu_ready', 'support_menu'} and re.fullmatch(
            r'(?:(?:я )?хочу )?узнать о клинике', value):
        return 'menu_select_1' if mode == 'support_menu' else 'open_support_menu'
    if mode in MENU_MODES:
        if mode == 'game_menu' and game_exit_requested(text):
            return 'menu_back'
        if re.fullmatch(r'(?:назад|отмена|вернись назад|вернемся назад|выйти|выйди|(?:я )?хочу выйти|'
                        r'(?:вернись |верни меня )?в (?:главное )?меню)', value):
            return 'menu_back'
        if mode == 'support_menu':
            # In section 4, "what is here?" asks about the clinic. Explicit
            # requests to list options still belong to the current chooser.
            if re.fullmatch(r'(?:расскажи(?: мне)? )?(?:о клинике|про клинику)|'
                            r'что (?:здесь|тут|в клинике) есть|что есть в клинике', value):
                return 'menu_select_1'
            if value in {'как сказать что нужно', 'как сказать, что нужно', 'как сказать о просьбе'}:
                return 'menu_select_2'
            if value in {'как задать вопрос', 'как спросить'}:
                return 'menu_select_3'
        if menu_help_requested(text):
            return 'menu_repeat'
        if mode == 'schedule_weather' and re.fullmatch(
                r'(?:(?:покажи|расскажи|открой|скажи)(?: мне)? )?(?:мое )?расписание(?: на сегодня)?', value):
            return 'menu_select_1'
        if (mode == 'personal_story_theme' and isinstance(descriptor, dict)
                and descriptor.get('scene') == mode
                and 6 in descriptor.get('buttons', ())):
            target = r'(?:(?:придумать|придумай)(?: новую)?(?: сказку| историю)?|(?:своя|свою|индивидуальная|индивидуальную) (?:сказка|сказку|история|историю))'
            if (re.fullmatch(r'(?:кнопк[ау] |номер )?(?:6|шесть|шестая|шестую)', value)
                    or re.fullmatch(r'(?:(?:покажи|открой|давай) )?' + target, value)):
                return 'menu_select_6'
        if (isinstance(descriptor, dict) and descriptor.get('scene') == mode
                and type(descriptor.get('page_count')) is int and descriptor['page_count'] > 1
                and isinstance(descriptor.get('buttons'), (list, tuple)) and 6 in descriptor['buttons']
                and re.fullmatch(r'(?:дальше|следующая страница|следующие варианты|'
                                 r'покажи (?:еще|следующую страницу|следующие варианты))', value)):
            return 'menu_next'
        from .menu_content import catalogue_slot
        slot = (catalogue_slot(text, descriptor)
                if isinstance(descriptor, dict) and descriptor.get('scene') == mode else None)
        if slot is not None:
            return f'menu_select_{slot}'
    if mode in ((CROSS_NAV_MODES | {'bear_dialogue'}) - {'schedule_weather'}) and not menu_help_requested(text):
        from .clinic_content import direct_conversation_intent
        conversation = direct_conversation_intent(value)
        if conversation and (conversation != 'ask_mishka_now' or mode != 'bear_dialogue'):
            return conversation
    if mode in CROSS_NAV_MODES:
        if mode in ROOT_MODES | MENU_MODES and menu_help_requested(text):
            return 'menu_repeat'
        # Normalize complete polite requests; the target still needs a full match.
        value = re.sub(r'^(?:я )?(?:бы хотел[а]?|хотел[а]? бы|хотелось бы) ', 'хочу ', value)
        polite = re.fullmatch(r'(?:ты )?можешь(?: мне)? (включить|рассказать|открыть|показать|запустить)(?: мне)? (.+)', value)
        if polite:
            value = {'включить': 'включи', 'рассказать': 'расскажи', 'открыть': 'открой',
                     'показать': 'покажи', 'запустить': 'запусти'}[polite[1]] + ' ' + polite[2]
        value = re.sub(r'\bсказочк([ауи])\b', r'сказк\1', value)
        if mode in ROOT_MODES:
            from .menu_content import numbered_choice
            number = numbered_choice(text)
            if number is not None:
                return {1: 'open_game_menu', 2: 'open_fixed_story_menu',
                        3: 'open_personal_story_theme', 4: 'open_support_menu',
                        5: 'open_wellbeing_check', 6: 'open_bear_dialogue',
                        7: 'open_schedule_weather'}[number]
        choices = (
            ('open_game_menu', r'(?:игры|меню игр|играть|поиграть|поиграем|давай(?:те)? (?:играть|поиграем|сыграем)(?: в (?:(?:какую-нибудь|любую) )?игру| во что[- ]нибудь)?|(?:я )?хочу (?:играть|поиграть|сыграть)(?: в (?:(?:какую-нибудь|любую) )?игру)?|можно(?: мне)? (?:поиграть|сыграть)(?: в игру)?|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем|запусти|запустим)(?: мне)? (?:игры|меню игр))'),
            ('open_personal_story_theme', r'(?:(?:новые|авторские) (?:сказки|истории)|новая (?:сказка|история)|новую (?:сказку|историю)|(?:я )?хочу (?:новую|авторскую) (?:сказку|историю)|(?:расскажи|сочини|придумай)(?: мне)? новую (?:сказку|историю)|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем|запусти|запустим)(?: мне)? (?:новые|авторские) (?:сказки|истории))'),
            ('open_fixed_story_menu', r'(?:сказки|меню сказок|записанные сказки|выбор сказок|(?:я )?хочу (?:(?:послушать|слушать) )?(?:записанную )?(?:сказку|сказки|истории)|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем)(?: мне)? (?:меню сказок|сказки|записанные сказки|выбор сказок)|(?:давай(?:те)? )?(?:послушаем|включи|включим|расскажи)(?: мне)? сказку)'),
            ('open_bear_dialogue', r'(?:(?:поговорим|поболтаем|давай(?:те)? (?:поговорим|поболтаем|общаться)|(?:я )?хочу (?:поговорить|поболтать|пообщаться))(?: с тобой| с мишкой)?|поговори со мной|(?:открой|включи) (?:разговор|болталку)|болталка)'),
            ('open_support_menu', r'(?:расскажи или спроси|рассказать или спросить|меню вопросов|клиника и полезные фразы)'),
            ('open_wellbeing_check', r'(?:проверь(?: мое)? самочувствие|проверка самочувствия|поговорим о самочувствии)'),
            ('open_schedule_weather', r'(?:мой день|расписание|(?:давай(?:те)? )?(?:открой|откроем|покажи|покажем|включи|включим)(?: мне)? (?:мой день|расписание))'),
            ('help_request', r'(?:помоги(?: мне)?|помощь|мне нужна помощь)'),
        )
        for intent, pattern in choices:
            if re.fullmatch(pattern, value):
                return intent
        if mode in ROOT_MODES and re.fullmatch(r'(?:меню|(?:вернись |верни меня |открой |покажи )?(?:главное )?меню|в (?:главное )?меню)', value):
            return 'return_to_menu'
        # Talking about an activity does not request its catalogue. Exact controls above still win.
        if discussion_requested(text):
            return 'open_bear_dialogue' if mode in ROOT_MODES | MENU_MODES else None
        from .activity_requests import _StoryCatalogueView, current_request_evidence
        from .game_engine import IMMERSIVE_GAME_SPECS
        from .menu_content import catalogue_choice
        root_scope = mode in ROOT_MODES
        stories_view = _StoryCatalogueView()
        named_game = (catalogue_choice(cleaned_raw, 'game_menu', '3-5', game_specs=IMMERSIVE_GAME_SPECS,
                                       dialogue_context=root_scope)
                      if current_request_evidence(cleaned_raw, 'offer_game') else None)
        named_story = (catalogue_choice(cleaned_raw, 'fixed_story_menu', '3-5', stories=stories_view,
                                        dialogue_context=root_scope)
                       if (current_request_evidence(cleaned_raw, 'play_story') or '?' not in cleaned_raw) else None)
        # Keep the named choice ahead of the generic category shortcut.
        # In the current menu, _scene_menu_answer still verifies the actual item.
        if named_game is not None and named_story is None:
            return 'play_named_game'
        if named_story is not None and named_game is None:
            return 'play_named_story'
        general = None if mode == 'personal_story_theme' else _general_activity_intent(value)
        if general == 'open_schedule_weather' and mode == 'schedule_weather':
            general = None
        if general is not None:
            return general
    if mode == 'wellbeing_check' and re.fullmatch(
            r'(?:повтори(?: вопрос| еще раз)?|еще раз|что ты спросил|не расслышал[а]?|не услышал[а]?)', value):
        return 'wellbeing_repeat'
    # Conversation's existing full-utterance exit authority stays the authority;
    # ordinary activity mentions still go through validated offers, not here.
    if mode in {'bear_dialogue', 'support_intake'}:
        if re.fullmatch(r'(?:помоги(?: мне)?|помощь|мне нужна помощь)', value):
            return 'help_request'
        from .s2s import dialogue_exit_requested
        if (mode == 'bear_dialogue' and dialogue_farewell(text)) or dialogue_exit_requested(text):
            return 'return_to_menu'
    return None
