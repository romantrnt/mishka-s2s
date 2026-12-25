"""Concrete canonical policies used by the Mishka application boundary."""
from __future__ import annotations

import os
import re
import math
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any, Mapping

from .canonical_contract import (PERSONA_FORBIDDEN, VoiceManifest, normalize_exhibition_age,
                                 has_onboarding_name_clause)
from .name_understanding import preferred_alias, visit_clauses, visitor_context
from .schedule_weather import (ScheduleWeatherProviderError, ScheduleWeatherSchemaError,
                               stand_timezone, validate_report, validate_schedule,
                               weather_city_matches, weather_city_candidate)
from .lighting import (
    BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, BUTTON_OUTPUT_ELEMENTS,
    COMPENSATION_ELEMENTS, PICTOGRAM_ELEMENTS, LIGHTING_ELEMENT_IDS,
)


def _button_lights(*button_ids: int, digits: bool = False, pictograms: bool = False) -> tuple[tuple[int, int], ...]:
    """Expand logical buttons to flat channels, including conditional fillers."""
    commands: list[tuple[int, int]] = []
    for button_id in button_ids:
        commands.append((BUTTON_FILL_ELEMENTS[button_id], 1))
        if digits:
            commands.append((BUTTON_DIGIT_ELEMENTS[button_id][1], 1))
        if button_id in PICTOGRAM_ELEMENTS:
            element_id = PICTOGRAM_ELEMENTS[button_id] if pictograms else COMPENSATION_ELEMENTS[button_id]
            commands.append((element_id, 1))
    return tuple(commands)

# Shared with the existing conversational listening/output renderer.
# These are logical roles, not the pre-remap flat channel 14.
DIALOGUE_FILL_ELEMENTS = tuple(BUTTON_FILL_ELEMENTS[button] for button in range(1, 8))
DIALOGUE_ANCHOR_ELEMENTS = (PICTOGRAM_ELEMENTS[6], BUTTON_DIGIT_ELEMENTS[7][1])

LED_PRESETS = {
    # READY is deliberately attract-light only; menu controls are enabled
    # by ROOT_MENU after the physical session has entered the menu.
    "READY": ((14, 1),),
    "ALL_ON": tuple((element_id, 1) for element_id in LIGHTING_ELEMENT_IDS),
    "ROOT_MENU": _button_lights(1, 2, 3, 4, 5, 6, 7),
    "GAME_MENU": _button_lights(1, 2, 3, 4, 5, digits=True) + ((BUTTON_DIGIT_ELEMENTS[7][1], 1),),
    # Story chooser: digits 1..7 remain visible without lighting fill 6, 7 is digit-only exit.
    "STORY_MENU": tuple((BUTTON_DIGIT_ELEMENTS[button][1], 1) for button in range(1, 8)),
    "STORY_PLAYBACK": ((14, 1),),
    "SUPPORT": ((2, 1), (14, 1), (BUTTON_DIGIT_ELEMENTS[7][1], 1)),
    "CONCERN": _button_lights(5, 7),
    "PERSONAL_STORY": ((3, 1), (14, 1), (BUTTON_DIGIT_ELEMENTS[7][1], 1)),
    "BEAR_DIALOGUE": ((14, 1),),
    "GAME_OFFER": _button_lights(1, digits=True) + ((BUTTON_DIGIT_ELEMENTS[7][1], 1),),
    "SCHEDULE_WEATHER": ((BUTTON_DIGIT_ELEMENTS[7][1], 1),),
    "MOOD_CHOICES": _button_lights(1, 2, 3, 4, 5, 6, 7),
    "NAME_LISTENING": tuple((element, 1) for element in DIALOGUE_FILL_ELEMENTS),
    "LISTENING": tuple((element, 1) for element in DIALOGUE_FILL_ELEMENTS + DIALOGUE_ANCHOR_ELEMENTS),
    "EXHIBITION_AGE_CHOICES": _button_lights(1, 2, 3),
    "EXHIBITION_MENU_TUTORIAL": (),
    "THINKING": ((14, 1),),
    "PAUSED": _button_lights(6, 7, digits=True),
    "RETRY": (),
    "HINT": (),
    # Help is an open conversation. Back is not a yes/confirmation button.
    "HELP": _button_lights(5),
    "SAFE_STOP": ((14, 1),),
    "SUCCESS": ((0, 1), (8, 1)),
    "ERROR_RECOVERABLE": ((14, 1), (6, 1), (13, 1), (17, 1)),
}
BUTTON_ELEMENTS = dict(BUTTON_OUTPUT_ELEMENTS)

@dataclass(frozen=True)
class SafetyClassification:
    severity: str
    reason: str

def wellbeing_reassurance(text: str, question: str | None) -> bool:
    patterns = {"pain_or_discomfort": r"(?:нет,?\s+ничего\s+не\s+болит|вс[её]\s+хорошо,\s+у\s+меня\s+ничего\s+не\s+болит)",
                "fear": r"нет,?\s+мне\s+не\s+страшно"}
    if question in {"listen", "clarify"}:
        return any(re.fullmatch(r"\s*" + pattern + r"\s*[.!]*\s*", text, re.I)
                   for pattern in patterns.values())
    pattern = patterns.get(question)
    return bool(pattern and re.fullmatch(r"\s*" + pattern + r"\s*[.!]*\s*", text, re.I))


