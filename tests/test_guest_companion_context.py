"""A visitor may add who came along or say they do not go to school yet.

No live profiles, operator, or speech model: PCM + a scripted transcript
exercise the same state transitions, ownership and alert events as a visit.
"""

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from app.foundation.canonical_services import classify_intent
from test_guest_self_introduction import PHASES, check_state, name_capture, submit
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand

IDENTITIES = (
    ("В школу ещё не хожу, меня зовут Амир", "Амир"),
    ("Я пока не хожу в садик. Меня зовут Лена", "Лена"),
    ("Я ещё не учусь в школе а меня зовут Марк", "Марк"),
    ("В детский сад я хожу и меня зовут Лейла", "Лейла"),
    ("Я уже хожу в школу меня зовут Али-Муса", "Али-Муса"),
    ("Я учусь в школе, мне семь лет, и меня зовут Дима", "Дима"),
    ("Я сейчас с бабушкой, меня зовут МухӀаммад", "МухӀаммад"),
    ("Я с мамой и папой, меня зовут Андрюша", "Андрюша"),
    ("Мы с папой пришли. Моё имя Кира", "Кира"),
    ("Мы приехали с бабушкой, зови меня Рита", "Рита"),
    ("Я тут с сестрой, а меня зовут Алина", "Алина"),
    ("Со мной мама, я люблю роботов и меня зовут Федя", "Федя"),
    ("Я с мамой и папой и мне пять лет и меня зовут Аня", "Аня"),
    ("Мы с папой и сестрой пришли, моё имя Илья", "Илья"),
)

NOT_IDENTITIES = (
    "Я с мамой", "Мы пришли с папой", "Я пока не хожу в садик",
    "Я учусь в школе", "Я здесь с папой", "Я с мамой и папой",
    "В школу ещё не хожу", "В школу он не ходит, меня зовут Марк",
    "Мама сказала: я с мамой, меня зовут Надя",
    "Я с мамой, её зовут Оля", "Со мной мама и папу зовут Женя",
    "Я с папой, меня зовут домой", "Я с мамой, меня зовут не Саша",
    "В школу ещё не хожу, как меня зовут?",
    "Мы с папой пришли, меня зовут Маша, а меня зовут Юля",
    "Я с мамой, а мой брат говорит меня зовут Максим",
    "Она с папой и меня зовут Аня",
)

PLEAS = (
    "Я с мамой. Мне нужна помощь.",
    "Я с папой и мне нужна помощь",
    "Я с бабушкой помоги мне",
    "Мне нужна помощь. Мы с папой пришли",
    "Я с мамой и папой. Помоги мне!",
    "Я с мамой и папой и меня зовут Аня и мне нужна помощь",
    "Я с мамой, меня зовут Андрюша. Мне нужна помощь",
    "Мишка, я тут с братом, помоги мне, пожалуйста",
    "Я сейчас с сестрой. Мне помощь нужна.",
    "Со мной папа. Мне нужна помощь",
    "Я приехала с тётей, мне нужна помощь",
    "Я ещё не хожу в школу. Мне нужна помощь.",
    "В школу ещё не хожу, меня зовут Амир. Мне нужна помощь",
    "Мне нужна помощь. Я пока не учусь в школе",
)
URGENT = (
    "Я с мамой. Мне трудно дышать.",
    "Я ещё не хожу в школу. Мне трудно дышать.",
)
ORDINARY = (
    "Я с папой и мне не нужна помощь",
    "Мне не нужна помощь. Я с мамой.",
    "Я с папой. Ему нужна помощь.",
    "Я с мамой, помощь нужна ей",
    "Мама, мне нужна помощь", "Я с папой. Мама, мне нужна помощь",
    "В школу ещё не хожу, мне нужна помощь выбрать сказку",
    "Я с мамой. Мне нужна помощь с кнопкой",
    "Я с мамой, как позвать взрослого?",
    "Я с папой, помоги мне включить сказку",
    "Сестра сказала: я с папой, мне нужна помощь",
    "Мама прочитала: мы с папой пришли, мне нужна помощь",
    "Я с бабушкой. «Мне нужна помощь»",
    "Она с мамой, мне нужна помощь",
    "Я с мамой. Вчера мне нужна помощь",
    "Я с мамой и папа сказал мне нужна помощь",
    "Оля, я с папой. Мне нужна помощь",
    "Я с мамой играл в сказку мне нужна помощь",
    "Я с мамой. Я в сказке. Мне нужна помощь",
    "Я с мамой, папой, мне нужна помощь",
    "Я с мамой и папой и он сказал мне нужна помощь",
    "Когда я с мамой, мне нужна помощь",
    "Если я с мамой, мне нужна помощь",
)


@pytest.mark.parametrize("morph", [True, False])
def test_only_an_explicit_own_name_is_eligible(morph, monkeypatch):
    if not morph:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for text, name in IDENTITIES:
        assert normalize_exhibition_name(text) == name, text
    for text in NOT_IDENTITIES:
        assert normalize_exhibition_name(text) is None, text


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("case", IDENTITIES + tuple((text, None) for text in NOT_IDENTITIES))
async def test_companion_does_not_become_the_visitor(case, phase):
    text, expected = case
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, expected)
        assert h.state.support_alert_kind is None and h.state.age_years is None


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("confidence", [.10, .676, .739, .774])
@pytest.mark.parametrize("case", [IDENTITIES[0], IDENTITIES[7]])
async def test_detail_does_not_upgrade_confidence(phase, case, confidence):
    text, name = case
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, confidence)
        check_state(h, None if confidence < .2 else "?" + name if confidence < .75 else name)


@pytest.mark.parametrize("mode", ["exhibition_name_question", "exhibition_name_capture"])
def test_only_a_direct_request(mode):
    for text in PLEAS:
        assert classify_intent(text, mode=mode) == "help_request", text
    for text in ORDINARY:
        assert classify_intent(text, mode=mode) != "help_request", text


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["intro", "idle", "hint"])
@pytest.mark.parametrize("confidence", [.94, .12])
@pytest.mark.parametrize("text", PLEAS + URGENT)
async def test_direct_call_precedes_onboarding(tmp_path, text, phase, confidence):
    expected = "urgent_safety" if text in URGENT else "help_requested"
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        result, _ = await pcm(h, text, confidence)
        assert result["reason"] == expected
        check_request(h, expected)
        assert events(h) == [("alert_opened", expected)]
        assert not (h.state.display_name or h.state.pending_name or h.state.age_years)
        assert not h.state.dialogue_memory.bounded_turns
        await h.simulator.action({"action": "handset", "state": "down"})
        assert op(h)["alert"] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["intro", "idle", "hint"])
@pytest.mark.parametrize("text", ORDINARY)
async def test_narration_and_guidance_do_not_call_the_operator(tmp_path, text, phase):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        await pcm(h, text, .94)
        assert h.state.mode != "safety_stop"
        assert op(h)["alert"] is None and not events(h)
    finally:
        await h.close()
