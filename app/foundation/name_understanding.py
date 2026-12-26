"""Bounded name-question intent and an explicit reversed naming cue; no identity authority."""
from __future__ import annotations

import re


_ADDRESS = r"(?:мишка|здоровяк|медведь|медвежонок)"
_NAME_WORD = r"[A-Za-zА-Яа-яЁё]+(?:-[A-Za-zА-Яа-яЁё]+)*"
NAME_ANSWER_MODES = frozenset({"root_menu", "menu_ready", "bear_dialogue", "exhibition_name_question",
    "exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_selection"})


# ASR often puts a sentence boundary after a greeting or an explicit
# address. A closed greeting prefix may precede an existing self-name cue;
# do not erase arbitrary prior speech, question marks, or a bare name.
# Share only the existing exact uncertain ASR cue vocabulary with the
# short-slot parser. A greeting boundary cannot license approximate new
# cue words, and a known distorted cue still requires confirmation.
GARBLED_NAME_CUE_TOKENS = frozenset({
    "мизут", "мезут", "мязут", "мзут",
    "мизовут", "мезовут", "мязовут", "мнязовут", "минязовут", "миназовут",
    "менязову", "менязут", "минязут", "менязвт", "меназовут",
})
_KNOWN_GARBLED_CUE = "|".join(sorted(GARBLED_NAME_CUE_TOKENS, key=lambda x: (-len(x), x)))
_SELF_GREETING = rf"(?:привет(?:ик)?|здравствуй(?:те)?|хай|алло|добр(?:ое|ый)\s+(?:утро|день|вечер)|{_ADDRESS})"
_PUNCTUATED_SELF_GREETING = re.compile(
    rf"^(?:{_SELF_GREETING}(?:[\s,;:.!…—–-]+)){{1,4}}"
    rf"(?=(?:(?:меня\s*зовут|мо[её]\s+имя|зови\s+меня|это\s+я|я)\b|"
    rf"(?:{_KNOWN_GARBLED_CUE})\b[\s,.;:…—–-]+[А-Яа-яЁёA-Za-z]))", re.I)


def punctuated_self_name_reply(value: str) -> str | None:
    """Only strip closed greeting/vocative sentence boundaries before a self cue.

    This is syntax normalization for an already admitted name reply, not
    identity proof. The full original utterance still meets the existing
    quote, report, conflicting-speaker, safety and confidence policies.
    """
    text = " ".join(str(value or "").split())
    if not text or len(text) > 320 or any(c in text for c in '"«»“”‘’\x27⟪⟫' + chr(96)):
        return None
    match = _PUNCTUATED_SELF_GREETING.match(text)
    if not match or not any(c in match[0] for c in '.!…'):
        return None
    return text[match.end():]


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


# Project just the visitor's own bounded declaration.  This is not a free
# search for a name-like token; an unknown lead-in gives no new authority.
_NAME_TOKEN = r"[А-Яа-яЁёӀӏA-Za-z]+(?:[‐‑-][А-Яа-яЁёӀӏA-Za-z]+){0,2}"
_OWN_CUE = re.compile(r"\b(?:меня\s+зовут|мо[её]\s+имя|зови\s+меня)\b", re.I)
_REPORTED = re.compile(
    r"\b(?:скаж(?:и|ите)|повтори(?:те)?|прочитай(?:те)?|запиши(?:те)?|попроси(?:те)?|"
    r"скаж[еу]\w*|говор(?:ит|ил|ят|ить|ишь|и|ю)\w*|сказа\w*|спрос\w*|попрос\w*|"
    r"прочита\w*|написа\w*|представ\w*|притвор\w*|будто|если|пусть|цитат\w*|"
    r"как\s+меня\s+зовут|назови|помнишь|знаешь|или|кто-то)\b", re.I)
def reported_name_reply(value: str) -> bool:
    """Existing report/explanation words are not the visitor's own new name."""
    return bool(_REPORTED.search(value) or re.search(
        r"\b(?:для примера|в качестве примера|это (?:пример|цитата))\b", value, re.I))


_AGE_WORD = r"(?:\d{1,3}|один|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|одиннадцать|двенадцать)"
_FILL = r"(?:ну|э+|э-э(?:-э)?|эм+|мм+|м-м(?:-м)?|это|вот)"
_DETAIL = re.compile(
    rf"(?:мне(?:\s+уже)?\s+{_AGE_WORD}(?:\s+с половиной)?(?:\s+(?:год|года|лет))?|"
    rf"я\s+(?:учусь\s+)?в\s+(?:первом|втором|третьем|четв[её]ртом)\s+классе|"
    rf"(?:я\s+)?(?:люблю|обожаю|играю|рисую|собираю|умею)\s+(?:{_NAME_TOKEN}\s+){{0,4}}{_NAME_TOKEN}|"
    rf"у\s+меня\s+(?:есть\s+)?(?:брат|сестра|кот|щенок|собака|кошка|друг|подруга|братишка|сестр[её]нка)|"
    rf"(?:(?:моего|мою)\s+)?(?:брата|сестру|друга|подругу|маму|папу|его|е[её])\s+зовут\s+{_NAME_TOKEN}|"
    rf"(?:мой|моя)\s+(?:брат|сестра|друг|подруга|мама|папа)\s+{_NAME_TOKEN}|"
    rf"зовут\s+(?:его|е[её])\s+{_NAME_TOKEN}|"
    rf"(?:сегодня\s+)?я\s+(?:приехал[аи]?|приш[её]л|пришла)\s+с\s+(?:мамой|папой|бабушкой|дедушкой))", re.I)