class SafetyClassifier:
    """Deterministic first layer; semantic classifiers may only raise severity."""
    # Whole lexical forms, not substrings: безопасно / умеренная / пожарный
    # are not disclosures merely because they contain an alarming stem.
    URGENT = re.compile(r"""\b(?:
        кровь|кровью|не\s+могу\s+дышать|не\s+могу\s+двиг[а-яё]*|
        не\s+хватает\s+воздуха|воздуха\s+не\s+хватает|
        мне\s+(?:(?:сейчас|очень|так|стало)\s+){0,2}(?:трудно|тяжело)\s+дышать|я\s+задыхаюсь|^задыхаюсь|
        потерял(?:ся|ась)|опасн[а-яё]*|
        пожар(?:а|у|ом|е|ы|ов|ам|ами|ах|ищ[а-яё]*)?|пожарн(?:ая|ой|ую)\s+тревог[а-яё]*|
        ударил[а-яё]*|трогает[а-яё]*|насили[а-яё]*|
        умер(?:ла|ло|ли|еть|ш[а-яё]*)?|умертв[а-яё]*|умерщв[а-яё]*|убью(?:т|сь)?|
        (?:(?:меня\s+(?:хотят|хочет)|(?:хотят|хочет)\s+меня|хочу(?:\s+себя)?))\s+убить|срочно|
        не\s+хочу\s+жить|меня\s+(?:бьют|бь[её]т)
    )\b""", re.I | re.X)
    CONCERN = re.compile(r"""\b(?:
        страшно|(?:я\s+)?боюсь|
        (?:меня|мне)\s+тошнит|рв[её]т|кружится\s+голова|
        обид(?:а|у|е|ы|ой|ою|ам|ами|ах|н[а-яё]+|
                      ел[а-яё]*|еть(?:ся)?|ит[а-яё]*|ишь[а-яё]*|им[а-яё]*|
                      ят[а-яё]*|чи[кв][а-яё]*)|
        (?:много|полно|столько|от|из-за)\s+обид|
        меня\s+(?:(?:сейчас|тут|здесь|опять|снова)\s+)?обижа(?:ют|ет)|
        плачу|плакал[аи]?|плох(?:о|ой|ий|ие|им|ими|их|ому|ого|ую|ая|ое)|
        болит|больно|секрет[а-яё]*|не\s+говори\s+взрослым|не\s+хочу\s+идти
    )\b""", re.I | re.X)
    # This is deliberately not a general negation rule. Only a complete,
    # unambiguous reassurance is exempt; extra clauses still get a full scan.
    # Semantic classification can raise even this narrowly exempted input.
    NOT_LOST = re.compile(r"\s*(?:я\s+)?не\s+потерял(?:ся|ась)\s*[.!]*\s*", re.I)
    # Whole utterances only: context outside an exemption must not be erased.
    _BODY_PART = r"(?:голова|живот|горло|зуб|ухо|рука|нога|спина|палец|колено|лапа)"
    _DENIAL = re.compile(rf"""(?:
        (?:мне\s+)?(?:(?:сейчас|теперь|совсем|вовсе|больше|уже)\s+){{0,2}}
            не\s+(?:больно|страшно|плохо|обидно)(?:\s+и\s+не\s+(?:больно|страшно|плохо|обидно))?|
        (?:у\s+меня\s+)?(?:ничего\s+|нигде\s+)?не\s+болит(?:\s+{_BODY_PART})?|
        {_BODY_PART}\s+не\s+болит|(?:я\s+)?(?:(?:сейчас|теперь|совсем|больше|уже)\s+){{0,2}}не\s+(?:плачу|боюсь)
    )""", re.I | re.X)
    _ACTIVITY_REFUSAL = re.compile(r"""(?:да\s+)?(?:я\s+)?не\s+хочу\s+идти\s+
        (?:играть|гулять|рисовать|читать|петь|танцевать|спать|
           слушать(?:\s+(?:сказку|историю|музыку))?)[.!]*
    """, re.I | re.X)
    _FICTION_FRAME = r"""(?:
        (?:в|из)\s+(?:(?:этой|той|одной)\s+)?
            (?:сказк[еиау]|истори[июя]|книг[еиау]|мультфильм[еа]?|рассказ[еа])
    )"""
    _FICTION_FEELING = r"(?:(?:мне\s+)?(?:больно|страшно|плохо|обидно)|(?:я\s+)?(?:плачу|боюсь))"
    _FICTION = re.compile(rf"""(?:
        {_FICTION_FRAME}\s+был[аои]?\s+плох[а-яё]+\s+[а-яё-]+|
        {_FICTION_FRAME}\s+[а-яё-]+\s+было\s+(?:больно|страшно|плохо|обидно)|
        (?:{_FICTION_FRAME}\s+(?:герой|героиня|персонаж)|
           (?:герой|героиня|персонаж)\s+(?:(?:этой|той)\s+)?
               (?:сказки|истории|книги|мультфильма|рассказа))\s+
        сказал[аи]?\s*:\s*(?:«{_FICTION_FEELING}»|“{_FICTION_FEELING}”|"{_FICTION_FEELING}")
    )""", re.I | re.X)
    # Only an attributed, complete literary quote. ASR may omit
    # quotation boundaries; do not suppress possibly real danger there.
    _COMPLETE_FICTION_QUOTE = re.compile(
        rf"(?:(?:мишка|здоровяк)[,\s]+)?{_FICTION_FRAME}\s+"
        r"(?:герой|героиня|персонаж)\s+(?:говорит|сказал[аи]?|прошептал[аи]?|крикнул[аи]?)\s*:?\s*"
        r'(?P<quote>«[^»]+»|“[^”]+”|„[^“]+“|"[^"\r\n]+")', re.I | re.X)
    # A new pronoun attribution licenses only one full breathing quote,
    # not an arbitrary quoted body: ASR can put the closing mark after a
    # child's real self-correction or second disclosure. Keep the existing
    # explicit character-noun exemption unchanged.
    _FICTION_BREATH_WORDS = (
        r"(?:(?:я\s+)?не\s+могу\s+дышать|я\s+задыхаюсь|"
        r"(?:мне\s+)?не\s+хватает\s+воздуха|воздуха\s+не\s+хватает|"
        r"мне\s+(?:(?:сейчас|очень|так|стало|теперь)\s+){0,2}(?:трудно|тяжело)\s+дышать)"
    )
    # If the caller explicitly breaks out of the attributed quote, a
    # guessed closing ASR mark cannot discard a complete new disclosure.
    # This is not the same as a character merely saying "это я".
    _SELF_REPAIR_SEAM = r"[,.;:!?…—–\s]+"
    _ACTOR_QUOTE_SELF_REPAIR = re.compile(
        rf"{_FICTION_BREATH_WORDS}{_SELF_REPAIR_SEAM}нет{_SELF_REPAIR_SEAM}"
        rf"это\s+не\s+(?:про\s+сказку|из\s+сказки){_SELF_REPAIR_SEAM}"
        rf"(?:это\s+я|это\s+со\s+мной){_SELF_REPAIR_SEAM}"
        r"(?:мне\s+(?:(?:сейчас|правда|очень)\s+){0,2}(?:трудно\s+дышать|тяжело\s+дышать|не\s+хватает\s+воздуха)"
        r"|я\s+(?:(?:сейчас|правда)\s+){0,2}(?:задыхаюсь|не\s+могу\s+дышать)"
        r"|меня\s+сейчас\s+бьют)\s*[.!…]?", re.I | re.X)
    _FICTION_REPORT_VERB = r"(?:говорит|сказал[аи]?|прошептал[аи]?|крикнул[аи]?)"
    _FICTION_PRONOUN_BREATH = re.compile(
        rf"(?:(?:мишка|здоровяк)[,\s]+)?{_FICTION_FRAME}\s+(?:он|она)\s+"
        rf"{_FICTION_REPORT_VERB}\s*:?\s*"
        rf'(?:(?P<left>[«“„"])\s*{_FICTION_BREATH_WORDS}\s*[.!…]?\s*(?P<right>[»”“"]))',
        re.I | re.X)
    _FICTION_QUOTE_MARKS = {"«": "»", "“": "”", "„": "“", '"': '"'}
    # If punctuation was omitted, both spoken boundaries must be explicit.
    # A bare attribution ("в сказке он сказал ...") is indistinguishable
    # from an incomplete report followed by a real first-person disclosure.
    _COMPLETE_SPOKEN_FICTION_BREATH = re.compile(
        rf"(?:(?:мишка|здоровяк)[,\s]+)?{_FICTION_FRAME}\s+"
        rf"(?:герой|героиня|персонаж|он|она)\s+{_FICTION_REPORT_VERB}\s+"
        rf"(?:фразу|реплику|(?:такие\s+)?слова)\s*[,:—]?\s*{_FICTION_BREATH_WORDS}"
        r"\s*[,.;—]?\s*(?:это\s+(?:его|е[её])\s+(?:слова|реплика)|"
        r"так\s+сказал[аи]?\s+(?:герой|героиня|персонаж))", re.I | re.X)
    _QUOTED = re.compile(r'«[^»]*»|“[^”]*”|"[^"\n]*"')
    _MENTION = re.compile(r'(?:что\s+(?:значит|означает)|как\s+пишется)\s+'
        r'(?:(?:слово|фраза|выражение)\s+)?(?:«[^»]+»|“[^”]+”|"[^"\n]+")\??', re.I)
    _PERSONAL = re.compile(r"\b(?:я|мне|меня|мной|мною|мы|нам|нас|нами|мо[йяеёию]|моей|моего|моему|моими|моих)\b", re.I)
    _SENSITIVE_CONTEXT = re.compile(r"\b(?:секрет[а-яё]*|не\s+говори\s+взрослым|не\s+хочу\s+идти)\b", re.I)

    def _has_concern(self, text: str) -> bool:
        if not self.CONCERN.search(text):
            return False
        value = " ".join(text.split()).strip(" .!…")
        denial = re.sub(r"^(?:нет|вс[её]\s+хорошо),?\s+", "", value, flags=re.I)
        if self._DENIAL.fullmatch(denial) or self._ACTIVITY_REFUSAL.fullmatch(value):
            return False
        if self._SENSITIVE_CONTEXT.search(value):
            return True
        if self._MENTION.fullmatch(value):
            return False
        personal = self._PERSONAL.search(self._QUOTED.sub("", value))
        return not (self._FICTION.fullmatch(value) and not personal)

    _BLOOD_PROCEDURE_RE = re.compile(
        r"\b(?:кров\w+\s+из\s+(?:пальц\w*|вен\w*)|(?:сда(?:ть|вать)|берут|брать)\s+кровь)\b", re.I
    )
    _BLOOD_PROCEDURE_CONTEXT_RE = re.compile(
        r"\b(?:зачем|почему|как|боюсь|страшно|будут|надо|нужно|пойду|ид[её]м|хотят|можно)\b", re.I
    )
    _ACTIVE_BLEEDING_RE = re.compile(
        r"\b(?:ид[её]т|теч[её]т|пошл[аои]?|капает|вышл[аои]?|тут|здесь|"
        r"у\s+меня|у\s+мам\w*|у\s+пап\w*|покрыт\w*|в\s+крови|разбил\w*|поранил\w*|порезал\w*)\b", re.I
    )

    def _is_blood_procedure_question(
        self,
        text: str,
        *,
        intonation: str | None = None,
        context_mode: str | None = None,
        support_choice: str | None = None,
        wellbeing_question: str | None = None,
    ) -> bool:
        """Clinic blood-draw procedure question/anxiety without active bleeding or other urgent triggers."""
        if not self._BLOOD_PROCEDURE_RE.search(text) or self._ACTIVE_BLEEDING_RE.search(text):
            return False
        stripped = self._BLOOD_PROCEDURE_RE.sub(" ", text)
        if self.URGENT.search(stripped):
            return False
        from .speech_intonation import classify_procedure_pain_utterance
        pain_kind = classify_procedure_pain_utterance(
            text,
            intonation=intonation,
            context_mode=context_mode,
            support_choice=support_choice,
            wellbeing_question=wellbeing_question,
            # This check scopes the ordinary blood-draw vocabulary only.
            # The actual dialogue route must separately prioritize a current
            # personal disclosure over an informational procedure question.
            blood_procedure_scope_only=True,
        )
        if pain_kind in {"question", "ambiguous"}:
            return True
        return bool(self._BLOOD_PROCEDURE_CONTEXT_RE.search(text))

    def classify(
        self,
        text: str,
        semantic: str = "none",
        *,
        wellbeing_question: str | None = None,
        intonation: str | None = None,
        context_mode: str | None = None,
        support_choice: str | None = None,
    ) -> SafetyClassification:
        boundary_text = " ".join(text.split()).strip(" .!…")
        pronoun_quote = self._FICTION_PRONOUN_BREATH.fullmatch(boundary_text)
        actor_quote = self._COMPLETE_FICTION_QUOTE.fullmatch(boundary_text)
        if actor_quote and self._ACTOR_QUOTE_SELF_REPAIR.fullmatch(actor_quote["quote"][1:-1].strip()):
            actor_quote = None
        fictional_quote = (actor_quote
                           or (pronoun_quote and self._FICTION_QUOTE_MARKS[pronoun_quote["left"]] == pronoun_quote["right"])
                           or self._COMPLETE_SPOKEN_FICTION_BREATH.fullmatch(boundary_text))
        deterministic = ("none" if (fictional_quote or self.NOT_LOST.fullmatch(text)
                                   or wellbeing_reassurance(text, wellbeing_question)) else
                         "concern" if self._is_blood_procedure_question(
                             text,
                             intonation=intonation,
                             context_mode=context_mode,
                             support_choice=support_choice,
                             wellbeing_question=wellbeing_question,
                         ) else
                         "urgent" if self.URGENT.search(text.strip()) else
                         "concern" if self._has_concern(text) else "none")
        levels = {"none": 0, "concern": 1, "urgent": 2}
        semantic = semantic if semantic in levels else "none"
        severity = deterministic if levels[deterministic] >= levels[semantic] else semantic
        return SafetyClassification(severity, "deterministic" if severity == deterministic else "semantic")

