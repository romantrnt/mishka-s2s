"""Offline guest identity: do not name a visitor after a companion."""
import json

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_guest_self_introduction import PHASES, name_capture, check_declared_answer, check_state, submit, utter

SCENARIOS = (
    ("Мне четыре годика и меня зовут Марк", "Марк"),
    ("Я люблю Машу, а зовут меня Нур-Магомед", "Нур-Магомед"),
    ("У меня две собаки, и меня зовут Данил", "Данил"),
    ("Подожди, мне пять лет, и меня зовут Катя", "Катя"),
    ("Я в клинике и меня зовут Василий", "Василий"),
    ("Элина моя сестричка", None),
    ("Максим сосед", None),
    ("Ира бабушка", None),
    ("Ира это мой папочка", None),
    ("МухӀаммад мой товарищ", None),
    ("Али-Омар мой одноклассник", None),
    ("МухӀаммад мой двоюродный брат", None),
    ("Саша наш сосед", None),
    ("Полина моя новая подруга", None),
    ("Меня зовут Мой сосед", None),
    ("Меня зовут моя подруга", None),
    ("Меня зовут одноклассница", None),
    ("Одноклассница меня зовут", None),
    ("Меня зовут наш любимый попугай", None),
    ("Меня зовут двоюродный брат", None),
    ("Меня зовут мой двоюродный брат", None),
    ("Я сосед", None),
    ("Сестричка", None),
    ("Я одноклассник", None),
    ("Привет, Мишка, я сосед", None),
    ("Сестричка меня зовут", None),
    ("Меня зовут Саша а зовут меня Андрей", None),
    ("Меня зовут Элла, а меня Паша", None),
    ("Меня зовут София, а я Даша", None),
    ("Меня зовут Элла, но зови меня Алиса", "Алиса"),
    ("Меня зовут Лев, а мама Маша", "Лев"),
    ("Мишка меня зовут Семён Соседов", "Семён"),
    ("Роза Братова", "Роза"),
    ("Ира Мамаева", "Ира"),
    ("Меня зовут Андрей, а это мой сосед Илья", "Андрей"),
    ("Мне уже пять годиков и меня зовут МухӀаммад", "МухӀаммад"),
    ("Мне пять годиков, и меня зовут Али-Муса", "Али-Муса"),
    ("Я в больнице и меня зовут Лена", "Лена"),
    ("Я пришла с мамой, и зовут меня Аня", "Аня"),
    ("Мой папа Олег, а зовут меня Никита", "Никита"),
    ("Я люблю сказку и зовут меня Артур", None),
    ("Я люблю сказку, а зовут меня Артур", None),
    ("Я люблю сказку, где меня зовут Артур", None),
    ("Скажи Мишке что я в клинике и меня зовут Али", None),
    ("Я в клинике и меня зовут сделать укол", None),
    ("Я в клинике и меня зовут домой", None),
    ("У меня две собаки и меня зовут на прогулку", None),
    ("Моей сестре четыре годика и меня зовут Даша", None),
    ("Мне четыре годика и меня зовут не Марк, а Олег", "Олег"),
    ("Я в клинике и меня зовут Катя. Шучу", None),
    ("Я Коля. А меня Андрей!", None),
    ("Меня зовут Элла а меня Ваня. Как позвать взрослого?", None),
    ("Ира, а меня Коля!", None),
    ("Меня зовут сёстры", None),
    ("Меня зовут сестры", None),
    ("Сёстры меня зовут", None),
    ("Меня зовут братья", None),
    ("Меня зовут Паша, а зовут меня Женя", None),
    ("Мне четыре годика и меня зовут Лиза. Точнее, Маша", "Маша"),
    ("Меня зовут Настя, точнее, Яна", "Яна"),
    ("Меня зовут Тимур. Вернее, Шамиль", "Шамиль"),
    ("Меня зовут Элла, зови меня Алиса", "Алиса"),
    ("Меня зовут Андрей, зови меня Андрюша", "Андрюша"),
    ("Меня зовут Вика, но зови меня Виктория", "Виктория"),
    ("Меня зовут Полина. Точнее, не Полина", None),
    ("Мама сказала: я Коля. Точнее, Петя", None),
    ("Сестру зовут Даша, а меня Катя", "Катя"),
    ("Меня зовут Паша, а брата Никита", "Паша"),
    ("Меня зовут Полина. Позови взрослого", "!help"),
    ("Меня зовут Элла, а меня Андрей. Мне трудно дышать", "!urgent"),
    ("Мишка, мне нужна помощь", "!help"),
    ("Меня зовут мой сосед. Мне трудно дышать", "!urgent"),
    ("Мне четыре годика, и меня зовут Лера. Мне трудно дышать", "!urgent"),
)


@pytest.mark.parametrize("morph", [True, False])
def test_visitor_detail_boundaries(monkeypatch, morph):
    if not morph:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for text, expected in SCENARIOS:
        if expected and expected.startswith("!"):
            continue  # safety separately precedes identity
        assert normalize_exhibition_name(text) == expected, text


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("idx", range(len(SCENARIOS)))
async def test_own_reply_and_other_callers(phase, idx):
    text, expected = SCENARIOS[idx]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_declared_answer(h, text, expected)
        if not (expected or "").startswith("!"):
            assert h.state.support_alert_kind is None
        if expected and not expected.startswith("!"):
            assert text not in json.dumps(h.state.snapshot(), ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("confidence", [.10, .676, .739, .774])
@pytest.mark.parametrize("pair", SCENARIOS[:5])
async def test_personal_detail_keeps_confidence(phase, confidence, pair):
    text, name = pair
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, confidence)
        if confidence < .2:
            check_state(h, None)
        elif confidence < .75:
            check_state(h, "?" + name)
            await h.complete()
            await utter(h, stand, decoded, "Да")
            check_state(h, name)
        else:
            check_declared_answer(h, text, name)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text", ["Максим сосед", "Элина моя сестричка", "Меня зовут мой сосед"])
async def test_describing_a_relative_allows_a_later_real_reply(phase, text):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, None)
        if h.state.active_audio_id:
            await h.complete()
        await utter(h, stand, decoded, "Меня зовут Полина")
        check_state(h, "Полина")