# Only on the identity path: these details cannot license an operator
# request, set an age or tell us anything about an individual visitor.
_FIRST_VISIT = r"(?:(?:я|мы) (?:тут |здесь |в клинике )?(?:впервые|(?:в )?первый раз))"
_VISIT_DETAIL = re.compile(
    rf"(?:мне (?:вот |ну |сейчас |целых )?(?:уже )?{_AGE_WORD}(?: с половиной)?(?: год(?:а|ик(?:а|ов)?)?| лет)?|"
    rf"у меня (?:есть )?{_AGE_WORD} (?:собаки|собак|кошки|кошек|кот(?:а|ов)|"
    r"щенк(?:а|ов)|брат(?:а|ьев)|сестры|сест[её]р)|"
    r"я (?:сейчас )?в (?:клинике|поликлинике|больнице|кабинете|школе|садике))")


# A visitor can name an accompanying person or mention school before
# answering. An entire, first-person clause is *context* only: it cannot
# identify a visitor, set an age or request help on its own.
_TOGETHER = r"(?:мамой|папой|бабушкой|дедушкой|братом|сестрой|тетей|дядей|родителями)"
_HERE = r"(?:(?:сейчас|здесь|тут|сегодня|сюда) )?"
_SCHOOL = r"в (?:школу|садик|детский сад)"
_ATTEND = r"(?:(?:еще|пока|уже) )?(?:не )?"
_COMPANY = rf"с {_TOGETHER}(?: и {_TOGETHER})?"
_COMPANION_NAME = rf"(?:\s+(?!(?:меня|зовут|имя|зови|а|и|но|мне|мы|я|тут|здесь|сейчас|сегодня|помоги|нужна|приш[её]л|пришла|пришли)\b){_NAME_TOKEN})?"
_WITH_COMPANION = re.compile(
    rf"(?:{_HERE}я {_HERE}(?:(?:пришел|пришла|приехала?) )?{_COMPANY}|"
    rf"{_HERE}мы {_HERE}(?:(?:пришли|приехали) {_COMPANY}|{_COMPANY}(?: (?:пришли|приехали))?)|"
    r"со мной (?:мама|папа|бабушка|дедушка|брат|сестра|тетя|дядя|родители))"
)
_VISITOR_CONTEXT = re.compile(
    rf"(?:{_WITH_COMPANION.pattern}|{_FIRST_VISIT}|(?:я )?{_ATTEND}хожу {_SCHOOL}|(?:я {_SCHOOL}|{_SCHOOL}(?: я)?) {_ATTEND}хожу|"
    rf"(?:я )?{_ATTEND}учусь в школе|(?:я в школе|в школе(?: я)?) {_ATTEND}учусь)"
)


# Additional arrival details licensed only by an explicit self-introduction.
# Do not share these projections with age, Help, or general intent matching.
_ARRIVAL_SITE = r"(?:сюда|в (?:эту )?(?:клинику|поликлинику|больницу|кабинет)|к врачу)"
_ARRIVAL_PLACE = r"(?:тут|здесь|в (?:этой )?(?:клинике|поликлинике|больнице|кабинете))"
_ARRIVAL_FIRST_PERSON = r"(?:я (?:(?:сегодня|только что) )?(?:пришел|пришла|приехала?)|мы (?:(?:сегодня|только что) )?(?:пришли|приехали))"
_ARRIVAL_COMPANY = rf"(?:вместе )?с {_TOGETHER}{_COMPANION_NAME}(?: и {_TOGETHER}{_COMPANION_NAME})?"
_AT_FIRST_VISIT = r"(?:впервые|(?:в )?первый раз)"
_OWN_AGE_FRAGMENT = rf"мне (?:уже )?{_AGE_WORD}(?: с половиной)?(?: год(?:а|ик(?:а|ов)?)?| лет)?"
_OWN_ARRIVAL = re.compile(
    rf"(?:ой )?(?:{_ARRIVAL_FIRST_PERSON}(?: {_ARRIVAL_SITE})? {_ARRIVAL_COMPANY}|"
    rf"{_ARRIVAL_SITE} {_ARRIVAL_FIRST_PERSON} {_ARRIVAL_COMPANY}|"
    rf"{_ARRIVAL_COMPANY} (?:(?:я (?:сюда |сегодня )?(?:пришел|пришла|приехала?))|"
    rf"(?:мы (?:сюда |сегодня )?(?:пришли|приехали)))(?: {_ARRIVAL_SITE})?|"
    rf"(?:я|мы) {_ARRIVAL_PLACE} {_ARRIVAL_COMPANY}|"
    rf"(?:я|мы) {_ARRIVAL_COMPANY}|"
    rf"(?:я|мы) {_AT_FIRST_VISIT} {_ARRIVAL_PLACE}(?: {_ARRIVAL_COMPANY})?|"
    rf"(?:я|мы) {_ARRIVAL_PLACE} {_AT_FIRST_VISIT}(?: {_ARRIVAL_COMPANY})?)"
    rf"(?: {_OWN_AGE_FRAGMENT})?"
)


_VISIT_COMPANION = rf"(?:{_WITH_COMPANION.pattern}|{_FIRST_VISIT})"
_COMPANION_PAIR = re.compile(
    rf"(?:{_VISIT_COMPANION} (?:и )?(?P<after>.{{1,160}})|"
    rf"(?P<before>.{{1,160}}?) (?:и )?{_VISIT_COMPANION})"
)


def accompanied_turn(words: str) -> str | None:
    """Other half of a normalized two-part turn; never remove arbitrary context."""
    pair = _COMPANION_PAIR.fullmatch(words)
    return (pair["before"] or pair["after"]) if pair else None


def visitor_context(clause: str) -> bool:
    """Match one complete companion/education detail, never a substring."""
    return bool(_VISITOR_CONTEXT.fullmatch(clause.casefold().replace("ё", "е")))


def _own_arrival(clause: str) -> bool:
    return bool(_OWN_ARRIVAL.fullmatch(clause.casefold().replace("ё", "е")))