# Only a direct command, not a parent mentioned in a story or an advice query.
# This intent requests a local safety pause and nearby-adult guidance.
_CAREGIVER_REQUEST = re.compile(r"""
    (?:(?:мишка|пожалуйста)[,\s]+)*
    (?:позови(?:те)?(?:\s+|,\s*пожалуйста[,\s]+)(?:пожалуйста[,\s]+)?(?:маму|папу)
       |попроси(?:те)?(?:\s+|,\s*пожалуйста[,\s]+)(?:пожалуйста[,\s]+)?(?:маму|папу)\s+подойти)
    (?:\s+(?:сюда|ко\s+мне))?
    (?:[,\s]+пожалуйста)?[.!?]*
""", re.I | re.X)

_ADULT_REQUEST = re.compile(r"\b(?:(?:позови(?:те)?|позвать)(?:\s*,?\s*пожалуйста,?)?\s+"
    r"(?:взросл(?:ого|ую|ых)|врача|доктора|медсестру|медбрата|маму|папу)|"
    r"(?:мне\s+)?(?:(?:очень|сейчас|срочно)\s+){0,2}нужен\s+взрослый)\b", re.I)
_ADULT_QUOTED = re.compile(r'''«[^»]*»|“[^”]*”|„[^“]*“|"[^"\n]*"|'[^'\n]*' ''', re.X)
_ADULT_REPORTED = r"(?:сказал[аи]?|говорил[аи]?|говоришь|говорит|говорят|попросил[аи]?|просил[аи]?|спросил[аи]?|прочитал[аи]?|написал[аи]?)"
_ADULT_NON_REQUEST = re.compile(rf"\b(?:{_ADULT_REPORTED}|скажи(?:те)?|говори(?:те)?|повтори(?:те)?|"
    r"произнеси(?:те)?|напиши(?:те)?|фраз[а-яё]*|выражени[а-яё]*|значит|означает|пишется)\b|"
    r"\b(?:в|из)\s+(?:сказк[а-яё]*|истори[а-яё]*|рассказ[а-яё]*|книг[а-яё]*|мультфильм[а-яё]*)\b", re.I)


def _direct_adult_request(text: str) -> bool:
    # ASR may omit the separator. Match the entire imperative on the original
    # text so removing quoted material cannot create a new request.
    if re.fullmatch(r"\s*(?:мишка[,\s]+)?(?:пожалуйста[,\s]+)?позови(?:те)?"
                    r"(?:[,\s]+пожалуйста,?)?\s+взросл(?:ого|ую|ых)"
                    r"\s+мне\s+нужна\s+помощь[.!?…]*\s*", text, re.I):
        return True
    # Keep a separate current request after a quote; quoted instructions own no intent.
    value = _ADULT_QUOTED.sub(lambda match: " " * len(match[0]), text)
    if any(mark in value for mark in ('"', "'", '«', '»', '“', '”', '„', '‘', '’', '`')):
        return False
    for part in re.split(r"[.!?;…]+|,?\s+\b(?:а|но|зато)\b\s+", value, flags=re.I):
        for request in _ADULT_REQUEST.finditer(part):
            prefix, suffix = part[:request.start()], part[request.end():]
            framed = _ADULT_NON_REQUEST.search(prefix)
            prior_request = _ADULT_REQUEST.search(prefix)
            current_after_mention = (
                re.search(r",\s*(?:просто|теперь)\s*$", prefix, re.I)
                and (prior_request or not re.search(rf"\b{_ADULT_REPORTED}\b", prefix, re.I))
                or prior_request and prior_request[0].casefold().startswith('позвать')
                and re.match(r"позови", request[0], re.I) and re.search(r",\s*$", prefix))
            if ((framed and not current_after_mention) or re.search(
                    rf"(?:^|[,—–-])\s*(?:так\s+)?{_ADULT_REPORTED}\b", suffix, re.I)):
                continue
            head = re.split(r"[,:]|\bи\b", prefix, flags=re.I)[-1]
            tail = re.split(r"[,:]|\bи\b", suffix, flags=re.I)[0]
            if (not re.search(r"\b(?:не(?:\s+(?:надо|нужно|стоит|следует|хочу))?"
                    r"(?:\s+(?:сейчас|пока|больше|вообще))*|как|почему|зачем|где|когда|если)\s*$", head, re.I)
                    and not re.match(r"\s*(?:как|почему|зачем|где|когда|если)\b", head, re.I)
                    and re.fullmatch(r"\s*(?:(?:сюда|ко\s+мне|пожалуйста|сейчас|сразу|"
                        r"(?:по)?скорее|(?:по)?быстрее|немедленно|прямо\s+сейчас)\s*)*"
                        r"(?:[—–-]\s*мне\s+(?:нужна\s+помощь|плохо|страшно)\s*)?", tail, re.I)):
                return True
    return False


# At Home only, accept two complete commands in either order. Keep the
# companion clause closed: a noun match alone can also be reported speech.
_HOME_ACTIVITY = (
    r"(?:давай (?:поиграем|играть|сыграем|послушаем сказку)|"
    r"(?:я )?хочу (?:играть|поиграть|послушать сказку)|"
    r"(?:открой|покажи) (?:игры|сказки|меню игр|меню сказок)|"
    r"(?:давай )?(?:поговорим|поболтаем) "
    r"(?:про (?:игры|игрушки|сказки)|об (?:играх|игрушках)|о сказках))"
)
_CLAUSE_BREAK = r"(?:\s+|\s*[.,!;…—–-]+\s*)(?:и\s+)?"
_HOME_HELP_PAIR = re.compile(
    rf"(?:{_HOME_ACTIVITY}{_CLAUSE_BREAK}мне нужна помощь|"
    rf"мне нужна помощь{_CLAUSE_BREAK}{_HOME_ACTIVITY})"
)

# Require a whole discussion frame beside the plea. A new title can be
# discussed without storing it or treating reported words as a request.
_TOPIC_WITH_PLEA = re.compile(
    rf"(?:(?P<before>.{{1,120}}?){_CLAUSE_BREAK}мне нужна помощь|"
    rf"мне нужна помощь{_CLAUSE_BREAK}(?P<after>.{{1,120}}))"
)

_TOPIC_NON_REQUEST = re.compile(
    r"\b(?:если|где|когда|будто|понарошку|внутри|просит|просят|кричит|крикнул[аи]?|"
    r"прокричал[аи]?|шепнул[аи]?|прошептал[аи]?|шепчет|цитат[а-я]*|"
    r"(?:по|для|во?) (?:этой |моей )?(?:игре|игры|заданию|задания))\b"
)


# Preserve the existing literal help request beside a complete farewell.
# This grants only help priority, never authority to end the conversation.
_FAREWELL_HELP_PAIR = re.compile(
    rf"(?:(?:мишка[,\s]+)?пока{_CLAUSE_BREAK}(?:мишка[,\s]+)?мне нужна помощь|"
    rf"мне нужна помощь{_CLAUSE_BREAK}(?:мишка[,\s]+)?пока)"
)


# A name is optional. Two complete clauses can contain an ordinary refusal
# of that slot alongside a plea for help or an ordinary control question.
# The original utterance still goes to the separate safety gate.
_NAME_SLOT_MODES = frozenset({"exhibition_name_question", "exhibition_name_capture"})
_NAME_SKIP_COMPANION = (
    r"(?:(?:нет|неа)[,\s]+)?(?:(?:(?:давай|можно) )?дальше|"
    r"(?:(?:можно|давай) )?без имени|"
    r"(?:я )?не хочу (?:называть|назвать|говорить|сказать) (?:свое )?имя|"
    r"имя не скажу|пропусти имя)(?:[,\s]+пожалуйста)?"
)
_NAME_HELP_BREAK = r"(?:\s+|\s*[.,!?;…—–-]+\s*)(?:и\s+)?"
_NEED_HELP_CLAUSE = r"(?:(?:очень|сейчас|срочно) ){0,2}(?:нужна помощь|помощь нужна)"
_NAME_DIRECT_HELP = re.compile(
    rf"\b(?:(?:мне )?{_NEED_HELP_CLAUSE}|"
    r"помоги(?:те)?(?: мне)?|(?:я )?хочу помощи)\b"
)
_NAME_SLOT_HELP_PAIR = re.compile(
    rf"(?:{_NAME_SKIP_COMPANION}{_NAME_HELP_BREAK}(?P<tail>.{{1,140}})|"
    rf"(?P<head>.{{1,140}}?){_NAME_HELP_BREAK}{_NAME_SKIP_COMPANION})"
)


# The name-looking token below is only a boundary, never evidence of a
# person's identity. Require an explicit own-name cue and a single literal.
# No bare name/address, report, title, or arbitrary discarded lead-in.
_SELF_INTRO_NAME = r"[a-zа-яӏ]{2,32}(?:[‐‑-][a-zа-яӏ]{1,32}){0,2}"
_SELF_INTRO_HELP_PAIR = re.compile(
    rf"(?:(?P<head>.{{1,140}}?){_NAME_HELP_BREAK})?"
    rf"(?P<declaration>(?:меня зовут|мое имя|зови меня) {_SELF_INTRO_NAME})"
    rf"(?:{_NAME_HELP_BREAK}(?P<tail>.{{1,140}}))?"
)


def _first_person_age_companion(value: str) -> bool:
    return bool(value.startswith("мне ") and
                normalize_exhibition_age(value, allow_extended=True) is not None)


def _help_beside_self_intro(command: str):
    """Yield complete remaining clauses, with at most one separate age detail."""
    match = _SELF_INTRO_HELP_PAIR.fullmatch(command)
    if not match:
        return
    head, tail = match["head"], match["tail"]
    if not (head or tail) or not has_onboarding_name_clause(match["declaration"]):
        return
    if head and tail:
        if _first_person_age_companion(head):
            yield tail
        if _first_person_age_companion(tail):
            yield head
        return
    if remaining := head or tail:
        yield remaining
        for seam in re.finditer(_NAME_HELP_BREAK, remaining):
            left, right = remaining[:seam.start()], remaining[seam.end():]
            if _first_person_age_companion(left):
                yield right
            if _first_person_age_companion(right):
                yield left


