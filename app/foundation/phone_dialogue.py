"""Small trusted product projection for the voice model, not an action resolver.

The static design and Home map describe the product, not a sensor observation.
Only canonical application state can attest a currently advertised control.
No child/profile data, private menu labels or hardware identifiers enter here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Mapping

from .voice_controls import command_text

_HOME = {
    "game_menu": "игры", "fixed_story_menu": "сказки",
    "personal_story_theme": "новая сказка", "support_menu": "рассказать или спросить",
    "wellbeing_check": "помощь", "bear_dialogue": "разговор",
    "schedule_weather": "день и планы",
}
_SCENE = {
    "root_menu": "главное меню", "menu_ready": "главное меню",
    "bear_dialogue": "разговор", "support_intake": "рассказ или вопрос",
    "game_active": "игра", "game_menu": "выбор игры",
    "fixed_story_menu": "выбор сказки", "fixed_story_choice_wave": "выбор сказки",
    "personal_story_theme": "новая сказка", "support_menu": "выбор темы",
    "schedule_weather": "день и планы", "wellbeing_check": "помощь",
    "fixed_story_playing": "сказка", "story_paused": "пауза сказки",
    "personal_story_playing": "сказка",
}


def _encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class PhoneDialogueFacts:
    # Constructed only from closed values in build_phone_facts.
    encoded: str

    def block(self):
        return "PHONE_CONTEXT_DATA=" + self.encoded


def build_phone_facts(state: Mapping | None = None, *, hardware_mode="unknown",
                      scope="unknown", menu_return_to_dialogue=False):
    from .canonical_contract import BUTTON_MODES
    from .led_contract import BUTTON_LED_COLORS
    colors = {"red":"красный", "orange":"оранжевый", "yellow":"жёлтый", "green":"зелёный",
              "cyan":"голубой", "blue":"синий", "purple":"фиолетовый"}
    state = state or {}
    home = {str(key): _HOME[mode] for key, mode in BUTTON_MODES.items()}
    mode = state.get("mode")
    current = {}
    expected = state.get("expected_inputs") or ()
    active = state.get("interaction_active") is True
    trusted = (active and state.get("safety_severity", "none") == "none"
               and scope in {"ordinary", "offer_ready", "offer_waiting", "notice"})

    def add(button, label):
        if f"button_{button}" in expected:
            current[str(button)] = label

    if trusted and mode == "bear_dialogue":
        if scope in {"offer_ready", "offer_waiting"}:
            add(7, "отказаться от предложения и продолжить разговор")
            if scope == "offer_ready":
                add(1, "принять предложение")
        elif scope == "notice":
            add(7, "отменить предложение и продолжить разговор")
        else:
            add(7, "вернуться в главное меню")
    elif trusted and scope == "ordinary":
        if mode in {"root_menu", "menu_ready"} and state.get("silent_mode") is not True:
            for slot, label in home.items():
                if "button" in expected:
                    current[slot] = label
                else:
                    add(slot, label)
        elif mode == "support_intake":
            add(7, "вернуться к разговору" if menu_return_to_dialogue else "вернуться в главное меню")
        elif mode == "game_active":
            role = state.get("game_seven_action")
            if role in {"play", "hold"}:
                current["7"] = ("короткое нажатие участвует в игре; удержание выходит из игры"
                                if role == "play" else "удержание выходит из игры")
        elif (mode in {"game_menu", "fixed_story_menu", "personal_story_theme", "support_menu", "schedule_weather"}
              and state.get("scene_menu_active") == mode and state.get("scene_menu_phase") == "ready"):
            page = state.get("scene_menu_descriptor")
            if isinstance(page, Mapping) and page.get("scene") == mode:
                # The committed current page, not model/history labels. Only
                # generic selection functions, never private catalogue titles.
                slots = {item["slot"] for item in page.get("items", ())
                         if isinstance(item, Mapping) and type(item.get("slot")) is int
                         and 1 <= item["slot"] <= 5}
                for slot in page.get("buttons", ()):
                    if type(slot) is not int or f"button_{slot}" not in expected:
                        continue
                    if slot in slots:
                        current[str(slot)] = "выбрать один из вариантов текущего меню"
                    elif slot == 6:
                        current["6"] = ("придумать свою сказку" if mode == "personal_story_theme"
                                        else "следующая страница вариантов")
                    elif slot == 7:
                        current["7"] = "вернуться к разговору" if menu_return_to_dialogue else "вернуться в главное меню"
        elif mode in {"fixed_story_playing", "personal_story_playing", "story_paused"}:
            add(6, "продолжить сказку" if mode == "story_paused" else "поставить сказку на паузу")
            add(7, "закончить сказку и вернуться к разговору" if menu_return_to_dialogue
                else "закончить сказку и вернуться к выбору сказок")

    return PhoneDialogueFacts(_encode({
        "design": {"body": "матовый бирюзовый корпус", "paw": "белая лапа",
                   "buttons": 7, "handset": "телефонная трубка",
                   "button_colors": {str(slot): colors[color] for slot, color in BUTTON_LED_COLORS.items()},
                   "indicators": "подсветка цифр и значков видна, когда они светятся"},
        "home": home,
        "persona": {"voice": "сказочный Мишка, голос в телефоне", "maker": "Архидиджитал",
                    "real_person_or_bear": False, "camera": False, "external_contact": False},
        "current": {
            "scene": _SCENE.get(mode, "unknown"),
            "buttons": current,
            "interaction_active": active,
            "interface": hardware_mode if hardware_mode in {"physical", "simulator", "fake"} else "unknown",
            "actual_lighting": "unknown",
        },
    }))


PHONE_FACT_RULES = (
    " PHONE_CONTEXT_DATA — описание именно этого телефона и известного режима. "
    "home — назначение кнопок в обычном голосовом главном меню; current.buttons — подтверждённые действия сейчас. "
    "При вопросе о кнопках различай эти значения, не выдавай карту меню за текущие действия. "
    "Пустая карта current не доказывает, что кнопок нет. Не угадывай, что сейчас светится, "
    "на какую кнопку показывают, где стоит телефон или что делает человек. "
    "Номер или значок можно назвать для понятного объяснения. Объяснение не запускает действие."
)


@dataclass(frozen=True)
class PhoneQuestion:
    kind: str
    slot: int | None = None

    def block(self):
        return "PHONE_QUESTION_DATA=" + _encode({"kind": self.kind, "slot": self.slot})


_ORD = (
    ("1", "один", "первая", "первую", "первой", "первый"),
    ("2", "два", "вторая", "вторую", "второй"),
    ("3", "три", "третья", "третью", "третьей", "третий"),
    ("4", "четыре", "четвертая", "четвертую", "четвертой", "четвертый"),
    ("5", "пять", "пятая", "пятую", "пятой", "пятый"),
    ("6", "шесть", "шестая", "шестую", "шестой"),
    ("7", "семь", "седьмая", "седьмую", "седьмой"),
)
_SLOTS = {word: i for i, words in enumerate(_ORD, 1) for word in words}
_CONTROLS = re.compile(
    r"(?:(?:что (?:это )?за|зачем (?:здесь |тут )?(?:нужны )?|для чего (?:нужны )?|"
    r"что (?:означают|делают)|как работают) (?:эти |твои |все )?кнопки"
    r"|(?:сколько (?:здесь |тут |на телефоне )?кнопок|какие (?:здесь |тут |на телефоне )?кнопки)"
    r"|(?:что (?:это )?за|зачем (?:нужна )?|для чего (?:нужна )?|что (?:означает|делает)) "
    r"(?:эта |твоя )?стрелочка)"
)
# Complete informational utterances only. "Нажми семь", a story about a button,
# and mixed/urgent requests are not converted into device questions.
def phone_question(text, history=()):
    if not isinstance(text, str) or len(text) > 160:
        return None
    value = command_text(text)
    if not value:
        return None
    value = re.sub(r"^а\s+", "", value).strip()
    if _CONTROLS.fullmatch(value):
        return PhoneQuestion("control", 7) if "стрелочка" in value else PhoneQuestion("controls")
    from .menu_questions import parse_menu_question
    # Reuse the product's established control-number/inflection grammar.
    # Bare numbers and a quoted/reported command have no information authority.
    menu_question = parse_menu_question(text)
    if menu_question and menu_question.kind in {"question", "addressed"}:
        if type(menu_question.subject) is int:
            return PhoneQuestion("control", menu_question.subject)
        if menu_question.subject == "compare_chat":
            return PhoneQuestion("compare_chat")
    if re.fullmatch(r"(?:какого цвета (?:у тебя |этот |твой )?телефон|какого цвета (?:твоя )?лапа|какого цвета (?:у тебя )?кнопки|как (?:выглядит (?:твой |этот )?телефон|выглядит твоя лапа))", value):
        return PhoneQuestion("appearance")
    if re.fullmatch(r"(?:почему (?:эти )?кнопки (?:не )?(?:горят|светятся)|почему не (?:горит|светится) (?:кнопка|цифра)|зачем (?:кнопки|цифры) светятся)", value):
        return PhoneQuestion("lighting")
    if re.fullmatch(r"(?:как (?:вернуться|попасть) в (?:главное )?меню|какая кнопка (?:для игр|для сказок|для разговора)|как (?:выбрать|найти) (?:игры|сказки|разговор))", value):
        return PhoneQuestion("navigation")
    if re.fullmatch(r"(?:что ты умеешь|что умеет (?:этот |твой )?телефон|что можно делать (?:с этим телефоном|на этом телефоне))", value):
        return PhoneQuestion("capabilities")
    if re.fullmatch(r"(?:ты настоящий (?:медведь|мишка)|ты человек|ты робот|кто ты|кто тебя (?:сделал|создал)|как ты (?:живешь|говоришь) в телефоне)", value):
        return PhoneQuestion("identity")
    if re.fullmatch(r"(?:где ты(?: сейчас)?|где стоит (?:этот |твой )?телефон)", value):
        return PhoneQuestion("location")
    # Resolve an elliptical question only inside a bounded chain of committed
    # device questions. ASR may omit '?' from "А седьмая"; a bare number is
    # still not an information request.
    def elliptical(raw):
        spoken = command_text(raw)
        if not spoken:
            return None
        lead = spoken.startswith("а ")
        item = spoken[2:] if lead else spoken
        interrogative = raw.rstrip().endswith("?") or (lead and item not in {
            "1","2","3","4","5","6","7","один","два","три","четыре","пять","шесть","семь"})
        if not interrogative:
            return None
        if item in _SLOTS:
            return PhoneQuestion("control", _SLOTS[item])
        if item in {"эта", "эта кнопка", "вот эта"}:
            return PhoneQuestion("clarify_control")
        return None

    result = elliptical(text)
    if result:
        for prior, answer in reversed(tuple(history)[-3:]):
            if not prior or not answer:
                break
            earlier = phone_question(prior)
            if earlier and earlier.kind in {"controls", "control", "navigation", "lighting", "compare_chat"}:
                return result
            if elliptical(prior) is None:
                break
    return None


PHONE_QUESTION_RULES = (
    " Ответь на этот вопрос о реальном устройстве обычной речью, не запускай режим. "
    "Для общего вопроса достаточно назвать назначение и несколько понятных примеров; "
    "для конкретного номера объясни его роль сейчас, если она известна, и при необходимости в главном меню. "
    "Не утверждай, что видишь конкретную кнопку или включённый свет; если без номера нельзя понять, уточни только номер. "
    "На вопрос о себе отвечай честно как голос сказочного Мишки в устройстве. "
    "Не добавляй посторонний вопрос, предложение игры или обещание."
)
