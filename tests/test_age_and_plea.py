"""A literal call accompanying an age answer, before the number is adopted.

Offline PCM and scripted STT; no live listener or real operator.
"""

import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand


CALL = (
    "Мне пять, мне нужна помощь",
    "Мне нужна помощь, мне пять",
    "Мне пять. Помоги мне",
    "Пять лет, мне нужна помощь",
    "Мне 5 лет, мне нужна помощь",
    "Мне семь. Мне нужна помощь.",
    "Мишка, мне нужна помощь. Мне семь лет.",
    "Мне сейчас семь и мне нужна помощь",
    "Мне уже четыре годика, помогите",
    "Мне три с половиной года. Мне нужна помощь",
    "Мне пять? Мне нужна помощь",
    "Мне пять и мне нужна помощь",
    "Мне пять и помоги мне",
    "Мне очень нужна помощь. Мне девять.",
    "Мне 6,5 лет. Мне нужна помощь",
    "Мне 5.5 лет и мне нужна помощь",
    "Мне восемь. Помогите мне",
    "Двенадцать лет. Мне помощь нужна",
    "Мне пять лет, помогите пожалуйста",
    "Мне нужна помощь. Я пять лет",
    "Мне 120 лет, мне нужна помощь",
    "Мне нужна помощь. Мне два годика",
    "Мне семь. Мне помощь нужна, пожалуйста",
    "Мне десять лет. Мне нужна помощь.",
    "Мишка, мне пять лет, помоги.",
    "Мне три года. Мне срочно нужна помощь.",
)

NO_CALL = (
    "Мне пять лет, мне не нужна помощь",
    "Мне не нужна помощь. Мне пять лет.",
    "Мне пять. Помощь не нужна",
    "Мне пять. Помоги выбрать сказку",
    "Мне пять, мне нужна помощь выбрать сказку",
    "Мне пять. Помоги мне с кнопкой",
    "Мне пять, мне нужна помощь с игрой",
    "Мне пять. Как позвать взрослого?",
    "Мне пять, как попросить помощи?",
    "Мне пять, а что значит мне нужна помощь?",
    "Мне пять лет, помощь рядом?",
    "Мне пять, мама сказала мне нужна помощь",
    "«Мне пять, мне нужна помощь»",
    "Мне пять, «мне нужна помощь»",
    "Мне пять, это сказка Мне нужна помощь",
    "Если мне пять лет, мне нужна помощь?",
    "Мне пять, мама, мне нужна помощь",
    "Папа, мне пять, мне нужна помощь",
    "Марк, мне пять лет, помоги мне",
    "Даша, мне нужна помощь. Мне семь лет",
    "Пять лет назад мне нужна помощь",
    "Я читаю книгу Мне пять мне нужна помощь",
    "Мне пять. Нет, мне нужна помощь с игрушкой",
    "Слушай, мама. Помоги мне, мне 5 лет",
    "Мне пять, помоги найти кнопку",
    "Ты скажи: мне пять, мне нужна помощь",
    "Мне пять, повтори Мне нужна помощь",
    "Мне пять лет? Скажи мне нужна помощь.",
    "Мне нужна помощь? Как сказать мне пять?",
    "Мне пять лет и я люблю сказку Мне нужна помощь",
)

AGETURN = ("exhibition_age_prompt", "exhibition_age_selection")


@pytest.mark.parametrize("mode", AGETURN)
def test_age_plus_complete_request(mode):
    for text in CALL:
        assert classify_intent(text, mode=mode) == "help_request", text
    for text in NO_CALL:
        assert classify_intent(text, mode=mode) != "help_request", text


async def age_window(h, active, *, name=True):
    await guest_phase(h, "idle")
    if name:
        await pcm(h, "Меня зовут Марк", .94)
    else:
        await h.key(7)
    assert h.state.display_name == ("Марк" if name else None)
    assert h.state.mode == AGETURN[0] and h.state.active_audio_id == "PHRASE_108"
    if not active:
        await h.done()
        assert h.state.mode == AGETURN[1]


def assert_routed_once(h, expected, *, name=True):
    check_request(h, expected)
    assert events(h) == [("alert_opened", expected)]
    assert h.state.display_name == ("Марк" if name else None)
    assert not h.state.pending_name and h.state.age_years is None
    assert h.state.reported_age is None
    assert not any(t["kind"] == "age_selection" for t in h.state.dialogue_memory.bounded_turns)


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("confidence", [.94, .12])
@pytest.mark.parametrize("idx", range(len(CALL)))
async def test_plea_wins_over_age_before_or_after_question(tmp_path, active, confidence, idx):
    h = PanelStand(tmp_path)
    try:
        await age_window(h, active)
        result, _ = await pcm(h, CALL[idx], confidence)
        expected = "urgent_safety" if "срочно" in CALL[idx] else "help_requested"
        assert result["reason"] == expected
        assert_routed_once(h, expected)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("idx", range(len(NO_CALL)))