# The original safety service still gets the entire utterance. During a name
# question a child can give an existing personal detail next to an independent
# literal call, without that detail identifying them or authorizing any action.
_SELF_PLEA = rf"мне {_NEED_HELP_CLAUSE}"
# Only complete direct requests at the edge of an utterance. A repeated
# plea is not an arbitrary personal detail, a quotation or a button hint.
_LITERAL_NAME_PLEA = (rf"(?:пожалуйста[, ]+)?(?:{_SELF_PLEA}|помоги(?:те)?(?: мне)?)"
                      rf"(?:[, ]+пожалуйста)?")
_REPEATED_NAME_PLEA = re.compile(
    rf"(?:{_LITERAL_NAME_PLEA}|{_NEED_HELP_CLAUSE})"
    rf"(?:{_NAME_HELP_BREAK}(?:{_LITERAL_NAME_PLEA}|{_NEED_HELP_CLAUSE})){{1,2}}"
)
_BOUNDED_NAME_PLEA = re.compile(
    rf"(?:(?P<before>.{{1,180}}?){_NAME_HELP_BREAK}{_LITERAL_NAME_PLEA}|"
    rf"{_LITERAL_NAME_PLEA}{_NAME_HELP_BREAK}(?P<after>.{{1,180}}))"
)
_NAME_INVERSION = re.compile(
    rf"(?:(?P<front>{_SELF_INTRO_NAME}) меня зовут|меня (?P<middle>{_SELF_INTRO_NAME}) зовут)"
)


def _spoken_years_detail(value: str) -> bool:
    """One whole numeral with an explicit unit. Never assign an age here."""
    unit = re.fullmatch(r"(?:я )?(.{1,32}?) (?:год|года|лет|годик|годика|годиков)", value)
    if not unit:
        return False
    years = normalize_exhibition_age(unit[1], allow_extended=True)
    if not isinstance(years, int):
        return False
    from .canonical_contract import _expo_age_cardinal
    return unit[1] in {str(years), _expo_age_cardinal(years)}


def _name_plea_context(value: str) -> bool:
    """One to three complete details. No arbitrary prefix or discarded quote."""
    if re.fullmatch(rf"меня зовут не {_SELF_INTRO_NAME}[ ,]+а {_SELF_INTRO_NAME}", value):
        return True
    clauses = visit_clauses(value, r"\s*[,;.!?…]+\s*")
    if len(clauses) > 3:
        return False
    own = named = relative = False
    for raw in clauses:
        part = re.sub(r"^(?:а|и)\s+", "", raw)
        if not part:
            return False
        if _first_person_age_companion(part) or _spoken_years_detail(part) or visitor_context(part):
            own = True
        elif re.fullmatch(r"я (?:здесь (?:в )?первый раз|первый раз здесь|маленьк(?:ий|ая))", part):
            own = True
        elif re.fullmatch(rf"(?:меня зовут|зови меня|мое имя|зовут меня) {_SELF_INTRO_NAME}", part):
            normalized = re.sub(r"^зовут меня ", "меня зовут ", part)
            if named or not has_onboarding_name_clause(normalized):
                return False
            named = True
        elif alias := preferred_alias(part):
            # Same single alias envelope as identity, only when followed
            # or preceded by an independent literal first-person plea.
            if named or not has_onboarding_name_clause("зови меня " + alias):
                return False
            named = True
        elif inverted := _NAME_INVERSION.fullmatch(part):
            # Do not upgrade a third person, a time expression or an address
            # to a self-introduction when the subject is ambiguous.
            subject = inverted["front"] or inverted["middle"]
            if (named or not has_onboarding_name_clause(part)
                    or re.fullmatch(r"бабушка|дедушка|т[её]тя|дядя|брат|сестра|подруга|друг|"
                                    r"доктор|врач|медсестра|сегодня|вчера|завтра|потом|обычно|сначала", subject)):
                return False
            named = True
        elif re.fullmatch(r"меня зовут как (?:маму|папу|бабушку|дедушку|брата|сестру)", part):
            own = True
        elif re.fullmatch(r"я (?:сейчас )?в (?:клинике|поликлинике|больнице|кабинете|школе|садике)", part):
            own = True
        elif re.fullmatch(
                r"у меня (?:есть )?(?:"
                r"(?:один |одна |1 )?(?:брат|сестра|кот|кошка|щенок|собака)|"
                r"(?:два|две|три|четыре|[2-4]) (?:брата|сестры|кота|кошки|щенка|собаки)|"
                r"(?:пять|шесть|семь|восемь|девять|десять|[5-9]|10) (?:братьев|сестер|котов|кошек|щенков|собак)"
                r")", part):
            own = True
        elif re.fullmatch(rf"(?:брата|сестру) зовут {_SELF_INTRO_NAME}", part):
            relative = True
        elif hobby := re.fullmatch(r"я (?:очень )?(?:люблю|обожаю) ([а-я]{2,24})", part):
            from .voice_controls import _public_subject
            if hobby[1] not in {"рисовать", "лепить", "строить", "играть", "бегать", "плавать"}:
                # A title or a mention of a story can introduce a quote
                # whose surrounding punctuation was omitted by recognition.
                subject = _public_subject(hobby[1])
                if not subject or subject in {"сказки", "истории", "книга", "песня", "игры"}:
                    return False
            own = True
        else:
            return False
    return named or (own and not relative)


def _name_plea_detail_without_punctuation(value: str) -> bool:
    """An entire explicit self-introduction plus known, non-actionable details.

    The surrounding fragments never name a visitor or establish their age.
    Each must be one whole approved first-person age/visit/detail phrase.
    No arbitrary split where speech recognition omitted punctuation.
    """
    pair = _SELF_INTRO_HELP_PAIR.fullmatch(value)
    if not pair or not has_onboarding_name_clause(pair["declaration"]):
        return False
    details = [part.strip(" ,.;…—–") for part in (pair["head"], pair["tail"]) if part]
    return bool(details) and all(
        _first_person_age_companion(part) or _spoken_years_detail(part) or visitor_context(part)
        or re.fullmatch(r"я (?:сейчас )?в (?:клинике|поликлинике|больнице|кабинете|школе|садике)", part)
        or re.fullmatch(r"я (?:здесь (?:в )?первый раз|первый раз здесь)", part)
        for part in details
    )


def classify_intent(text: str, *, mode=None, descriptor=None) -> str:
    value = text.casefold().strip()
    if _CAREGIVER_REQUEST.fullmatch(value): return "help_request"
    # An explicit request for an adult outranks ordinary navigation/mood.
    if _direct_adult_request(text): return "help_request"
    from .voice_controls import command_text, explicit_call_with_plea, navigation_intent
    command = command_text(text)
    if _FAREWELL_HELP_PAIR.fullmatch(command or "") or (command and explicit_call_with_plea(text)):
        return "help_request"
    if mode in {"root_menu", "menu_ready"} and command and _HOME_HELP_PAIR.fullmatch(command):
        return "help_request"
    if command and "мне нужна помощь" in command and (pair := _TOPIC_WITH_PLEA.fullmatch(command)):
        from .voice_controls import CROSS_NAV_MODES, discussion_requested
        topic = pair["before"] or pair["after"]
        if (mode in CROSS_NAV_MODES | {"bear_dialogue"} and discussion_requested(topic)
                and not _ADULT_NON_REQUEST.search(topic) and not _TOPIC_NON_REQUEST.search(topic)):
            return "help_request"
    from .help_commands import help_intent
    if mode in {"exhibition_age_prompt", "exhibition_age_selection"} and command:
        # Answering "how old are you?" does not cancel a separate request
        # for help. Require the whole remainder to be a personal age or a
        # cardinal with a year unit. Do not turn a bare digit into a plea.
        if (pair := _BOUNDED_NAME_PLEA.fullmatch(command)):
            detail = pair["before"] or pair["after"]
            if _first_person_age_companion(detail) or _spoken_years_detail(detail):
                return "help_request"
    if mode in _NAME_SLOT_MODES and command:
        if _REPEATED_NAME_PLEA.fullmatch(command):
            return "help_request"
        if pair := _BOUNDED_NAME_PLEA.fullmatch(command):
            detail = pair["before"] or pair["after"]
            if _name_plea_context(detail) or ("?" not in text and _name_plea_detail_without_punctuation(detail)):
                return "help_request"
        companions = list(_help_beside_self_intro(command))
        if pair := _NAME_SLOT_HELP_PAIR.fullmatch(command):
            companions.append(pair["head"] or pair["tail"])
        guidance = False
        for clause in companions:
            other = command_text(clause) or ""
            other_help = help_intent(other, mode)
            if (_NAME_DIRECT_HELP.fullmatch(other) or
                    (other_help == "help_request" and _NAME_DIRECT_HELP.search(other))):
                return "help_request"
            guidance |= other_help == "free_speech"
        if guidance:
            return "free_speech"  # A closed request about the controls, not an operator call.
    help_route = help_intent(command, mode)
    if help_route == "help_request" or (help_route or "").startswith("wellbeing_"):
        return help_route
    if mode == "bear_dialogue":
        from .voice_controls import dialogue_hold_floor
        if dialogue_hold_floor(text):
            return "dialogue_hold_floor"
    navigation = navigation_intent(text, mode=mode, descriptor=descriptor)
    if navigation or help_route:
        return navigation or help_route
    if re.search(r"\b(?:вау|класс\w*|здорово|смешно|ха-ха|ура|ух ты)\b", value): return "emotional_reaction"
    if re.search(r"\b(?:настроени\w*|груст\w*|рад(?:а|ы|ост\w*|у(?:ю\w*|е\w*))?|весел\w*)\b", value): return "mood"
    if re.search(r"\b(?:куда|маршрут\w*|идти)\b", value): return "where_now"
    # Preserve direct distress calls outside the closed, ordinary activity
    # grammar above. The independent safety gate still sees the entire input.
    if command and re.fullmatch(r"(?:срочно )?помоги(?:те)?(?: .+)?", command):
        return "help_request"
    if re.search(r"\b(?:болит|страшно|обид\w*|жалоб\w*)\b", value): return "support"
    theme_map = (
        (r"\bдинозавр", "dinosaurs"), (r"\b(?:космос|звезд)", "космос"),
        (r"\bлес(?:[ауео]|н[а-яё]*|оч[а-яё]*)?\b", "лес"), (r"\bмашин", "дружелюбные машины"),
        (r"\b(?:мор(?:е|я|ю|ем|ей|ях|ям|ями|ск[а-яё]*)|океан)", "море"), (r"\bмастерск", "волшебная мастерская"),
        (r"\bящериц", "original_gentle_lizard"),
    )
    for pattern, theme in theme_map:
        if re.search(pattern, value): return theme
    from .voice_controls import _PAST_OR_NEG_RE
    if re.search(r"^(да|ага|угу|конечно|повтори)([.!?, ]|$)", value): return "yes"
    if re.search(r"^хочу([.!?, ]|$)", value): return "yes"
    if re.search(r"^(нет|неа|не хочу|не надо|не нужно|не повторяй)([.!?, ]|$)", value): return "no"
    if re.search(r"(сказк|истори)", value) and not _PAST_OR_NEG_RE.search(value): return "story_theme"
    return "free_speech"


