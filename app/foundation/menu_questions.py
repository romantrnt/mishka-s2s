"""Closed questions *about* a control. An explanation can never press it.

No visit data, free text, catalogue labels or ASR fragments in replies. The
canonical page (including the current handset state) owns each action.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .menu_content import numbered_choice
from .voice_controls import direct_call, spoken_turn


@dataclass(frozen=True)
class Question:
    kind: str  # wake | check | addressed | question
    subject: int | str | None = None


# Forms used in "что на ...", "зачем ...", "про ...", etc. A number
# alone is never a question; leave it to the current choice parser.
_BUTTONS = (
    "первая первую первой единица единицу единичка единичку единичке",
    "вторая вторую второй двойка двойку двойке двоечка двоечку двоечке",
    "третья третью третьей тройка тройку тройке троечка троечку троечке",
    "четвертая четвертую четвертой четверка четверку четверке четверочка четверочку четверочке",
    "пятая пятую пятой пятерка пятерку пятерке пятерочка пятерочку пятерочке",
    "шестая шестую шестой шестерка шестерку шестерке шестерочка шестерочку шестерочке",
    "седьмая седьмую седьмой семерка семерку семерке семерочка семерочку семерочке",
)
_INFLECTED = {word: i for i, forms in enumerate(_BUTTONS, 1) for word in forms.split()}
_SUBJECT = re.compile(
    r"(?:а )?(?:пожалуйста )?"
    r"(?:(?:подскажи(?: мне)?|объясни(?: мне)?|скажи(?: мне)?|расскажи(?: мне)?|"
    r"можешь (?:сказать|подсказать|объяснить|рассказать))(?: пожалуйста)? )?"
    r"(?:(?:что (?:такое|значит|означает|за|делает|на|будет на)|как работает|"
    r"(?:для чего|зачем)(?: нужна)?|про что|"
    r"что (?:будет|произойдет) если (?:я )?(?:нажму|нажать)(?: на)?|"
    r"про) )"
    r"(?P<subject>.+?)(?: пожалуйста)?"
)
_CHAT_FOUR = r"(?:4|четыре|четырьмя|четверк(?:а|у|и|е|ой)|четверт(?:ая|ой|ую) кнопк(?:а|у|и|е|ой))"
_CHAT_SIX = r"(?:6|шесть|шести|шестью|шестерк(?:а|у|и|е|ой)|шест(?:ая|ой|ую) кнопк(?:а|у|и|е|ой))"
_CHAT_DIFFERENCE = re.compile(
    rf"(?:а )?(?:чем (?:{_CHAT_FOUR} отличается от {_CHAT_SIX}|"
    rf"отличается {_CHAT_FOUR} от {_CHAT_SIX}|"
    rf"{_CHAT_SIX} отличается от {_CHAT_FOUR}|"
    rf"отличается {_CHAT_SIX} от {_CHAT_FOUR}|"
    rf"отличаются {_CHAT_FOUR} и {_CHAT_SIX}|"
    rf"отличаются {_CHAT_SIX} и {_CHAT_FOUR})|"
    rf"в чем разница между (?:{_CHAT_FOUR} и {_CHAT_SIX}|{_CHAT_SIX} и {_CHAT_FOUR}))"
)


def _button(subject):
    if subject in {"стрелка", "стрелочку", "стрелочка", "стрелке", "стрелочке", "стрелку"}:
        return 7
    control = r"(?:кноп(?:к|очк)[ауие]|цифр[ауе]|циферк[ауе])"
    number = re.fullmatch(rf"(?:{control} (?:номер )?|номер )?([а-я]+|[1-7])(?: {control})?", subject)
    if not number:
        return None
    return _INFLECTED.get(number[1]) or numbered_choice(number[1])


def _subject_query(value, kind):
    if _CHAT_DIFFERENCE.fullmatch(value):
        return Question(kind, "compare_chat")
    query = _SUBJECT.fullmatch(value)
    if not query:
        return None
    what = query["subject"]
    if re.fullmatch(r"(?:(?:новая|своя) (?:история|сказка)|(?:новую|свою) (?:историю|сказку))", what):
        return Question(kind, "story")
    slot = _button(what)
    return Question(kind, slot) if slot is not None else None


_ASSIST = r"(?:пожалуйста )?помоги(?:те)?(?: пожалуйста)?(?: мне)?(?: пожалуйста)?"
_ASSISTED_CONTROL = re.compile(
    rf"{_ASSIST} (?:как )?(?:мне )?(?:нажать|нажимать|найти|выбрать|показать) "
    r"(?:на )?(?P<slot>.+?)(?: пожалуйста)?"
)
_HELP_AND_QUESTION = re.compile(
    rf"(?:(?P<before>.{{1,160}}?) {_ASSIST}|{_ASSIST} (?P<after>.{{1,160}}))"
)


def assisted_menu_question(text) -> Question | None:
    """Match an entire operation, not a keyword near a possible disclosure.

    'Help me press five' and 'What does five do? Help me' are requests for
    guidance, not confirmation of an operator call. 'I need help', asking for
    an adult or describing distress is *not* in this grammar. A standalone
    'help me!' also cannot match. The safety gate still receives all words.
    """
    raw = str(text or "")
    if not re.search(r"\bпомоги(?:те)?\b", raw, re.I):
        return None
    addressed, _, value = direct_call(spoken_turn(raw))
    if not value:
        return None
    # A caller need not put the addressee first. Remove a vocative only
    # within this closed operation, never from the transcript or a title.
    if tail := re.fullmatch(r"(.+?) (?:мишка|здоровяк)(?: пожалуйста)?", value):
        addressed, value = True, tail[1]
    if inline := re.fullmatch(rf"({_ASSIST}) (?:мишка|здоровяк) (.+)", value):
        addressed, value = True, f"{inline[1]} {inline[2]}"
    kind = "addressed" if addressed else "question"
    if task := _ASSISTED_CONTROL.fullmatch(value):
        slot = _button(task["slot"])
        if slot:
            return Question(kind, slot)
    from .help_commands import new_story_guidance
    if new_story_guidance(value):
        return Question(kind, "story")
    pair = _HELP_AND_QUESTION.fullmatch(value)
    if not pair:
        return None
    named, _, question = direct_call(pair["before"] or pair["after"])
    question = re.sub(r"^(?:я )?(?:не понимаю|не знаю|забыл[а]?) ", "", question)
    return _subject_query(question, "addressed" if addressed or named else "question")


def parse_menu_question(text) -> Question | None:
    addressed, definite, value = direct_call(spoken_turn(text))
    if not value:
        return Question("check" if definite else "wake") if addressed else None
    return _subject_query(value, "addressed" if addressed else "question") or assisted_menu_question(text)


ROOT_REPLIES = {
    1: "Здесь можно выбрать игру. Нажми один.",
    2: "На двойке я читаю готовые сказки.",
    4: "На четвёрке я расскажу о клинике и подскажу, как что-то спросить.",
    5: "Нажми пять, если хочешь рассказать, что случилось. Я тебя выслушаю.",
    6: "На шестёрке мы можем просто поболтать.",
    7: "Здесь можно узнать про свой день и погоду.",
    "compare_chat": "На четвёрке я расскажу о клинике. А на шестёрке мы просто болтаем.",
}
# Keys are stable action IDs, never an assumed position in a submenu.
ACTION_REPLIES = {
    "free_lights": "Нажимай на кнопки. Огоньки будут меняться.",
    "catch_light": "Нажми кнопку с огоньком. Потом найди следующий огонёк.",
    "find_pair": "Горят два огонька. Нажми каждую из этих кнопок.",
    "press_together": "Горят два огонька. Нажми обе кнопки вместе.",
    "quiz": "Я задам вопрос, а ты выберешь ответ.",
    "repeat_pattern": "Посмотри, как загораются кнопки. Потом повтори за огоньками.",
    "odd_one_out": "Я назову несколько слов. Выбери лишнее.",
    "word_game": "Мы будем играть в слова. Здесь можно отвечать голосом.",
    "clinic": "Я расскажу, что есть в клинике.",
    "tell": "Я подскажу слова, чтобы сказать взрослому, что тебе нужно.",
    "ask": "Я подскажу, как задать вопрос взрослому.",
    "schedule": "Здесь можно спросить про расписание.",
    "date": "Я скажу, какое сейчас число.",
    "weather": "Я расскажу, какая на улице погода.",
    "what_next": "Здесь можно спросить, что будет дальше.",
    "where_now": "Здесь можно спросить про занятие.",
    "card_doctors": "Здесь можно узнать о врачах из своей карточки.",
}
BACK = "Стрелочка вернёт тебя в меню."
NEXT = "На шестёрке можно услышать другие варианты."
NO_ACTION = "Здесь эта кнопка не нужна. Выбери другую."
FIXED_TALE = "Я прочитаю выбранную сказку."
READY_STORY = "Я расскажу выбранную историю."
CHECK = "Я здесь. Про какую кнопку рассказать?"
PUBLIC_ANSWERS = (*ROOT_REPLIES.values(), *ACTION_REPLIES.values(), BACK, NEXT,
                  NO_ACTION, FIXED_TALE, READY_STORY, CHECK)


def control_reply(slot, page):
    if page is None:
        return ROOT_REPLIES.get(slot)
    action = page.action_for(slot)
    if action is None:
        return NO_ACTION
    kind, key = action
    if kind == "back":
        return BACK
    if kind == "next_page":
        return NEXT
    if kind != "select":
        return None
    if page.scene == "fixed_story_menu":
        return FIXED_TALE
    if page.scene == "personal_story_theme":
        return READY_STORY
    return ACTION_REPLIES.get(key)