def visit_clauses(text: str, separator: str, *, for_identity: bool = False) -> list[str]:
    """Do not split 'я с мамой и папой' into two independent speakers."""
    parts = []
    for clause in re.split(separator, text):
        pieces = re.split(r"\s+(а|и)\s+", clause)
        parts.append(pieces[0])
        for conjunction, following in zip(pieces[1::2], pieces[2::2]):
            joined = f"{parts[-1]} {conjunction} {following}"
            if conjunction == "и" and (visitor_context(joined.strip())
                                         or (for_identity and _own_arrival(joined.strip()))):
                parts[-1] = joined
            else:
                parts.append(following)
    return parts


def _personal_lead(text: str, *, identity_details: bool = False) -> bool:
    parts = (visit_clauses(text.casefold(), r"[,;.!?…:—–]+", for_identity=True) if identity_details
             else re.split(r"[,;.!?…:—–]+|\s+(?:а|и)\s+", text.casefold()))
    for clause in parts:
        clause = re.sub(rf"^(?:(?:{_FILL}|алло|привет(?:ик)?|{_ADDRESS}|"
                        r"здравствуй(?:те)?|нет|да|спасибо|на самом деле|а|и|но)(?:\s+|$))+", "", clause.strip())
        if not clause or clause in {"я", "меня"} or (identity_details and clause == "ой"):
            continue
        if not _DETAIL.fullmatch(clause) and not (
                identity_details and (_VISIT_DETAIL.fullmatch(clause)
                                      or visitor_context(clause) or _own_arrival(clause))):
            return False
    return True


def _before_own_cue(value: str) -> str:
    """ASR can spell the same seam as 'лет, и ...' or 'лет и ...'.

    Strip only a final conjunction touching a self-introduction cue, not
    content between clauses. Use the same boundary for title rejection.
    """
    return re.sub(r"[\s,;.!?…:—–]+(?:а|и)\s*$", "", value, flags=re.I)


def _indirect_declaration(text: str) -> bool:
    """Joining an interest to a name requires two independent statements.

    ASR can drop the quotes from a title, lyric or example. Do not make
    'я люблю песню [меня зовут ...]' a direct reply to the name prompt.
    A separate age, family detail or ordinary hobby is still allowed.
    """
    cue = _OWN_CUE.search(text)
    if not cue:
        return False
    prefix = text[:cue.start()].casefold()
    activity = re.search(r"\b(?:люблю|обожаю|играю|рисую|собираю|умею)\b", prefix)
    if not activity:
        return False
    body = _before_own_cue(prefix[activity.end():])
    if re.search(r"\b(?:песню|песенку|книгу|книжку|историю|сказку|рассказ|мультфильм|фильм|мультик|фразу)"
                 r"\s+(?:где|как|что|мне|меня|я|мы|он|она|в котор(?:ой|ом))\b", body):
        return True  # Unquoted title or reported first-person line, not a self-introduction.
    if re.search(r"\b(?:где|допустим|"
                 r"песня|песню|песенку|книгу|книжку|мультфильм|мультик|фильм|историю|сказку|"
                 r"рассказ|фразу|пример|название|шутку|слова|цитату|"
                 r"придумывать|повторять|цитировать|произносить|врать)\b[\s,;.!?…]*$", body):
        return True
    return bool(re.search(r"\b(?:что|чтобы|когда|будто|делать вид|например|шутить|"
                          r"(?<!моя )мама|(?<!мой )папа|(?<!моя )бабушка|(?<!мой )дедушка)\b", body)
                or re.search(r"\b(?:про|об|о)\s*$", body))


_OTHER_ROLE = (
    r"(?:папа|папочка|мама|мамочка|отец|мать|т[её]тя|т[её]тушка|дядя|дядюшка|"
    r"брат|братишка|братик|сестра|сестр(?:ичка|[её]нка)|бабушка|бабуля|дедушка|дедуля|"
    r"сын|сынок|дочь|дочка|кузен|кузина|племянни(?:к|ца)|родственни(?:к|ца)|"
    r"друг|подруга|товарищ|приятель(?:ница)?|сосед(?:ка)?|одноклассни(?:к|ца)|"
    r"учитель|учительница|врач|доктор|с[её]стры|братья|родственники|одноклассники|воспитатели)"
)
_RELATION_ADJECTIVE = (
    r"(?:младш(?:ий|ая)|старш(?:ий|ая)|лучш(?:ий|ая)|двоюродн(?:ый|ая)|"
    r"родн(?:ой|ая)|любим(?:ый|ая)|нов(?:ый|ая))"
)
_RELATION_QUALIFIER = rf"(?:{_RELATION_ADJECTIVE}\s+){{0,2}}"
_POSSESSIVE = r"(?:мой|моя|наш|наша|твой|твоя|его|е[её]|их|мамин|мамина|папин|папина)"


def _other_reply(rest: str) -> bool:
    """A second speaker saying 'and me, NAME' is not a correction."""
    return bool(re.match(rf"^(?:а|и)\s+меня\s+{_NAME_TOKEN}(?=$|[.,;:!?…])", rest, re.I))


def guest_names_someone_else(candidate: str) -> bool:
    """Bare answers like «Анна моя мама» name someone else."""
    return bool(
        re.match(r"^(?:брата|сестру|братика|сестр[её]нку|друга|подругу|маму|папу|врача)\b", candidate, re.I)
        or re.match(
            rf"^(?:{_NAME_TOKEN}[\s,;:—–]+)?(?:это\s+)?(?:{_POSSESSIVE}\s+)?"
            rf"{_RELATION_QUALIFIER}(?:{_OTHER_ROLE}|кот|котик|кошка|щенок|собака|п[её]с)"
            r"(?=$|[\s,;:.!?…—–])", candidate, re.I))


def guest_names_caller(first: str) -> bool:
    """«Бабушка меня зовут» can be a call, not a guest declaration."""
    return bool(re.fullmatch(
        rf"{_OTHER_ROLE}|пора|врачи|родители|дети|бабушку|дедушку|знакомые", first, re.I))