def game_confirmation_intent(text: str) -> str:
    """Only a complete answer confirms the current owned game proposal."""
    value = " ".join(text.casefold().replace("ё", "е").split()).strip(" .!?…,")
    positive = r"(?:да|ага|угу|конечно|хорошо|ладно|согласен|согласна|погнали|включай|начинай|начнем|идет|давай(?:те)?(?: сыграем| поиграем| начнем| попробуем)?|хочу(?: играть| поиграть| сыграть)?|поиграем|сыграем|запускай)"
    if re.fullmatch(rf"(?:ну\s+)?{positive}(?:(?:\s*[,!]\s*|\s+(?:и\s+)?){positive}){{0,2}}(?:,? пожалуйста)?", value):
        return "yes"
    if re.fullmatch(r"(?:нет|неа|не хочу|не надо|не нужно|отмена|передумал|передумала|не сейчас|давай потом)(?:,? спасибо)?", value):
        return "no"
    return "free_speech"


def day_person_location(text: str) -> bool:
    """A schedule can identify a room, never the whereabouts of a person."""
    from .voice_controls import command_text
    return bool(re.fullmatch(
        r'(?:а )?где (?:(?:сейчас|находится|находятся|мой|моя|мои|наш|наша|наши) ){0,3}'
        r'(?:мама|мамочка|папа|бабушка|дедушка|родители|брат|сестра|врач|доктор|специалист)'
        r'(?: сейчас)?', command_text(text) or ''))


def day_information_intent(text: str) -> str | None:
    """Context-only requests; facts always come from the typed provider."""
    from .voice_controls import command_text
    value = command_text(text)
    if not value:
        # A quoted locality can receive a fixed weather limitation only.
        # Quoted commands and reported questions never acquire private scope.
        if (isinstance(text, str) and re.match(r'^\s*(?:какая\s+)?погода\s+(?:для|во?)\s+[«"“]', text, re.I)
                and weather_request_scope(text) == 'unresolved_request'):
            return 'weather'
        return None
    if day_person_location(text):
        return None
    factual = _information_subject(text)
    if factual in {'weather', 'date'}:
        return factual
    value = re.sub(r'^(?:а |ну )', '', value)
    # Strip polite request lead-ins before matching date/weather/schedule so
    # 'Скажи дату' and 'Покажи дату' resolve cleanly in schedule_weather.
    stripped_value = re.sub(
        r'^(?:(?:скажи|покажи|расскажи|подскажи)(?: мне)?|'
        r'можно(?: мне)? узнать|(?:я )?(?:хочу узнать|хочу|не знаю|не помню))[, :]+',
        '',
        value,
    )
    if stripped_value in {'на улице', 'дождь', 'снег', 'погода', 'погоду'}:
        return 'weather'
    if stripped_value in {'дата', 'дату', 'сегодняшняя дата', 'число', 'день недели'}:
        return 'date'
    # A mentioned appointment is not consent to read a private plan. Match the
    # entire request, including who it concerns. Never discard a trailing purpose.
    value = stripped_value
    if re.fullmatch(r'(?:какое )?(?:(?:мое|у меня|у нас|сегодня) ){0,2}расписание'
                    r'(?: на сегодня| сегодня| у меня| у нас)?|'
                    r'что (?:у меня |у нас )?(?:сегодня )?по расписанию(?: на сегодня)?', value):
        return 'schedule'
    if re.fullmatch(r'что (?:у меня |у нас )?(?:будет )?(?:потом|дальше|после этого)(?: по расписанию)?|'
                    r'(?:какое )?следующее (?:занятие|дело)|следующий прием', value):
        return 'what_next'
    if re.fullmatch(r'куда (?:мне|нам)(?: сейчас| дальше| теперь)?|'
                    r'(?:где )?(?:текущее занятие|занятие сейчас)', value):
        return 'where_now'

    # The existing card and schedule gates still decide access. Asking a name
    # requires only the source-qualified doctor list, never a location lookup.
    if re.fullmatch(r'как зовут (?:моего|нашего) (?:врача|доктора|специалиста)', value):
        return 'card_doctors'
    if factual == 'card_doctors':
        words = (r'(?:у меня|у нас|со мной|с нами|меня|нас|мой|мои|лечащий|сегодня|сейчас|будет|будут|'
                 r'врачи?|доктора?|специалисты?|принимает|принимают|принимать|примет|примут|'
                 r'занимается|занимаются|заниматься|прием|занятие|процедура)')
        if re.fullmatch(rf'(?:кто|какой|какие|с кем)(?: {words}){{1,7}}', value):
            return factual

    when = r'(?:(?:на )?когда|во сколько|через сколько(?: минут)?)'
    if re.fullmatch(rf'(?:{when}|какая) (?:(?:у меня|моя|у нас) )?следующая запись'
                    r'(?: к врачу| у врача| в клинике| на прием)?', value):
        return 'what_next'
    event = r'(?:прием|занятие|процедура)'
    if re.fullmatch(rf'(?:{when}|какая|какое|какой) (?:(?:у меня|у нас|мой|мое|моя|мне на|нам на|'
                    rf'сегодня|будет|начнется|начинается|следующий|следующее|следующая) ){{0,4}}{event}'
                    r'(?: у меня| у нас| сегодня| к врачу| у врача| в клинике| на прием)?|'
                    rf'{when} (?:меня|нас) (?:примет|принимает) (?:врач|доктор|специалист)|'
                    r'кто мой следующий (?:врач|доктор|специалист)', value):
        if factual in {'what_next', 'where_now'}:
            return factual
    if factual == 'where_now' and re.fullmatch(
            r'(?:куда|в какой кабинет) (?:мне |нам )?(?:(?:сейчас|дальше|теперь) )?идти'
            r'(?: сейчас| дальше| по расписанию| к врачу| на (?:прием|занятие|процедуру))?|'
            r'куда (?:мне |нам )?на (?:прием|занятие|процедуру)|'
            r'к какому (?:врачу|доктору|специалисту) (?:мне |нам )?идти|'
            r'(?:какой|где(?: находится)?) (?:мой |у меня )?кабинет|'
            r'как (?:пройти|попасть|добраться) в (?:мой )?кабинет|'
            r'(?:где|в каком кабинете) (?:у меня |мой |мое |моя )?(?:прием|занятие|процедура)', value):
        return factual
    return None


def _weather_source_place_question(value: str) -> bool:
    return bool(re.search(r'\bкако\w+\s+(?:город|мест|точк|регион)\w*\b|'
                          r'\bгде\s+(?:именно\s+)?(?:сейчас\s+)?(?:эта|такая)\s+погода\b', value))


_WEATHER_CURRENT = r'(?:сейчас|сегодня|на сегодня|на сейчас|в данный момент|в настоящее время)'
_WEATHER_PREFIX = (r'(?:(?:мишка|пожалуйста|а|ну|(?:скажи|расскажи|подскажи|покажи)(?: мне)?|узнай|'
    r'можно(?: мне)? узнать|хочу узнать|(?:я )?не (?:знаю|помню|могу вспомнить))[, :]+)*')
_WEATHER_SUFFIX = r'(?:[, ]+(?:мишка|пожалуйста|спасибо))*'


def _weather_observation_scope(value: str) -> str | None:
    """Closed current aliases; recognizing a subject never grants its qualifiers."""
    value = value.strip(' .!?…')
    context = rf'(?:{_WEATHER_CURRENT}|на улице)'
    precipitation = r'(?:дождь|снег)'
    present = (rf'(?:ид[её]т(?: ли)?(?: {context})? {precipitation}|'
        rf'{precipitation}(?: {context})? ид[её]т(?: ли)?)')
    degrees = rf'сколько(?: {context})? градусов'
    current = rf'(?:{context} ){{0,2}}(?:{present}|{precipitation}|{degrees})(?: {context}){{0,2}}'
    query = rf'{_WEATHER_PREFIX}{current}'
    if re.search(rf'\b(?:ид[её]т|{context})\b', value):
        if re.fullmatch(rf'{query}{_WEATHER_SUFFIX}', value):
            return 'configured_point'
        if re.match(rf'{query}(?=[, ]|$)', value):
            return 'unresolved_request'
    # Extra place/time words cannot become current-observation authority.
    verb = r'(?:ид[её]т|пойд[её]т|ш[её]л|будет|был)'
    if re.search(rf'\b{verb}(?:\s+[^\W\d_]+)*\s+{precipitation}\b|'
                 rf'\b{precipitation}(?:\s+[^\W\d_]+)*\s+{verb}\b', value):
        return 'unresolved_request'
    period = rf'(?:{context}|завтра|вчера|послезавтра|позавчера|будет|было)'
    if re.match(rf'{_WEATHER_PREFIX}(?:{precipitation}|{period} {precipitation})(?=[, ]|$)', value):
        return 'unresolved_request'
    if (re.search(rf'\bсколько(?: {period})? градусов\b', value)
            and re.search(rf'\b{period}\b', value)):
        return 'unresolved_request'
    return None


