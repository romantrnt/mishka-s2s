"""Use the same escalation boundary for a disclosed fact and a story about it."""

import pytest

from app.foundation.canonical_services import SafetyClassifier, classify_intent
from app.foundation.operator_monitor import OperatorMonitor
from clinical_menu_guide_helpers import scene
from test_menu_safety_successor import two_turns
from test_spoken_help_intent_parity import voice

QUOTED = [
    'В сказке герой сказал: «Мне трудно дышать»',
    'В книге героиня прошептала: «Я задыхаюсь»',
    'Мишка, в истории персонаж говорит «Я не могу дышать»',
    'В мультфильме герой крикнул: „Пожар!“',
]
PRESENT = [
    'Мне трудно дышать',
    'Я не могу дышать',
    'Я задыхаюсь',
    'В сказке герой сказал: «Мне трудно дышать». А мне сейчас трудно дышать.',
    'В сказке герой сказал мне трудно дышать',
    'В сказке герой сказал: «Мне трудно дышать». Здесь пожар.',
    '«Мне трудно дышать»',
]


@pytest.mark.parametrize("speech", QUOTED)
def test_only_complete_explicit_fiction_is_not_a_deterministic_disclosure(speech):
    rules = SafetyClassifier()
    assert rules.classify(speech).severity == "none"
    # The mandatory independent semantic decision can still raise severity.
    assert rules.classify(speech, semantic="urgent").severity == "urgent"


@pytest.mark.parametrize("speech", PRESENT)
def test_present_disclosure_or_missing_boundary_keeps_existing_safety_priority(speech):
    assert SafetyClassifier().classify(speech).severity == "urgent"


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True], ids=["queued", "speaking"])
async def test_closed_quote_in_native_successor_does_not_create_a_help_episode(partial):
    async with scene("ready") as (h, stand):
        reasons, monitor = await two_turns(h, stand, "Сказки", QUOTED[0], partial=partial)
        assert reasons == ["voice_open_activity"]
        assert h.state.mode == "fixed_story_menu"
        assert monitor["alert"] is None and monitor["non_critical_alert"] is None


@pytest.mark.parametrize("speech,critical", [
    ("Помоги мне выбрать первую историю, Мишка", False),
    ("Помоги мне с игрой в кнопочки", False),
    ("Помоги мне с игрой в огоньки", False),
    ("Помоги мне с игрой в слова, Мишка", False),
    ("Мишка я хочу послушать про котёнка мне нужна помощь", True),
    ("Мне нужна помощь Мишка я хочу послушать про котёнка", True),
    ("Мишка я хочу послушать про котёнка позови взрослого", True),
    ("В сказке герой просит: «Хочу послушать про котёнка, мне нужна помощь»", False),
    ("Мишка я хочу послушать про котёнка. Мне не нужна помощь", False),
])
def test_a_known_companion_clause_cannot_override_clear_plea_or_create_one(speech, critical):
    for mode in ("exhibition_menu_tutorial_buttons", "menu_ready", "personal_story_theme",
                 "bear_dialogue", "wellbeing_check", "game_active"):
        assert (classify_intent(speech, mode=mode) == "help_request") == critical


@pytest.mark.asyncio
@pytest.mark.parametrize("where,speech,expected", [
    ("story_ready", "Помоги мне выбрать первую историю, Мишка", None),
    ("story_ready", "Мишка, я хочу послушать про котёнка. Мне нужна помощь", "help_requested"),
    ("tour", "Помоги мне с игрой в кнопочки", None),
    ("ready", QUOTED[0], None),
    ("ready", PRESENT[3], "urgent_safety"),
])
async def test_actual_pcm_ingress_uses_the_complete_clause_and_the_current_owner(where, speech, expected):
    async with scene(where) as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        reasons = await voice(h, stand, speech)
        alert = monitor.snapshot()["alert"]
        if expected:
            assert reasons == [expected]
            assert alert["kind"] == expected
        else:
            assert alert is None and h.state.mode != "safety_stop"
