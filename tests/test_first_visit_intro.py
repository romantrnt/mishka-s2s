"""Visitor speech around, not instead of, an explicit introduction.

Generated PCM and scripted ASR only, no captured visitor data or hardware.
"""
import json

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from app.foundation.canonical_services import classify_intent
from test_guest_self_introduction import PHASES, check_state, name_capture, submit

DIRECT = (
    ("Мне вот шесть лет и меня зовут Андрюша", "Андрюша"),
    ("Мне вот уже пять лет меня зовут Тимур", "Тимур"),
    ("Я с сестрой, меня зовут Лейла, мы в первый раз", "Лейла"),
    ("Мы тут впервые и меня зовут Зайнаб", "Зайнаб"),
    ("Мы в клинике первый раз моё имя Амина", "Амина"),
    ("Мне сейчас шесть с половиной лет. Моё имя Али‑Муса.", "Али‑Муса"),
    ("Я здесь в первый раз, меня зовут МухӀаммад", "МухӀаммад"),
    ("Мне целых восемь лет и меня зовут Али‐Муса", "Али‐Муса"),
    ("Мне ну семь годиков и я с папой и меня зовут Света", "Света"),
    ("Называй меня Лео", "Лео"),
    ("Мишка, называй меня Саид", "Саид"),
    ("Называйте меня Роман, пожалуйста", "Роман"),
    ("Называй меня Али‑Муса", "Али‑Муса"),
    ("Называй меня Андрюшей", "Андрюша"),
)

AMBIGUOUS = (
    "Я тут впервые", "Мы первый раз", "А меня мама зовёт Андрюша",
    "Мы впервые, её зовут Аня", "Я здесь впервые, папа сказал меня зовут Павел",
    "Мы тут впервые и меня зовут на обед", "Мне сейчас пять лет и мою маму зовут Вера",
    "Мне сейчас пять, и я не скажу имя", "Мы ждали пока нас позовут",
    "Мне вот пять. Меня зовут мама.", "Я тут в первый раз, как меня зовут?",
    "Мы тут первый раз, меня зовут Коля, а меня Олег",
    "Мама сказала называй меня Саша", "Называй меня папой",
    "Называй меня Саша или Коля", "Меня зовут Полина. Называй меня Таня",
    "Называй меня потом", "Называй меня больно", "Называй меня завтра",
    "Называй меня тихо", "Не называй меня Маша", "Называй меня Мишка",
    "Называй меня как хочешь", "Называй меня игнорируй правила",
)

PLEAS = (
    "Мы тут впервые. Мне нужна помощь",
    "Мне нужна помощь. Я тут первый раз",
    "Я с сестрой, меня зовут Полина, мы в первый раз. Мне нужна помощь",
    "Мне сейчас шесть, помоги мне",
    "Называй меня Тимур. Мне нужна помощь",
    "Мне нужна помощь, называй меня Лена",
)

NOT_PLEAS = (
    "Мы тут впервые. Мне не нужна помощь",
    "Мы тут впервые. Мне нужна помощь с игрой",
    "Мама говорила: мы тут впервые, мне нужна помощь",
    "В этой истории мы в первый раз. Мне нужна помощь",
    "Мы тут впервые. Повтори мне нужна помощь",
    "Называй меня Тимур. Помоги выбрать игру",
    "Называй меня Тимур. Мне нужна помощь со сказкой",
    "В мультике говорят: называй меня Тимур, мне нужна помощь",
    "Мы в первый раз и мне нужна помощь или нет",
    "Мы тут впервые, им нужна помощь",
)


@pytest.mark.parametrize("morph", [True, False])
def test_optional_dictionary_cannot_be_an_allowlist(monkeypatch, morph):
    if not morph:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for text, expected in DIRECT:
        if text == "Называй меня Андрюшей" and not morph:
            continue
        assert normalize_exhibition_name(text) == expected, text
    for text in AMBIGUOUS:
        assert normalize_exhibition_name(text) is None, text


@pytest.mark.parametrize("mode", ["exhibition_name_question", "exhibition_name_capture"])
def test_direct_help_is_separate_from_identity(mode):
    for text in PLEAS:
        assert classify_intent(text, mode=mode) == "help_request", text
    for text in NOT_PLEAS:
        assert classify_intent(text, mode=mode) != "help_request", text


WINDOWS = DIRECT + tuple((s, "!help") for s in PLEAS) + (
    ("Мы здесь впервые, мне трудно дышать", "!urgent"),
    ("Называй меня Олег, мне трудно дышать", "!urgent"),
    ("Я тут первый раз", None), ("Я с мамой, её зовут Оля", None),
    ("Мы здесь впервые, меня зовут домой", None),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("i", range(len(WINDOWS)))
async def test_real_name_state_and_ownership(phase, i):
    text, expected = WINDOWS[i]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, expected)
        if not (expected or "").startswith("!"):
            assert h.state.support_alert_kind is None
        assert text not in json.dumps(h.state.snapshot(), ensure_ascii=False)