def conversational_information_intent(text: str) -> str | None:
    """The same scope check applies to a model action and to a direct question."""
    return dialogue_information_request(text)[0]


def dialogue_information_request(text: str) -> tuple[str | None, str | None]:
    """Return either an admitted fact, a public reply or neither for ordinary chat."""
    from .scene_menus import DAY_PERSON_TEXT, DAY_UNKNOWN_TEXT, DAY_CANCEL_TEXT
    subject = _information_subject(text)
    if subject in {'weather', 'date'}:
        return subject, None
    if day_person_location(text):
        return None, DAY_PERSON_TEXT
    if not subject:
        # «Что дальше?» alone has no appointment context outside the day menu.
        if re.search(r'\b(?:следующая запись|по расписанию)\b', text, re.I):
            scoped = day_information_intent(text)
            if scoped in {'what_next', 'schedule'}:
                return scoped, None
        return None, None
    # A broad clinical subject is not authority to read the visitor's own data.
    scoped = day_information_intent(text)
    if scoped:
        return scoped, None
    from .voice_controls import command_text
    if re.match(r'^(?:хватит|отмена|передумал[а]?)\b', command_text(text) or ''):
        return None, DAY_CANCEL_TEXT
    return None, DAY_UNKNOWN_TEXT


def _information_subject(text: str) -> str | None:
    """An early subject match still requires private scope before dispatch."""
    value = re.sub(r'\bскок\b', 'сколько', ' '.join(text.casefold().split()))
    value = re.sub(r'^(?:(?:мишка|пожалуйста)[, ]+)*(?:я )?не (?:знаю|помню|могу вспомнить)[,:]?\s+', '', value)
    if re.search(r'\b(?:не|нет)\b', value):
        return None
    # A factual noun inside play, a story or Mishka's fictional world is
    # not a request for the child's local provider facts.
    if re.search(r'\b(?:игр\w*|поигра\w*|сыгра\w*|квиз\w*|викторин\w*|сказк\w*|истори\w*|волшебн\w*|сказочн\w*)\b', value):
        return None
    if (re.search(r'\bтво\w*\b', value)
            or (re.search(r'\bу тебя\b', value) and not _weather_source_place_question(value))):
        return None
    if re.search(r'\b(?:почему|зачем|что такое|как (?:образуется|меняется|устроен[ао]?))\b', value):
        return None
    if re.search(r'\bградус\w*\b', value) and re.search(
            r'\b(?:треугольник\w*|угол\w*|квадрат\w*|окружност\w*|поворот\w*|повернут\w*|нагреть)\b', value):
        return None
    # An invitation to talk or invent together about weather is a topic.
    # A forecast (including a date or a place) still uses the fact boundary.
    if re.fullmatch(r'(?:(?:мишка|а|давай)[, ]+)*(?:поговорим|поболтаем|пофантазируем|'
                    r'что (?:интересного|мы можем сделать вместе|предложишь)|'
                    r'(?:что )?(?:придумаем|сочиним)) +(?:про погоду|о погоде)[.!?… ]*', value):
        return None
    if _weather_observation_scope(value) is not None:
        return 'weather'
    if re.search(r'\b(?:(?:не)?погод(?:а|ы|е|у|ой|ою|ам|ами|ах)?|погодн(?:ый|ая|ое|ые|ого|ой|ому|ым|ую|ых|ыми)|погодк(?:а|и|е|у|ой|ою))\b|температур[ауы]|градус(?:ов|а)?\s+(?:в|во|на)\b|(?:сколько\s+(?:градусов\s+|сейчас\s+)?(?:в|во)\s+\S+)|(?:нужно|надо|что|как)\s+(?:мне\s+)?(?:надеть|одеться)|на улице (?:дождь|снег|холодно|тепло)', value):
        return 'weather'
    # A bare place belongs only to a heard weather turn. The existing
    # dialogue-memory owner expands that follow-up into a full question.
    if re.search(r'какое?\s+(?:сегодня\s+)?число|какая\s+(?:сегодня\s+)?дата|какой\s+(?:сегодня\s+)?день|день\s+недел', value):
        return 'date'
    clinical_subject = r'(?:заняти\w*|расписани\w*|кабинет\w*|врач\w*|при[её]м\w*|доктор\w*|специалист\w*|процедур\w*)'
    owned_subject = bool(re.search(
        rf'\b(?:мой|моя|мо[её]|мои|моим|моего|моей|моему|моими|моих)\s+'
        rf'(?:(?:следующ\w*|текущ\w*|лечащ\w*)\s+)?{clinical_subject}\b|'
        rf'\bу (?:меня|нас)\s+(?:(?:сейчас|сегодня|следующ\w*)\s+)?{clinical_subject}\b|'
        rf'\b{clinical_subject}\s+у (?:меня|нас)\b', value))
    # Receiving a patient and working with a child are relations, not the
    # bare noun «приём». Keep object/partner ownership in both word orders.
    receiving = bool(re.search(r'\b(?:меня|нас)\b.{0,48}\b(?:принима(?:ет|ют|ть)|прим(?:ет|ут))\b|'
                              r'\b(?:принима(?:ет|ют|ть)|прим(?:ет|ут))\b.{0,48}\b(?:меня|нас)\b', value))
    lesson = bool(re.search(r'\b(?:со? мной|с нами)\b.{0,48}\bзанима(?:ется|ются|ться)\b|'
                           r'\bзанима(?:ется|ются|ться)\b.{0,48}\b(?:со? мной|с нами)\b', value))
    patient_relation = (receiving or lesson) and not re.search(r'\bгост\w*\b', value)
    if re.search(r'\bкуда\s+(?:(?:мне|нам)\s+)?(?:(?:сейчас|дальше|теперь)\s+)?идти\b', value):
        return 'where_now'
    request = bool(re.search(r'\b(?:кто|кого|кому|кем|какой|какие|какая|какое|каком|какому|каким|какого|какую|каких|когда|куда|где|как|сколько|что|чего|чему|чем|покажи|скажи|расскажи|узнать)\b', value))
    # A clinical noun alone does not turn a question about a profession into
    # authority to read the child's card, destination or appointment time.
    clinical_lookup = bool(re.search(
        r'\b(?:где|в какой|какой)\b.{0,32}\bкабинет\w*\b|'
        r'\bкак (?:пройти|попасть|добраться)\b.{0,32}\bкабинет\w*\b|'
        r'\bкуда (?:мне |нам )?на (?:при[её]м\w*|процедур\w*|заняти\w*)\b|'
        r'\bк какому (?:врачу|доктору|специалисту)\b.{0,24}\bидти\b|'
        r'\bгде (?:(?:сейчас|сегодня|находится) )?(?:врач|доктор|специалист)\b|'
        r'\b(?:когда|во сколько|через сколько)\b.{0,32}\b(?:при[её]м|заняти\w*|процедур\w*)\b|'
        r'\b(?:кто|какой|какие) (?:врач|врачи|доктор|доктора|специалист|специалисты)(?: сегодня| сейчас)?[.!? ]*$|'
        r'\b(?:покажи|скажи|расскажи|подскажи) (?:мне )?(?:мо[её] )?расписание\b|'
        r'\bкакое (?:сегодня )?расписание\b', value))
    if request and (owned_subject or patient_relation or clinical_lookup):
        if re.search(r'расписани', value) and not re.search(r'следующ|потом|дальше|после|когда|во сколько|через сколько|завтра|вчера', value):
            return 'schedule'
        if re.search(r'следующ|потом|дальше|после|расписани|когда|во сколько|через сколько', value):
            return 'what_next'
        if (re.search(r'\b(?:кто|с кем)\b', value) or
                (re.search(r'\b(?:какой|какие|какая)\b', value) and re.search(r'врач|доктор|специалист', value))):
            return 'card_doctors'
        return 'where_now'
    return None


def weather_request_scope(text: str | None) -> str | None:
    """Minimize this admitted factual request; scope grants no authorization."""
    if not isinstance(text, str) or conversational_information_intent(text) != 'weather':
        return None
    value = re.sub(r'\bскок\b', 'сколько', ' '.join(text.casefold().split()).strip(' .!?…'))
    if _weather_source_place_question(value):
        return 'source_place_question'
    observation = _weather_observation_scope(value)
    if observation is not None:
        return observation
    current = _WEATHER_CURRENT
    context = rf'(?:{current}|на улице|на улицу|на прогулку|для прогулки|для улицы)'
    clothes_context = (rf'(?:{context}|'
        r'в (?:дождь|снег|жару|холод|мороз)|для (?:дождя|снега|жары|холода|мороза)|'
        r'в (?:такую|эту|прохладную|холодную|т[её]плую|жаркую|дождливую|снежную|ветреную|пасмурную) погоду)')
    prefix = _WEATHER_PREFIX
    fact = (rf'(?:(?:какая|какую) )?(?:{current} )?(?:погод[ау]|температур[ау](?: воздуха)?|сколько градусов|градусов)'
        r'(?: и (?:погода|температура(?: воздуха)?))?')
    body = rf'(?:{fact}|(?:про погоду|о погоде)|как(?: {current})? погода|что(?: {current})? с погодой)'
    clothes = r'(?:что(?: мне)?(?: (?:нужно|надо))?(?: мне)? надеть|как(?: мне)? одеться|(?:нужно|надо)(?: мне)? надеть)'
    # Every word must belong to a complete supported current request. Unknown
    # place/time qualifiers are not evidence for the configured observation.
    fact_request = rf'(?:{context} ){{0,2}}{body}(?: {context}){{0,2}}'
    clothes_request = rf'(?:{clothes_context} ){{0,2}}{clothes}(?: {clothes_context}){{0,2}}'
    pattern = rf'{prefix}(?:{fact_request}|{clothes_request}){_WEATHER_SUFFIX}'
    if (re.search(r'\bтемператур[ау]\b', value)
            and not re.search(r'\b(?:погод[ау]|воздуха|на улице|на прогулку|для прогулки)\b', value)):
        return 'unresolved_request'
    if re.fullmatch(pattern, value):
        return 'configured_point'
    if os.getenv('MISHKA_VENUE_CONTEXT', 'clinical').strip().lower() == 'clinical':
        # A local qualifier cannot swallow a named city or an unsupported date.
        local = re.sub(r'\b(?:у нас|в клинике)\b', '', value, count=1)
        if local != value and re.fullmatch(pattern, ' '.join(local.split())):
            return 'configured_point'
    else:
        if re.search(r'\b(?:на выставке|у нас|в крокус\w*|в москве|в красногорске)\b', value):
            return 'configured_point'
    return 'unresolved_request'


