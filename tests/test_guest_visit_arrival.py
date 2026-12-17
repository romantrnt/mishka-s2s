"""Owned guest PCM: separate a child's name from the trip to the clinic."""
import json

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_guest_self_introduction import PHASES, check_state, name_capture, submit, utter


OWN = (
    ("Я пришёл сюда с бабушкой и дедушкой, меня зовут Тимур", "Тимур"),
    ("Я пришла в клинику с мамой а меня зовут Лейла", "Лейла"),
    ("Я приехал сюда вместе с папой мне пять с половиной и меня зовут Али‑Муса", "Али‑Муса"),
    ("С мамой и папой я сюда пришёл и меня зовут Андрей", "Андрей"),
    ("В клинику я пришла с мамой и меня зовут Саида", "Саида"),
    ("Я впервые здесь, меня зовут МухӀаммад", "МухӀаммад"),
    ("Я здесь в первый раз вместе с мамой, меня зовут Амина-Хадиджа", "Амина-Хадиджа"),
    ("Меня зовут Рамазан я приехал сюда с папой и сестрой", "Рамазан"),
    ("Ой, я в клинике вместе с мамой и меня зовут Лейла", "Лейла"),
    ("Мы пришли в клинику с мамой мне пять с половиной меня зовут Лейла", "Лейла"),
    ("Я только что пришёл с папой, меня зовут Амир", "Амир"),
    ("В эту клинику я сегодня пришла с папой, меня зовут Рита", "Рита"),
    ("Меня зовут Андрюша я пришёл с мамой и мне шесть с половиной", "Андрюша"),
    ("Меня зовут Эм", "Эм"),
    ("Андрюша меня зовут", "Андрюша"),
    ("Ой я пришла сюда с мамой и папой и меня зовут Марьям", "Марьям"),
    ("Ой я в клинике с дедушкой меня зовут Марат", "Марат"),
    ("В школу ещё не хожу, меня зовут Зарина", "Зарина"),
)
REJECT = (
    "Она пришла в клинику с мамой, меня зовут Аня",
    "С мамой и папой она сюда пришла и меня зовут Рита",
    "Я приехал сюда с папой, а её зовут Маша",
    "Я в клинике вместе с мамой и её зовут Лейла",
    "Я впервые здесь",
    "Мы пришли в клинику с мамой",
    "С мамой и папой я сюда пришёл, как меня зовут?",
    "Мама сказала в клинике с папой меня зовут Андрей",
    "Мама сказала я пришла в клинику с мамой меня зовут Лия",
    "Я пришла в клинику с мамой в сказке меня зовут Лейла",
    "Я пришла в клинику с мамой, «меня зовут Саида»",
    "Я приехал в клинику вместе с папой, меня зовут домой",
    "Я впервые здесь, меня зовут на приём",
    "Я сюда пришла с мамой, меня зовут к врачу",
    "Меня зовут Оля, я пришёл сюда с мамой и меня зовут Фатима",
    "С папой я сегодня пришла, меня зовут Катя. Шучу",
    "Я впервые здесь, меня зовут не Марина",
    "С мамой я пришла в клинику, меня зовут Марина или Лея",
    "Это папа Андрей",
    "С мамой и папой пришла она, меня зовут Инесса",
    "Меня зовут Полина, я пришла сюда с доктором клоуном, а зовут меня Диана",
)


@pytest.mark.parametrize("morphology", [True, False])
def test_text_needs_an_unambiguous_first_person_cue(morphology, monkeypatch):
    if not morphology:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for words, name in OWN:
        assert normalize_exhibition_name(words) == name, words
    for words in REJECT:
        assert normalize_exhibition_name(words) is None, words


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("case", OWN + tuple((words, None) for words in REJECT))
async def test_owned_name_slot_from_headset_pcm(phase, case):
    words, name = case
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, words, .94)
        check_state(h, name)
        assert h.state.support_alert_kind is None
        assert words not in json.dumps(h.state.snapshot(), ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("confidence", [.10, .68, .74, .80])
@pytest.mark.parametrize("case", [OWN[0], OWN[2], OWN[6], OWN[12]])
async def test_context_neither_promotes_confidence_nor_answers_age(phase, confidence, case):
    words, name = case
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, words, confidence)
        expected = None if confidence < .2 else "?" + name if confidence < .75 else name
        check_state(h, expected)
        if expected is not None and expected.startswith("?"):
            await h.complete()
            await utter(h, stand, decoded, "Да")
            check_state(h, name)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("words, expected", (
    ("В школу ещё не хожу, меня зовут Амир. Мне нужна помощь", "!help"),
    ("Я пришла в клинику с мамой и меня зовут Саида. Мне трудно дышать", "!urgent"),
    ("Я впервые здесь, меня зовут МухӀаммад, мне трудно дышать", "!urgent"),
))
async def test_separate_explicit_safety_takes_priority(phase, words, expected):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, words, .94)
        check_state(h, expected)

@pytest.mark.asyncio
async def test_age_is_taken_from_the_separate_question_not_the_long_name_reply():
    words, name = OWN[2]
    async with name_capture(hint=False) as (h, stand, decoded):
        await submit(h, stand, decoded, "idle", words, .94)
        check_state(h, name)
        await h.complete()
        await utter(h, stand, decoded, "Мне шесть с половиной")
        assert h.state.reported_age == 6.5 and h.state.age_years == 6
        assert h.state.age_band == "6-7"
        assert h.state.display_name == name
        assert words not in json.dumps(h.state.snapshot(), ensure_ascii=False)