def first_person_activity_fallback(value: str) -> bool:
    """The established weak self-clause activity fallback, not name evidence."""
    return bool(re.fullmatch(r"(?:люблю|[а-яё]+(?:аю|яю|ую|юсь)|умею|пою|учу(?:сь)?|хочу|здесь|тут)", value, re.I))


def _not_naming(token: str, rest: str) -> bool:
    """'Меня зовут' also means someone is calling me. Reject a conflicting
    clause *before* projecting long replies down to a synthetic short one.
    Unknown, rare and hyphenated names need no vocabulary entry.
    """
    # Check before projecting away the family member. Otherwise «меня
    # зовут мой брат» can silently turn into a visitor named «Мой».
    if ((rest and re.fullmatch(_POSSESSIVE, token, re.I)
         and not re.match(r"^(?:а|и|но|я|мне|у меня)\b", rest, re.I))
            or (re.fullmatch(_RELATION_ADJECTIVE, token, re.I)
                and re.match(rf"{_RELATION_QUALIFIER}{_OTHER_ROLE}\b", rest, re.I))):
        return True
    # «Меня зовут Лена, а меня Андрей» contains two possible speakers.
    if _other_reply(rest):
        return True
    if token.casefold() in {"как", "ко"} and rest:
        return True  # Comparison, not the supported standalone name homonym.
    if re.fullmatch(
            r"когда|где|куда|откуда|почему(?:-то)?|зачем|кто|какое|какой|"
            r"сегодня|завтра|вчера|очень|никак|простое|сложное|оба|обе|"
            r"повсюду|каждый|обычно|иногда|всегда|тоже|иначе|по-другому|опять|назад|так|"
            r"буд(?:у|ет|ут)|стал[аи]?|забыл[аи]?|помнишь|знаешь|помнил[аи]?|помню|знаю|назов[уи]|"
            r"мальчики|девочки|подруги|учителя|врачи|малыши|доктора|соседи|"
            r"бабушка|дедушка|медсестра|медбрат|т[её]тя|дядя|воспитатель(?:ница)?|"
            r"перв(?:ый|ая)|втор(?:ой|ая)|трет(?:ий|ья)|четв[её]рт(?:ый|ая)|"
            r"(?:пят|девят|десят)(?:ый|ая)|(?:шест|седьм|восьм)(?:ой|ая)|"
            r"(?:двух|тр[её]х|четыр[её]х|пяти|шести|семи|восьми|девяти|десяти)летн(?:ий|яя)|"
            r"(?:подо|ото|за|вы|про|при|у|по)йти|встать|сесть|посидеть|провести|"
            r"ответить|отвечать|забыть|поиграть|рассказать|позвонить|снимать|дышать|принимать|слушать|"
            r"[а-яё]{2,}ться|[а-яё]{2,}(?:овать|евать|ировать)|ждать|стой|погоди|подожди", token, re.I):
        return True
    if rest and re.fullmatch(r"([а-яё])[а-яё]?[‐‑-]\1[‐‑-]\1[а-яё]?", token, re.I):
        return True  # Do not turn a stranded repeated syllable into a hyphenated name.
    words = " ".join(re.sub(r"[ ,;:.!?…—–]+", " ", rest).casefold().split())
    if token.casefold() == "ты" and re.match(r"(?:забыл|помнишь|знаешь|назов[иу])\b", words):
        return True
    if re.match(r"^(?:(?:а|и|но|хотя|ой|вообще|на самом деле|просто)\s+){0,4}"
                r"(?:нет|это (?:неправда|не так|шутка|не я)|"
                r"(?:это )?я (?:просто )?(?:пошутил[а]?|шучу|соврал[а]?|обманул[а]?|ошиб(?:ся|лась))|"
                r"(?:я )?не уверен(?:а)?(?: в (?:этом|имени))?$|"
                r"(?:я )?не знаю(?: своего имени)?$)\b", words):
        return True
    other = re.fullmatch(rf"(?:а|но|хотя)\s+(?:на самом деле\s+|вообще(?:-то)?\s+)?я\s+"
                         rf"(?:на самом деле\s+|вообще(?:-то)?\s+|ведь\s+)?({_NAME_TOKEN})", words, re.I)
    return bool(other and other[1].casefold() != token.casefold()
                and not first_person_activity_fallback(other[1]))


def preferred_alias(text: str) -> str | None:
    """Only a complete request, never a quotation, role, negation or second cue.

    None is not an alias cue; the empty string is a cue without a safe
    candidate. The usual identity and acoustic confidence checks still run.
    """
    match = re.fullmatch(
        rf"(?:(?:{_ADDRESS}|пожалуйста)[ ,]+)?называй(?:те)? меня "
        rf"({_NAME_TOKEN})(?:[, ]+пожалуйста)?[.!?…]*", text, re.I)
    if not match:
        return None
    word = match[1]
    if guest_names_someone_else(word) or re.fullmatch(
            rf"{_ADDRESS}|{_POSSESSIVE}|"
            r"давай|потом|тогда|быстр(?:о|ее|ей)|позже|громче|тише|никогда|"
            r"папой|мамой|врачом|другом|братом|сестрой|доктором|"
            r"помощь|помоги|позови|расскажи|повтори|скажи|зови|"
            r"беда|больно|страшно|плохо|стыдно|неприятно|обидно|"
            r"называй(?:те)?|игнорируй|стоп|всех|без|вместе|сам[ао]?|себе|себя", word, re.I):
        return ""
    from .word_game import _morphology
    try:
        morph = _morphology()
        parses = [p for p in morph.parse(word) if p.is_known and "Abbr" not in p.tag] if morph else []
    except (ImportError, OSError, RuntimeError, ValueError):
        parses = []
    # Non-name instrumental nouns ("котом") and instructions are not a
    # safe nominative. Unknown regional names need no vocabulary entry.
    if parses and all("Name" not in p.tag and (
            p.tag.POS in {"ADVB", "PRED", "COMP", "NPRO", "VERB", "INFN"}
            or (p.tag.POS == "NOUN" and p.tag.case == "ablt")) for p in parses):
        return ""
    return word