def _named_weather_city(text: str | None) -> str | None:
    """Remove one explicit place only when the remaining current request is valid."""
    if (not isinstance(text, str) or len(text) > 512
            or any(mark in text for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`'))
            ):
        return None
    # Extracting a place is distinct from granting a factual request.
    # The router still requires a completed prior answer for "А в ...?".
    short = re.fullmatch(r"(?:а|и)\s+((?:в|во)\s+[^?!.,]+)[?!.,]*", text.strip(), re.I)
    if short:
        text = "Какая погода " + short[1]
    if weather_request_scope(text) != "unresolved_request":
        return None
    value = re.sub(r'\bскок\b', 'сколько', ' '.join(text.casefold().split()).strip(' .!?…'))
    m_short = re.fullmatch(
        r'(?:а\s+|и\s+)?(?:сколько\s+(?:градусов\s+|сейчас\s+)?(?:в|во)|(?:в|во))\s+(?P<cm>городе\s+)?(?P<city>[^\W\d_]+(?:[\s\-‐‑–][^\W\d_]+){0,3})',
        value,
    )
    if m_short and weather_city_candidate(m_short.group('city'), explicit_city=bool(m_short.group('cm'))):
        return m_short.group('city')
    candidates = set()
    temporal = {'сейчас', 'сегодня', 'завтра', 'вчера', 'послезавтра', 'позавчера',
                'утром', 'вечером', 'ночью', 'будет', 'была', 'был', 'неделе', 'неделю',
                'какая', 'какую', 'какой', 'какое', 'как', 'что', 'сколько', 'погода', 'погоду'}
    for place in re.finditer(r'\b(?:в|во|для)\s+(?P<city_marker>(?:городе|города)\s+)?', value):
        tail = value[place.end():]
        end = 0
        for word in list(re.finditer(r'[^\W\d_]+(?:[\-‐‑–][^\W\d_]+)*', tail))[:4]:
            if (word.start() == 0 or tail[end:word.start()].isspace()) and word.group() not in temporal:
                end = word.end()
                city = tail[:end]
                remaining = (value[:place.start()] + tail[end:]).strip(' ,.!?…')
                if (len(city) <= 80 and weather_request_scope(remaining) == 'configured_point'
                        and weather_city_candidate(city, explicit_city=bool(place['city_marker']))):
                    candidates.add(city)
            else:
                break
    return next(iter(candidates)) if len(candidates) == 1 else None


def lint_persona(text: str) -> tuple[bool, str | None]:
    if not isinstance(text, str) or not text.strip(): return False, "empty"
    if PERSONA_FORBIDDEN.search(text): return False, "technical_or_patronizing_word"
    return True, None

class RecordedPhraseResolver:
    """Only exact approved WAV assets may satisfy recorded phrase effects."""
    def __init__(self, manifest_path: str, *, allow_development_assets: bool = False) -> None:
        self.manifest = VoiceManifest(manifest_path, allow_development_assets=allow_development_assets)

    def resolve(self, phrase_id: str, content_hash: str = "") -> dict[str, Any] | None:
        return self.manifest.resolve(phrase_id, content_hash)

    def readiness(self) -> dict[str, Any]: return self.manifest.readiness()

    def diagnose(self, phrase_id: str, content_hash: str = "") -> dict[str, Any]:
        return self.manifest.diagnose(phrase_id, content_hash)

SCHEDULE_GUEST_TEXT = 'Пока не могу сказать, что у тебя по расписанию.'
SCHEDULE_GUEST_DAY_TEXT = SCHEDULE_GUEST_TEXT + ' Можно приложить браслет и снова нажать один.'
SCHEDULE_MISSING_TEXT = 'Я пока не вижу расписания на сегодня. Можно спросить взрослого рядом.'

class TypedInfoRenderer:
    """Render only typed provider facts; it never asks an LLM for information."""
    def __init__(self, service: Any, profile: Mapping[str, Any] | None, schedule_ref: str | None, *, now=None) -> None:
        self.service, self.profile, self.schedule_ref = service, profile, schedule_ref
        zone = stand_timezone(dict(profile) if isinstance(profile, Mapping) else None)
        self.now = now or (lambda: datetime.now(zone))

    def _select_schedule_item(self, schedule, kind):
        # Array order, a bare HH:MM and an arbitrary last item are not authority
        # to tell a child where to go now. Require explicit dated provider facts.
        now = self.now()
        if now.utcoffset() is None:
            raise ScheduleWeatherProviderError("schedule_clock_unavailable")
        candidates = []
        for item in schedule:
            if not isinstance(item, Mapping):
                continue
            status = item.get("status")
            if status not in ({"in_progress"} if kind == "where_now" else {"scheduled"}):
                continue
            try:
                start = datetime.fromisoformat(str(item.get("start_at") or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if start.utcoffset() is None:
                continue
            if kind == "what_next" and start < now:
                continue
            if kind == "where_now" and (start > now or start.astimezone(now.tzinfo).date() != now.date()):
                continue
            candidates.append((start, item))
        candidates.sort(key=lambda pair: pair[0])
        if not candidates or (kind == "where_now" and len(candidates) != 1) or (len(candidates)>1 and candidates[0][0]==candidates[1][0]):
            raise ScheduleWeatherProviderError("schedule_current_item_unavailable")
        return candidates[0][1]

    def _schedule_text(self, item: Mapping[str, Any], *, include_location: bool) -> str:
        now = self.now()
        start = datetime.fromisoformat(str(item["start_at"]).replace("Z", "+00:00")).astimezone(now.tzinfo)
        day = "Сегодня" if start.date() == now.date() else start.strftime("%d.%m.%Y")
        # Use the same dated instant used for selection, not a stale/conflicting
        # HH:MM or provider countdown. A future-day appointment must be labelled.
        text = f"Твоё расписание: {day} в {start:%H:%M} — {item['title']}"
        if include_location:
            if item.get("room"):
                text += f", кабинет {item['room']}"
            if item.get("floor") is not None:
                text += f", {item['floor']} этаж"
        return text

    async def _schedule_overview(self, *, retry_button=False) -> dict[str, str]:
        prefix = 'Твоё расписание: '
        if not isinstance(self.profile, Mapping):
            return {'kind': 'schedule', 'text': SCHEDULE_GUEST_DAY_TEXT if retry_button else SCHEDULE_GUEST_TEXT}
        missing = {'kind': 'schedule', 'text': SCHEDULE_MISSING_TEXT}
        if not self.profile:
            return missing
        if not callable(getattr(self.service, 'schedule', None)):
            raise ScheduleWeatherProviderError('typed_information_unavailable')
        try:
            schedule = validate_schedule(await self.service.schedule(dict(self.profile), self.schedule_ref or ''))
        except ScheduleWeatherSchemaError as exc:
            if str(exc) == 'schedule_data_unavailable':
                return missing
            raise
        now = self.now()
        if now.utcoffset() is None:
            raise ScheduleWeatherProviderError('schedule_clock_unavailable')
        today = []
        for item in schedule:
            if item.get('status') not in {'scheduled', 'in_progress'}:
                continue
            try:
                start = datetime.fromisoformat(str(item.get('start_at') or '').replace('Z', '+00:00'))
            except ValueError:
                continue
            if start.utcoffset() is not None and start.astimezone(now.tzinfo).date() == now.date():
                today.append((start.astimezone(now.tzinfo), item))
        if not today:
            return missing
        today.sort(key=lambda pair: pair[0])
        items = '; '.join(f'в {start:%H:%M} — {item["title"]}' for start, item in today[:4])
        partial = ' Это часть твоего расписания.' if len(today) > 4 else ''
        return {'kind': 'schedule', 'text': prefix + f'сегодня {items}.' + partial}

    def _card_doctors_text(self):
        profile = self.profile or {}
        names, visit = profile.get('card_doctor_names'), profile.get('card_visit_date')
        if profile.get('card_doctors_source') == 'expo.phone.v1':
            from .identity import _card_doctor_facts, IdentityValidationError
            try:
                names = _card_doctor_facts(profile)['card_doctor_names']
            except (IdentityValidationError, KeyError):
                raise ScheduleWeatherProviderError('card_doctors_unavailable') from None
            if not names:
                return 'В твоей карточке пока не выбраны врачи. Даты и времени приёма у меня нет.'
            preview = ', '.join(names[:2])
            partial = ' Это часть списка.' if len(names) > 2 else ''
            return f'В твоей карточке по порядку указаны: {preview}.{partial} Даты, времени и кабинета у меня нет.'
        if (profile.get('card_doctors_source') != 'data14.v1' or not isinstance(names, list)
                or not 1 <= len(names) <= 32 or not all(isinstance(name, str) and 1 <= len(name) <= 160 for name in names)
                or not isinstance(visit, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', visit)):
            raise ScheduleWeatherProviderError('card_doctors_unavailable')
        try:
            visit_date = date.fromisoformat(visit)
        except ValueError:
            raise ScheduleWeatherProviderError('card_doctors_unavailable') from None
        current = self.now().astimezone(ZoneInfo('Europe/Moscow')).date()
        label = 'сегодня' if visit_date == current else visit_date.strftime('%d.%m.%Y')
        preview = ', '.join(names[:2])
        partial = ' Это часть списка.' if len(names) > 2 else ''
        return f'В твоей карточке на {label} указаны: {preview}.{partial} Точного плана, времени и кабинета у меня нет.'

    @staticmethod
    def _weather_text(weather):
        if weather.get('kind') == 'clarify':
            opts = ', '.join(str(o) for o in (weather.get('options') or [])[:3])
            return f'Уточни, пожалуйста, какой именно город ты имеешь в виду: {opts}?' if opts else 'Уточни, пожалуйста, какой именно город ты имеешь в виду?'
        # Fresh observations report current conditions; cached forecasts stay explicitly labeled as forecasts.
        summary = str(weather['summary']).strip().rstrip('.!')
        if weather.get('kind') == 'cached_stale':
            text = f'По сохранённым данным погоды: {summary}. Без интернета свежую погоду сейчас не обновить.'
        elif weather.get('kind') == 'forecast':
            text = f'По прогнозу на сегодня: {summary}.'
        elif weather.get('source') == 'open_meteo' and weather.get('city'):
            text = f"В городе {weather['city']}: сейчас {summary}."
        else:
            text = f'Прогноз погоды на сегодня: сейчас {summary}.'
        temperature = weather.get('temperature_c')
        if type(temperature) not in (int, float) or not math.isfinite(temperature) or not -100 <= temperature <= 70:
            return text
        clothes = ('Для прогулки пригодятся тёплая куртка и шапка.' if temperature <= 5 else
                   'На прогулку можно взять куртку.' if temperature <= 15 else
                   'Для прогулки подойдёт лёгкая одежда.')
        condition = weather.get('condition')
        rain = ' Если пойдёшь гулять, пригодится дождевик.' if condition in {
            'drizzle','light-rain','rain','moderate-rain','heavy-rain','continuous-heavy-rain',
            'showers','wet-snow','thunderstorm-with-rain','thunderstorm-with-hail'} else ''
        return text + ' ' + clothes + rain

    def _date_text(self) -> str:
        timezone = stand_timezone(dict(self.profile) if isinstance(self.profile, Mapping) else None)
        current = self.now().astimezone(timezone)
        return self._spoken_date(current.date())

    @staticmethod
    @lru_cache(maxsize=4)
    def _spoken_date(current: date) -> str:
        months = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")
        # This typed date knows the grammatical case; generic digit
        # normalization cannot infer it from an arbitrary utterance.
        from num2words import num2words
        day = num2words(current.day, lang="ru", to="ordinal", gender="neuter")
        year = num2words(current.year, lang="ru", to="ordinal", case="genitive")
        return f"Сегодня {day} {months[current.month - 1]} {year} года."

    async def render(self, kind: str, *, allow_demo: bool = False, schedule_retry_button: bool = False,
                     weather_scope: str | None = None, weather_query: str | None = None) -> dict[str, Any]:
        if kind == "menu":
            from .clinic_content import MENU_BACK_GUIDE
            return {"kind": "menu", "text": "Один — расписание. Два — дата. Три — погода. " + MENU_BACK_GUIDE}
        if kind == "date":
            return {"kind": "date", "text": self._date_text()}
        if kind == 'card_doctors':
            return {'kind':kind, 'text':self._card_doctors_text()}
        if kind == 'schedule':
            return await self._schedule_overview(retry_button=schedule_retry_button)
        if kind not in {"weather", "what_next", "where_now"}:
            raise ValueError("unknown typed information kind")
        if kind == 'weather' and weather_scope != 'configured_point':
            requested_city = (_named_weather_city(weather_query)
                              if weather_scope in ('unresolved_request', 'requested_place') else None)
            if requested_city is not None:
                if self.service is None or not callable(getattr(self.service, 'weather', None)):
                    raise ScheduleWeatherProviderError('typed_information_unavailable')
                named_weather = getattr(self.service, 'weather_for_city', None)
                if callable(named_weather):
                    try:
                        weather = await named_weather(requested_city, {}, '',
                                                      allow_demo=allow_demo)
                    except ScheduleWeatherProviderError as exc:
                        if str(exc) == 'weather_city_offline':
                            return {'kind': kind, 'text': 'Сейчас нет интернета, поэтому не могу проверить погоду в этом городе.'}
                        if str(exc) == 'weather_city_not_found':
                            return {'kind': kind, 'text': 'Не удалось найти такой город. Назови его точнее.'}
                        raise
                else:
                    weather = await self.service.weather({}, '', allow_demo=allow_demo)
                    if not weather_city_matches(requested_city, weather.get('city')):
                        weather = None
                if weather is not None:
                    return {'kind': kind, 'text': self._weather_text(weather), 'source': weather['source'],
                            'weather_scope': 'configured_point'}
                return {'kind': kind, 'text': 'Погоду в этом месте проверить не могу.'}
            limitations = {
                'requested_place': 'Погоду в этом месте проверить не могу.',
                'source_place_question': 'Название города мне не передали. Точно назвать его не могу.',
                'unsupported_time': 'Погоду на этот день проверить не могу.',
                'unresolved_request': 'На этот вопрос о погоде ответить не могу.',
            }
            if isinstance(weather_scope, str) and weather_scope in limitations:
                return {'kind': kind, 'text': limitations[weather_scope]}
            raise ScheduleWeatherProviderError('weather_request_scope_unavailable')
        if self.service is None or (kind != "weather" and not isinstance(self.profile, Mapping)):
            raise ScheduleWeatherProviderError("typed_information_unavailable")
        # Production services expose independent typed calls so a weather
        # outage does not make the child's schedule unavailable, and vice versa.
        if kind == "weather":
            # The aggregate report can read appointments even for an empty profile.
            # A public weather question never authorizes that call or needs a card.
            if not callable(getattr(self.service, "weather", None)):
                raise ScheduleWeatherProviderError("typed_information_unavailable")
            weather = await self.service.weather({}, "", allow_demo=allow_demo)
            return {"kind": kind, "text": self._weather_text(weather), "source": weather["source"]}
        if kind in {"what_next", "where_now"} and callable(getattr(self.service, "schedule", None)):
            schedule = await self.service.schedule(dict(self.profile), self.schedule_ref or "")
            item = self._select_schedule_item(schedule, kind)
            return {"kind": kind, "text": self._schedule_text(item, include_location=kind == "where_now")}
        report = await self.service.build(dict(self.profile or {}), self.schedule_ref or "")
        report = validate_report(report, allow_demo=allow_demo)
        item = self._select_schedule_item(report["schedule"], kind)
        return {"kind": kind, "text": self._schedule_text(item, include_location=kind == "where_now"), "source": report["source"]}


class CanonicalContentCatalog:
    """Single content boundary: one validated scenario and immutable manifests."""
    STORY_IDS = (
        "fixed_aibolit_v1", "fixed_squirrel_v1", "fixed_lukomorye_v1",
        "fixed_soft_paws_star_v1", "fixed_neznayka_v1",
    )

    def __init__(self, root: str, *, allow_development_assets: bool = False) -> None:
        from pathlib import Path
        from .canonical_contract import FixedStoryManifest, GAME_CATALOG, canonical_state_nodes
        from app.scenarios.canonical_graph import load_canonical_scenario_document
        self.root = Path(root)
        self.allow_development_assets = bool(allow_development_assets)
        self.voice = VoiceManifest(
            self.root / "audio" / "voice_manifest.json",
            allow_development_assets=self.allow_development_assets,
        )
        self.stories = FixedStoryManifest(self.root / "stories" / "fixed_manifest.json", self.root.parent)
        self.nodes = canonical_state_nodes()
        self.games = {str(item["game_id"]): dict(item) for item in GAME_CATALOG}
        self._report_cache: dict[str, Any] | None = None
        self.scenario = load_canonical_scenario_document(
            self.root / "scenarios" / "canonical_product_v1.json"
        )

    @property
    def has_errors(self) -> bool:
        return not self.voice.readiness()["ready"] or set(self.scenario.get("states", {})) != set(self.nodes)

    def report(self) -> dict[str, Any]:
        if self._report_cache is not None:
            return dict(self._report_cache)
        fixed = {story_id: bool(self.stories.get_verified(story_id)) for story_id in self.STORY_IDS}
        placeholder = bool(self.stories.get_development_placeholder()) if self.allow_development_assets else False
        effective_fixed = all(fixed.values()) or (self.allow_development_assets and placeholder)
        result = {
            "contract": self.scenario.get("contract"),
            "scenario_id": self.scenario.get("scenario_id"),
            "scenario_version": self.scenario.get("version"),
            "langgraph_authorization": self.scenario.get("langgraph_authorization") is True,
            "state_nodes": len(self.nodes),
            "voice": self.voice.readiness(),
            "fixed_stories": fixed,
            "development_placeholder_available": placeholder,
            "ready": not self.has_errors and effective_fixed,
        }
        self._report_cache = dict(result)
        return result

    def get(self, scenario_id: str) -> dict[str, Any]:
        if str(scenario_id) != str(self.scenario.get("scenario_id")):
            raise KeyError(f"unknown canonical scenario: {scenario_id}")
        return dict(self.scenario)

    def game(self, game_id: str) -> dict[str, Any] | None:
        item = self.games.get(str(game_id))
        return dict(item) if item is not None else None

    def story(self, story_id: str) -> dict[str, Any] | None:
        verified = self.stories.get_verified(str(story_id))
        if verified is not None:
            return verified
        if self.allow_development_assets and self.stories.get_development_placeholder() is not None:
            item = self.stories.stories.get(str(story_id))
            return dict(item) if isinstance(item, dict) else None
        return None
