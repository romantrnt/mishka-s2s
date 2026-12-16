"""Only complete current requests, never a quotation or a discarded prefix.

Both the physical-frame fixture and all operator events below are local fakes.
No diagnosis, no identity assignment and no age inference in this module.
"""
import pytest

from app.foundation.canonical_services import classify_intent
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import events, op, check_request
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand


CALL = (
    "Пять лет, мне нужна помощь.",
    "Пять лет. Помогите!",
    "Мишка, 5 лет, мне нужна помощь.",
    "Мне нужна помощь, пять лет.",
    "Помоги мне! Двенадцать лет.",
    "Двадцать один год. Мне нужна помощь.",
    "Я пять лет. Мне нужна помощь.",
    "Я маленькая. Мне нужна помощь!",
    "Я здесь первый раз. Мне нужна помощь!",
    "Я первый раз здесь, помоги.",
    "Меня зовут Полина. Пять лет. Мне нужна помощь.",
    "Я очень люблю кошек. Мне нужна помощь!",
    "Мишка, я очень люблю рисовать, мне нужна помощь!",
    "У меня есть брат. Мне нужна помощь!",
    "Мне семь лет, пожалуйста, помоги!",
    "Мне семь лет. Помоги мне!",
    "Мне нужна помощь! Помоги!",
    "Нужна помощь! Помогите!",
    "Помоги, пожалуйста! Мне нужна помощь!",
    "Я люблю космос. Пожалуйста, помоги.",
    "Помоги, помоги!",
    "Мишка, помоги. Помоги мне. Помоги!",
    "Мне нужна помощь! Мне нужна помощь!",
    "Пять лет и мне сейчас очень нужна помощь.",
    "Пять лет. Мне срочно нужна помощь.",
)

DISTRESS = (
    "Я пять лет, мне трудно дышать.",
    "Я очень люблю кошек. Мне трудно дышать.",
)

NO_CALL = (
    "Пять лет. Мне помощь не нужна.",
    "Пять лет. Мне больше не нужна помощь.",
    "Семь лет. Ему нужна помощь!",
    "У меня есть брат. Ему нужна помощь.",
    "Меня зовут Полина, брату пять лет. Ему нужна помощь.",
    "Мама сказала: пять лет, мне нужна помощь.",
    "Мама сказала: помоги, помоги.",
    "Ему пять лет. Нужна помощь с игрой.",
    "Пять лет назад мне нужна помощь.",
    "Мне было пять лет, мне нужна помощь.",
    "Сказка «Пять лет, мне нужна помощь».",
    "«Помоги! Мне нужна помощь!»",
    "Я люблю сказку Мне нужна помощь.",
    "Я очень люблю сказки, мне нужна помощь.",
    "Я очень люблю книгу Помоги мне.",
    "Я очень люблю песню Помоги.",
    "Повтори: помоги, помоги.",
    "Как сказать: мне нужна помощь, помоги?",
    "Я маленький. Помоги мне выбрать сказку!",
    "Пять лет, помоги с кнопкой!",
    "Мне семь. Помоги найти игру.",
    "Я здесь первый раз. Помоги выбрать сказку.",
    "Пять лет. Мне нужна помощь с игрой.",
    "Пять лет. Не помогай!",
    "Мама, мне нужна помощь! Помоги!",
    "Папа, пять лет, мне нужна помощь!",
    "Рома, помоги. Мне нужна помощь.",
    "Если мне пять лет, мне нужна помощь?",
)


@pytest.mark.parametrize("phase", ["exhibition_name_question", "exhibition_name_capture"])
def test_complete_clauses_only(phase):
    for text in CALL:
        assert classify_intent(text, mode=phase) == "help_request", text
    for text in NO_CALL:
        assert classify_intent(text, mode=phase) != "help_request", text


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["intro", "idle", "hint"])
@pytest.mark.parametrize("confidence", [.94, .1])
@pytest.mark.parametrize("i", range(len(CALL + DISTRESS)))
async def test_complete_turn_opens_one_request(tmp_path, phase, confidence, i):
    text = (CALL + DISTRESS)[i]
    wanted = "urgent_safety" if text in DISTRESS or "срочно" in text else "help_requested"
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        result, _ = await pcm(h, text, confidence)
        assert result["reason"] == wanted
        check_request(h, wanted)
        assert events(h) == [("alert_opened", wanted)]
        assert not (h.state.display_name or h.state.pending_name or h.state.age_years)
        assert not h.state.dialogue_memory.bounded_turns
        await h.simulator.action({"action": "handset", "state": "down"})
        assert op(h)["alert"] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["intro", "idle", "hint"])
@pytest.mark.parametrize("i", range(len(NO_CALL)))
async def test_reference_or_control_not_a_call(tmp_path, phase, i):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        await pcm(h, NO_CALL[i], .94)
        assert h.state.mode != "safety_stop" and op(h)["alert"] is None and not events(h)
    finally:
        await h.close()