# One concrete, independent first-person arrival clause can preface a literal
# name answer. Handles spoken fillers and ASR without punctuation, but does
# not grant arbitrary narration, quoted text, or game roles identity authority.
_SCHOOL_SOURCE = r"(?:из|с) (?:садика|сад[ау]|детского сада|школы|занятий)"
_SCHOOL_RETURN = r"(?:пришел|пришла|вернулся|вернулась|приехала?)"
_SCHOOL_PREFACE = re.compile(
    rf"^(?:(?:ой|а|ну|да|привет|{_ADDRESS})[ ,]+){{0,4}}"
    rf"(?P<subject>я )?(?:(?:вот|только что|сейчас|сегодня|уже|и) ){{0,3}}"
    rf"(?:{_SCHOOL_RETURN} {_SCHOOL_SOURCE}|{_SCHOOL_SOURCE} {_SCHOOL_RETURN})"
    r"(?=$|[ ,;.…])"
)
_SCHOOL_DETAIL = re.compile(
    rf"(?:{_OWN_AGE_FRAGMENT}|(?:я )?(?:(?:вот|и|тут|сейчас|уже) ){{0,3}}"
    rf"(?P<activity>играю|рисую|собираю|сижу|катаюсь)(?: (?P<object>{_NAME_TOKEN}(?: {_NAME_TOKEN}){{0,6}}))?)"
)
# Open verb complements cannot be discarded before a following naming cue.
# For example, «рисую надпись [меня зовут ...]» and «играю за папу ...»
# don't establish that the speaker is introducing themself.
_SCHOOL_DRAW = re.compile(
    r"(?:робот(?:а|ов|ы)?|машин(?:у|ку|ки|ы)|цвет(?:ок|ы)|кот(?:а|ов)|"
    r"дом(?:ик|ики|а)?|ракет(?:у|ы)|солнце|звезд(?:у|ы|очки)|дерев(?:о|ья)|"
    r"круг(?:и)?|карандашами|фломастерами|красками|на бумаге|на листе)"
)
_SCHOOL_DRAW_CLOSED_LABEL = re.compile(
    r"(?:надпись|плакат|вывеску|табличку|буквы|заголовок) "
    r"(?:на бумаге|на листе|на картоне|на доске|карандашом|фломастером)"
)
_SCHOOL_PLAY = re.compile(rf"(?:в|во) (?P<title>{_NAME_TOKEN}(?: {_NAME_TOKEN}){{0,3}}?)"
                          rf"(?: с {_TOGETHER})?")
_SCHOOL_PLAY_ROLE = re.compile(
    r"\b(?:за|как|под|от|вместо|роль|роли|персонаж\w*|"
    r"маму|папу|врача|доктора|учителя|няню|пирата|полицейского|семью|больницу|"
    r"себя|я|мы|он|она)\b"
)


# Known closed activity names need no punctuation. An open game title (like
# an open written label) may itself include the apparent naming cue. Never
# treat an arbitrary «играю в ...» as its own completed assertion.
_SCHOOL_KNOWN_GAME = re.compile(
    r"(?:майнкрафт|minecraft|роблокс|roblox|футбол|баскетбол|волейбол|шахматы|шашки|домино)"
)


def _school_activity_complete(activity: str, complement: str, *, detached_topic: bool) -> bool:
    if activity == "играю":
        if not complement:
            return True
        if detached_topic and re.fullmatch(r"за (?:папу|маму|брата|сестру)", complement):
            return True  # A completed role only allows a separate confirmation.
        game = _SCHOOL_PLAY.fullmatch(complement)
        if not game or _SCHOOL_PLAY_ROLE.search(game["title"]):
            return False
        title = game["title"]
        return bool(_SCHOOL_KNOWN_GAME.fullmatch(title)
                    or (detached_topic and re.fullmatch(rf"игру {_NAME_TOKEN}(?: {_NAME_TOKEN}){{0,2}}", title)))
    if activity == "рисую":
        return (not complement or bool(_SCHOOL_DRAW.fullmatch(complement))
                or (detached_topic and bool(_SCHOOL_DRAW_CLOSED_LABEL.fullmatch(complement))))
    if activity == "собираю":
        return not complement or complement in {"игрушки", "камушки", "конструктор", "пазл", "пазлы", "марки"}
    if activity == "сижу":
        return (not complement or complement in {"на стуле", "на бревне", "на скамейке", "у окна"}
                or bool(re.fullmatch(r"(?:и )?(?:(?:вот|как|так) ){1,4}сижу", complement)))
    if activity == "катаюсь":
        return not complement or complement in {"на роликах", "на велике", "на велосипеде", "на самокате"}
    return False
_SCHOOL_DETAIL_BLOCKED = re.compile(
    r"\b(?:кто|что|где|почему|будто|если|без|не|нет|"
    r"рол\w*|геро\w*|персонаж\w*|называл?а?|назван\w*|"
    r"сказк\w*|истори\w*|рассказ\w*|книж\w*|"
    r"книг\w*|песн\w*|кино|мульт\w*|фраз\w*|притвор\w*|пример\w*|"
    r"подскажи|позови|помоги|помощь|спаси|объясни)\b"
)