async def test_decline_quote_vocative_or_navigation_is_not_an_alert(tmp_path, active, idx):
    h = PanelStand(tmp_path)
    try:
        await age_window(h, active)
        await pcm(h, NO_CALL[idx], .94)
        assert not events(h) and not op(h)["alert"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("text, expected", [
    ("Мне нужна помощь", "help_requested"),
    ("Мне пять, мне нужна помощь", "help_requested"),
    ("Пять лет, позови взрослого", "help_requested"),
    ("Пять лет, мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь, мне пять. Мне трудно дышать", "urgent_safety"),
])
async def test_anonymous_age_retains_original_standalone_and_urgent_priority(tmp_path, active, text, expected):
    h = PanelStand(tmp_path)
    try:
        await age_window(h, active, name=False)
        await pcm(h, text, .94)
        assert_routed_once(h, expected, name=False)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["Мне пять", "5", "Мне пять лет", "6?", 1, 5, 7])
async def test_real_age_answers_stay_available(tmp_path, entry):
    h = PanelStand(tmp_path)
    try:
        await age_window(h, False)
        if isinstance(entry, int):
            await h.key(entry)
            expected = entry
        else:
            await pcm(h, entry, .94)
            expected = 6 if "6" in entry else 5
        assert not events(h) and not op(h)["alert"]
        assert h.state.display_name == "Марк" and h.state.reported_age == expected
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reopened", [False, True])
@pytest.mark.parametrize("active", [False, True])
async def test_old_age_answer_cannot_open_operator_request_for_new_visitor(tmp_path, reopened, active):
    h = PanelStand(tmp_path)
    task = None
    rec = DelayedRecognizer("Мне пять лет, мне нужна помощь", resist_cancel=True)
    try:
        await age_window(h, active)
        h.app.s2s_audio.recognizer = rec
        seq = h.app.sessions.get("stand").last_sequence + 1
        task = asyncio.create_task(h.app.receive_audio_async("stand", SPEECH + SILENCE, seq))
        await asyncio.wait_for(rec.entered.wait(), 3)
        if reopened:
            await h.simulator.action({"action": "handset", "state": "down"})
            await guest_phase(h, "idle")
        rec.release.set()
        result, = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        if reopened:
            assert isinstance(result, asyncio.CancelledError) or result["reason"] == "stale_session_generation"
            assert not events(h) and not h.state.display_name and h.state.reported_age is None
        else:
            assert_routed_once(h, "help_requested")
    finally:
        rec.release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("confidence", [.94, .12])
@pytest.mark.parametrize("first, reminder", [
    ("Пять или шесть", "AGE_CLARIFY"),
    ("Не четыре, мне пять", "AGE_CLARIFY"),
    ("Не расслышал", "PHRASE_075"),
])
async def test_plea_wins_across_age_clarification_or_retry(tmp_path, active, confidence, first, reminder):
    h = PanelStand(tmp_path)
    try:
        await age_window(h, False)
        await pcm(h, first, .94)
        assert h.state.mode == AGETURN[1] and h.state.active_audio_id == reminder
        if not active:
            await h.done()
        await pcm(h, "Мне пять, мне нужна помощь", confidence)
        assert_routed_once(h, "help_requested")
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["direct", "overlap", "after_retry"])
@pytest.mark.parametrize("text, alert", [
    ("Мне пять, мне нужна помощь", "help_requested"),
    ("Мне нужна помощь, мне пять", "help_requested"),
    ("Пять лет, мне трудно дышать", "urgent_safety"),
    ("Мне пять, мне не нужна помощь", None),
    ("Мне пять. Помоги выбрать игру", None),
])
async def test_headless_retry_preserves_fresh_plea_or_a_non_request(phase, text, alert):
    from test_age_retry_capture_continuity import age_capture, complete, finish_age, rejected_attempt

    direct = phase == "direct"
    texts = (text,) if direct else ("не уверен", text)
    async with age_capture(*texts, held=() if direct else (0,)) as (h, stand, seen, results, entered, release):
        # age_capture mounts ChildHarness onto the adapter. Wire its local
        # incident observer to match HardwareIntegrationStand.__init__.
        h.app.technical_state_observer = stand.operator.observe
        h.app.technical_reset_observer = stand.operator.session_reset
        if not direct:
            await rejected_attempt(h, stand, entered, release)
            if phase == "after_retry":
                await complete(h, stand)
        await finish_age(h, stand)
        assert len(seen) == len(texts)
        snapshot = stand.operator.snapshot()
        opened = [e["data"]["kind"] for e in snapshot["items"] if e["kind"] == "alert_opened"]
        if alert:
            assert results[-1] == alert
            assert h.state.mode == "safety_stop" and h.state.support_alert_kind == alert
            assert h.state.reported_age is None and h.state.age_years is None
            assert opened == [alert] and snapshot["alert"]["kind"] == alert
        else:
            assert not opened and not snapshot["alert"] and not h.state.support_alert_kind