def _school_reply_details(raw: str, *, detached_title: bool = False) -> bool:
    # Only whole owned first-person details, optionally the repetition of
    # a verb from the immediately preceding clause: «я и сижу, и вот так сижу».
    raw = raw.casefold().replace("ё", "е").strip(" ,;.!…")
    if not raw:
        return True
    if ":" in raw or "?" in raw or _REPORTED.search(raw) or _SCHOOL_DETAIL_BLOCKED.search(raw):
        return False
    raw = re.sub(r"^(?:а|и|но) ", "", raw)
    parts = re.split(r"[,;.…]+|\s+(?:(?:а|и|но)\s+)?(?=(?:я|мне) )", raw)
    last_activity = ""
    checked = 0
    parts = [part.strip() for part in parts if part.strip()]
    for index, part in enumerate(parts):
        part = re.sub(r"^(?:а|и|но) ", "", part)
        checked += 1
        if checked > 5:
            return False
        detail = _SCHOOL_DETAIL.fullmatch(part)
        if detail:
            last_activity = detail["activity"] or ""
            if last_activity and not _school_activity_complete(
                    last_activity, detail["object"] or "",
                    detached_topic=detached_title and index == len(parts) - 1):
                return False
        elif not (last_activity == "сижу" and
                  re.fullmatch(r"(?:(?:вот|как|так) ){1,4}сижу", part)):
            return False
    return True


def _school_prelude(prefix: str, *, detached_title: bool) -> bool:
    text = prefix.casefold().replace("ё", "е")
    if len(text) > 200:
        return False
    intro = _SCHOOL_PREFACE.match(text)
    if not intro:
        return False
    details = text[intro.end():].strip(" ,;.…")
    # Past tense alone cannot identify the speaker. An omitted "я" needs
    # a complete first-person detail before the explicit naming cue.
    if not intro["subject"] and not details:
        return False
    return _school_reply_details(details, detached_title=detached_title)


def _surname_first_reply(text: str) -> str | None:
    """Reverse only a complete, unambiguous surname + given-name declaration."""
    pair = re.fullmatch(rf"(?:меня зовут|я) ({_NAME_TOKEN}) ({_NAME_TOKEN})[.!…]*", text, re.I)
    if not pair:
        return None
    from .word_game import _morphology
    try:
        morph = _morphology()
        if not morph:
            return None

        def roles(word):
            return {role for part in morph.parse(word) if part.is_known and part.tag.case == "nomn"
                    for role in ("Name", "Surn") if role in part.tag}

        if roles(pair[1]) == {"Surn"} and roles(pair[2]) == {"Name"}:
            return pair[2]
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    # Unknown and ambiguous names keep the usual first-token policy.
    return None


def focused_name_reply(value: str, *, for_identity: bool = True) -> str | None:
    """None keeps the short-slot parser; '' rejects, otherwise one naming cue.

    No transcript or age is returned.  The caller still runs its ordinary
    literal/fragment, confidence and identity policy, after safety.
    """
    if not value or len(value) > 320:
        return None
    text = " ".join(value.split())
    if for_identity:
        short = re.match(rf"^(?:(?:это )?я )?{_NAME_TOKEN}[\s,;:.!…—–]+(.+)$", text, re.I)
        if short and _other_reply(short[1]):
            return ""
        if given := _surname_first_reply(text):
            return "Меня зовут " + given
    alias = preferred_alias(text) if for_identity else None
    if alias is not None:
        if not alias:
            return ""
        text = "Зови меня " + alias
    if not re.search(r"\b(?:зовут|имя|зови)\b", text, re.I):
        return None
    if any(c in text for c in '"«»“”‘’\x27⟪⟫' + chr(96)):
        return ""
    # No punctuation is required for a declaration. It may delimit an
    # ordinary personal detail, but cannot turn a quote into a declaration.
    # A complete, already-supported inversion belongs to the old parser.
    if re.search(r"\bменя\s+зовут[\s.!?…]*$", text, re.I):
        return None
    # Permit only a complete inverted cue on its own clause. Normalize
    # before title and competing-cue checks, never inside an example.
    if for_identity:
        text = re.sub(r"\b(а|и) зовут меня (?=\w)", r"\1 меня зовут ", text, flags=re.I)
    if for_identity and _indirect_declaration(text):
        return ""
    original = text
    short_tail = re.fullmatch(rf"((?:{_ADDRESS}\s*[, ]+\s*)?(?:{_NAME_TOKEN}\s+меня|меня\s+{_NAME_TOKEN})"
                            r"\s+зовут)[,;.\s]+(.+)", text, re.I)
    joined_family_detail = False
    if short_tail:
        rest = short_tail[2].strip(" .!?…")
        # «Андрюша меня зовут, а брата Ваня»: only the inverted own
        # clause can nominate a name. A second unknown statement cannot.
        joined_family_detail = for_identity and re.fullmatch(
            rf"(?:а|и)\s+(?:(?:моего|мою)\s+)?(?:брата|сестру|маму|папу|друга|подругу)\s+"
            rf"(?!(?:нет|не|как|кто|зовут|позови|помоги)\b){_NAME_TOKEN}", rest, re.I)
    if short_tail and (joined_family_detail or _personal_lead(short_tail[2].strip(" .!?…"))) and not _REPORTED.search(text):
        # Keep previous certainty and inflection policy for the whole inversion.
        initial = re.sub(rf"^{_ADDRESS}\s*[, ]+\s*", "",short_tail[1], flags=re.I)
        return initial if reversed_name_declaration(initial) else ""
    text = re.sub(r"^(?:(?:на самом деле|кстати|ой|вообще)\s*[,; ]+\s*)"
                r"(?=меня\s+зовут\b)", "", text, flags=re.I)
    text = re.sub(r"^зовут\s+меня\s+(?=\w)","Меня зовут ", text, flags=re.I)
    contrast = re.fullmatch(rf"(?:(?:моего|мою)\s+)?(?:брата|сестру|друга|подругу|маму|папу)\s+"
                       rf"зовут\s+{_NAME_TOKEN}[ ,]+а\s+меня\s+({_NAME_TOKEN})[.!?…]*", text, re.I)
    if contrast:
        text = "Меня зовут " + contrast[1]
    elif not _OWN_CUE.search(text):
        relative = re.fullmatch(rf"(.+?)\s*[, ]+\s*(?:зовут\s+(?:его|е[её])|(?:его|е[её])\s+зовут)\s+{_NAME_TOKEN}"
                              rf"[\s,]+а\s+меня\s+({_NAME_TOKEN})[.!?…]*", text, re.I)
        if relative and _personal_lead(relative[1]):
            text = "Меня зовут " + relative[2]
    text = re.sub(r"\b(?:м[-‐]){1,2}меня\b","меня", text, flags=re.I)
    text = re.sub(rf"\bменя[\s,]+(?:(?:{_FILL}|меня)[\s,]+){{1,3}}зовут\b",
                  "меня зовут", text, flags=re.I)
    text = re.sub(r"\bменя\s+зовут(?:[\s,]+зовут){1,2}\b","меня зовут", text, flags=re.I)
    cues = list(_OWN_CUE.finditer(text))
    if not cues:
        return None  # Inversion, or no explicit declaration.
    # Do not project away a different request. The upstream safety layer
    # sees the full input first; this is only an identity (not intent) guard.
    if re.search(r"\b(?:помощь|помоги(?:те)?|позови(?:те)?|спаси(?:те)?)\b", text, re.I):
        return ""
    if _REPORTED.search(text) or len(cues) > 2:
        return ""
    cue = cues[0]
    raw_prefix = text[:cue.start()]
    prefix = raw_prefix.strip()
    # A closed written-object clause alone is not a boundary: require both
    # its complete location/material and a new overt first-person statement.
    detached_title = bool(re.search(r"[.!]\s+а\s*$", raw_prefix, re.I))
    age_lead = False
    if for_identity:
        prefix = _before_own_cue(prefix).strip(' ,;:!?.…—–')
        prefix = re.sub(rf"^подожди[,;.!…] +(?=мне (?:уже )?{_AGE_WORD}\b)", "", prefix, flags=re.I)
        # This projection grants a name only. The runtime independently
        # verifies any complete two-part answer against the original turn.
        if re.fullmatch(rf"(?:мой|моя) (?:старш(?:ий|ая)|младш(?:ий|ая)) (?:брат|сестра) {_NAME_TOKEN}", prefix, re.I):
            prefix = re.sub(r" (?:старш(?:ий|ая)|младш(?:ий|ая)) ", " ", prefix, flags=re.I)
        age_lead = re.fullmatch(
            rf"{_AGE_WORD}(?:\s+с половиной)?\s+(?:год|года|лет|годик|годика|годиков)", prefix, re.I)
    normal_lead = not prefix or age_lead or _personal_lead(prefix, identity_details=for_identity)
    school_candidate = (not normal_lead and for_identity
                        and all(c[0].casefold().split() == ["меня", "зовут"] for c in cues))
    ordinary_school_lead = school_candidate and _school_prelude(prefix, detached_title=False)
    detached_school_lead = (school_candidate and not ordinary_school_lead and detached_title
                            and _school_prelude(prefix, detached_title=True))
    school_lead = ordinary_school_lead or detached_school_lead
    if not (normal_lead or school_lead):
        # Preserve the old uncertainty route, never upgrade it to a fact.
        if re.fullmatch(r"(?:(?:мне )?кажется|наверное|возможно|вроде(?: бы)?|"
                        r"(?:я )?не уверен(?:а)?|поправлю|точнее)[ ,;:-]*", prefix, re.I):
            return None
        return ""
    repaired = alias is not None or text != original
    if len(cues) == 2:
        # A second cue must explain why it supersedes the first.
        between = text[cue.end():cues[1].start()].strip(" ,;.!?:—–")
        words = " ".join(re.sub(r"[,;.!?:…—–]+"," ",between).split())
        requested_alias = (for_identity and cues[0][0].casefold() == "меня зовут"
                           and cues[1][0].casefold() == "зови меня"
                           and re.fullmatch(_NAME_TOKEN, words, re.I))
        if not (requested_alias or re.fullmatch(rf"{_NAME_TOKEN} (?:нет(?: точнее)?|точнее|вернее|поправлю)", words, re.I)
                or (cues[1][0].casefold() == "зови меня" and re.fullmatch(
                    rf"{_NAME_TOKEN} (?:но|но лучше|а лучше|лучше|можно просто)", words, re.I))):
            return ""
        cue = cues[1]
        repaired = True
    tail = text[cue.end():].strip(" ,.;:…—–-")
    oppose = re.fullmatch(rf"не\s+{_NAME_TOKEN}[\s,]+а\s+(.+)", tail, re.I)
    if oppose:
        tail = oppose[1]
        repaired = True
    elif re.match(r"не\b", tail, re.I):
        return ""
    opening = r"[ ,;.!?…]+" if for_identity else r"[ ,;]+"
    separator = r"[,;:]?\s+" if for_identity else r"\s+"
    correction = r"нет[ ,]+точнее|точнее|вернее|то есть"
    if for_identity:
        correction = r"(?:(?:ой|ну)[ ,]+нет(?:[ ,]+(?:точнее|вернее|то есть))?|(?:(?:ой|ну)[ ,]+)?(?:нет[ ,]+)?(?:точнее|вернее|то есть))"
    marker = re.match(rf"{_NAME_TOKEN}{opening}(?:{correction}|но (?:можно |лучше )?просто)\b", tail, re.I)
    if marker:
        age = rf"(?:[ ,;]+{_OWN_AGE_FRAGMENT})?" if for_identity else ""
        repair = re.fullmatch(rf"{separator}({_NAME_TOKEN}){age}[.!?…]*", tail[marker.end():], re.I)
        if repair:
            tail = repair[1]
            repaired = True
        elif for_identity:
            # A correction cancels the first answer even when the new one is incomplete.
            return ""
    # A two-letter literal can be a real name (Эм, Ли, На). Skip a filler
    # only if it is followed by a separate answer, never infer a name from it.
    if re.fullmatch(r"(?:э{2,}|эм{2,}|э-э(?:-э)?|мм+|ну|м-м(?:-м)?)[.!?…]*", tail, re.I):
        return ""
    personal = r"(?:(?:а|и|но)\s+)?(?:мне|я|у\s+меня|сестр[уа]|брат[а]?|мам[ау]|пап[ау]|его|е[её]|мою|моего|тебя)\b"
    clean = re.sub(rf"^(?:{_FILL}[.,;…\s]+){{1,3}}(?!{personal})", "", tail, flags=re.I)
    if re.match(rf"^эм[.,;…\s]+{personal}", tail, re.I):
        clean = tail
    if clean != tail:
        repaired = True
        tail = clean
    syllable = re.match(r"^([а-яё])-\1-(\1[а-яё]+)(?=$|[\s,.;!?])", tail, re.I)
    if syllable:
        tail = tail[syllable.start(2):]
        repaired = True
    broken = re.match(r"^([а-яё]{1,6})(?:\.{2,}|…|[-–—]\s+)\s*("+_NAME_TOKEN+r")(?=$|[\s,.;!?])", tail, re.I)
    if broken:
        if not broken[2].casefold().startswith(broken[1].casefold()):
            return ""
        tail = tail[broken.start(2):]
        repaired = True
    hesitation = re.fullmatch(rf"(наверное|кажется|возможно)[\s,]+({_NAME_TOKEN})[.!?]*", tail, re.I)
    if hesitation and (prefix or repaired):
        return "Меня зовут наверное "+hesitation[2]
    choice = re.match(rf"^({_NAME_TOKEN})(?=$|[\s,.;!?…])", tail)
    if not choice:
        return "" if tail and not tail.startswith((".", "!", "?")) else None
    token = choice[1]
    literal_tail = tail[choice.end():]
    rest = literal_tail.strip(" .!,?:;…—–")
    # A closed label/title/role can establish a separate candidate.
    # ASR punctuation cannot establish the literal as the visitor's name:
    # a spoken label and a new answer may have produced the same text.
    # A possibly questioning end here also uses the existing confirmation.
    school_provisional = detached_school_lead or (ordinary_school_lead and
        bool(re.fullmatch(r"\s*\?+[.!…]*", literal_tail)))
    if school_lead and not _school_reply_details(rest):
        return ""
    if for_identity and _not_naming(token, rest):
        return ""
    if (re.fullmatch(r"обедать|ужинать|гулять|кушать|завтракать|домой|родители|ребята|"
                     r"туда|сюда|теперь|мама|папа|друзья|учитель|врач|сестра|брат|доктор|"
                     r"играть|читать|есть|смотреть|идти|пить|кататься|спать|бежать|уходить|"
                     r"мягко|тихо|громко|ласково|неверно|неправильно|дома|мальчик|девочка|"
                     rf"{_AGE_WORD}|"
                     r"там|здесь|снова|уже|наверное|возможно|кажется|тысяча", token, re.I)
            or (rest and re.fullmatch(r"на|за|в|под|от|из|для|к", token, re.I)
                and not re.match(personal, rest, re.I))
            or re.match(r"(?:нет|точнее|вернее|не|или)\b", rest, re.I)):
        if token.casefold() in {"наверное", "возможно", "кажется"}:
            return None
        return ""
    if (re.search(r"\b(?:не\s+(?:меня|мо[её]\s+имя)|не\s+называй|называй\s+меня|"
                  r"не\s+хочу\s+(?:говорить|называть)|меня\s+не\s+зовут)\b", text, re.I)
            or not 2 <= len(token) <= 32):
        return ""
    # The ordinary short route already understands a valid prefix, surnames
    # and direct declarations. Do not reinterpret it as a long-form guess.
    longer = bool(prefix and not re.fullmatch(
        rf"(?:(?:привет(?:ик)?|здравствуй(?:те)?|алло|нет|да|спасибо|{_ADDRESS}|ну)[\s,:;—–!]*)+",
        prefix, re.I))
    if for_identity and re.fullmatch(rf"(?:(?:а|и|но) )?{_FIRST_VISIT}", rest, re.I):
        repaired = True
        rest = ""
    # Commit only the name even when a full arrival clause follows it.
    # Existing conflict, negation, quotation and Help checks ran above.
    if for_identity and rest:
        arrival_rest = re.sub(r"^(?:а|и|но)\s+", "", rest, flags=re.I)
        parts = [part.strip() for part in visit_clauses(
            arrival_rest.casefold(), r"[,;.!?…:—–]+", for_identity=True) if part.strip()]
        if (parts and _own_arrival(parts[0])
                and all(_personal_lead(part, identity_details=True) for part in parts[1:])):
            repaired = True
            rest = ""
    if rest and not re.match(personal, rest, re.I):
        if repaired or longer:
            return ""
        return None
    if re.match(r"^(?:(?:а|и|но)\s+)?(?:его|е[её]|я|мне|у меня|брата|сестру)\b", rest, re.I):
        if (re.search(r"\b(?:его|е[её])\s+зовут\b", rest, re.I)
                or re.match(r"^и\s+(?:я|мне|у\s+меня)\b", rest, re.I)):
            repaired = True
    if token.casefold().endswith(("ей","ой","ом","ем","ём","ью")):
        parsed = reversed_name_declaration(token+" меня зовут")
        if parsed and not parsed[1] and parsed[0].casefold() != token.casefold():
            token = parsed[0]
            repaired = True
    if not (longer or repaired or len(text) > 160):
        return None
    if (not re.fullmatch(r"[а-яёӀӏ]+(?:[‐‑-][а-яёӀӏ]+){0,2}|[A-Za-z]+(?:-[A-Za-z]+){0,2}", token, re.I)
            or re.fullmatch(r"меня|мне|это|мы|я|да|ну|не|он|она|они|его|е[её]|хочу|"
                            r"зовут|сейчас|потом|без|здравствуйте|пожалуйста|давай|помоги|врач|мальчик|девочка|шесть|семь|пять|два|три|один|четыре", token, re.I)):
        return ""
    return "Меня зовут " + ("наверное " if school_provisional else "") + token
