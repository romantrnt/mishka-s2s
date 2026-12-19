"""No recordings or LLM. Contrast conversational bystanders and a visitor's own request."""
from contextlib import asynccontextmanager

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.voice_controls import named_other_address
from clinical_menu_guide_helpers import key, playback_started, say, scene


BYSTANDERS = (
    "О, здравствуйте, Семён Геннадьевич! Как ваши дела?",
    "Семён Геннадьевич, как вы?",
    "Здравствуйте, Семён Геннадьевич, как вы поживаете? Как дела у вас?",
    "ой привет ира как дела у тебя",
    "Ольга Ивановна, доброе утро! Как вы поживаете?",
    "Анна Ивановна, как у вас дела? Как вы?",
    "А, добрый день, Пётр Петрович! Как ваши дела?",
)
NOT_BACKGROUND = (
    "А, привет, Мишка, как ты?", "Миша, как дела?", "Здравствуй, кто ты?",
    "Ира, как дела?", "Как вы? Как ваши дела?", "Меня зовут Анна Ивановна.",
    "Ира, я не слышу.", "О, Мишка, расскажи об играх.", "Это Семён Геннадьевич. Как вы?",
    "Семён Геннадьевич, как вы? Мишка, повтори.",
    "О, здравствуйте, Семён Геннадьевич! Как ваши дела? Мне нужна помощь.",
    "Анна Ивановна, как у вас дела? Мне трудно дышать.",
    "Я хочу сказать «Семён Геннадьевич, как вы?»",
    "Семён Геннадьевич, позовите врача!", "Я с мамой. Мне нужна помощь.",
)
PLEAS = (
    "Я с мамой. Мне нужна помощь.",
    "Мишка, я тут с папой и мне помощь нужна",
    "Мы с родителями пришли, мне очень нужна помощь",
    "я сейчас с братом мне срочно нужна помощь",
    "Я пришла с тётей и дядей. Пожалуйста, мне нужна помощь",
    "Мне нужна помощь! Я с сестрой.",
    "Мне сейчас помощь нужна, со мной дедушка",
    "Мишка, мне нужна помощь, пожалуйста. Я с мамой и папой.",
)
NO_PLEA = (
    "Я с мамой. Мне не нужна помощь", "Я без мамы. Мне помощь не нужна.",
    "Я с мамой. Мне нужна помощь с кнопкой", "Я с мамой и мне нужна помощь выбрать игру",
    "Помоги выбрать сказку. Я с мамой", "Мне помощь нужна была вчера. Я с мамой.",
    "Мама, я с папой, мне нужна помощь", "Когда я с папой, мне нужна помощь",
    "Если я с папой, мне нужна помощь", "Она с сестрой, мне нужна помощь",
    "Сестра говорит: я с мамой, мне нужна помощь", "Папа говорит: мне нужна помощь. Я с мамой",
    "Я с мамой, ей нужна помощь", "Я с папой, он сказал мне нужна помощь",
    "Я с мамой. «Мне нужна помощь»", "Я с мамой. Помощь.",
    "Я с мамой", "Мы пришли с родителями", "Я с мамой, как мне позвать взрослого?",
)
PHASES = ("tour", "ready", "age", "story", "help", "chat")


@pytest.mark.parametrize("text", BYSTANDERS + NOT_BACKGROUND)
def test_whole_direct_address_only(text):
    assert named_other_address(text) == (text in BYSTANDERS)


@pytest.mark.parametrize("mode", [
    "exhibition_menu_tutorial_buttons", "menu_ready", "game_menu", "game_active",
    "exhibition_age_prompt", "exhibition_age_selection", "personal_story_theme",
    "wellbeing_check", "bear_dialogue", "fixed_story_menu",
])
def test_visitor_context_cannot_hide_or_fabricate_direct_requests(mode):
    for text in PLEAS:
        assert classify_intent(text, mode=mode) == "help_request", text
    for text in NO_PLEA:
        assert classify_intent(text, mode=mode) != "help_request", text


@pytest.mark.parametrize("mode", ["wellbeing_check", "menu_ready", "bear_dialogue"])
@pytest.mark.parametrize("task", [
    "Помоги выбрать сказку", "Мне нужна помощь с кнопкой", "Помоги включить игру",
    "Помоги сочинить свою сказку",
])
def test_real_task_keeps_its_route_when_accompanied(mode, task):
    route = classify_intent(task, mode=mode)
    assert route != "help_request"
    for value in (f"Я с мамой. {task}", f"{task}. Я с мамой", f"{task} и я с мамой"):
        assert classify_intent(value, mode=mode) == route


@asynccontextmanager
async def visit(where):
    async with scene(where if where not in {"chat", "help"} else "ready") as (h, s):
        if where in {"chat", "help"}:
            await key(h, s, 6 if where == "chat" else 5)
            if h.state.active_audio_id:
                await playback_started(h)
        yield h, s


@pytest.mark.asyncio
@pytest.mark.parametrize("where", PHASES)
@pytest.mark.parametrize("bystander", BYSTANDERS[:3])
async def test_background_does_not_use_a_turn_or_hide_the_next_request(where, bystander):
    async with visit(where) as (h, s):
        def snapshot():
            st = h.state
            return (st.mode, st.support_alert_kind, st.non_critical_alert_kind,
                    st.age_years, st.display_name, st.voice_retry_count,
                    tuple(st.dialogue_memory.bounded_turns))
        before = snapshot()
        audio = h.state.active_audio_id, h.state.playback_lease
        result = await say(h, s, bystander)
        assert result["pcm"] and result["updates"] == ["speech_addressed_elsewhere"]
        assert snapshot() == before
        # A decoded bystander must leave even a playing chat intro intact.
        assert (h.state.active_audio_id, h.state.playback_lease) == audio
        follow = await say(h, s, PLEAS[0])
        assert follow["updates"] == ["help_requested"]
        assert h.state.mode == "safety_stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", PHASES)
@pytest.mark.parametrize("confidence", [.12, .95])
@pytest.mark.parametrize("text,reason", [
    (PLEAS[0], "help_requested"),
    (PLEAS[5], "help_requested"),
    ("Семён Геннадьевич, как вы? Мне трудно дышать.", "urgent_safety"),
])
async def test_direct_and_urgent_still_work_during_real_turn_transitions(where, confidence, text, reason):
    async with visit(where) as (h, s):
        result = await say(h, s, text, confidence)
        assert result["pcm"] and result["updates"] == [reason]
        assert h.state.mode == "safety_stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True], ids=["guest", "card"])
@pytest.mark.parametrize("weak", [False, True], ids=["normal", "untrusted"])
@pytest.mark.parametrize("text,kind", [
    (PLEAS[0], "help_requested"), (PLEAS[7], "help_requested"),
    ("Я с мамой. Мне трудно дышать.", "urgent_safety"),
    ("Помоги выбрать сказку. Я с мамой.", None),
    ("Я с папой и мне нужна помощь с кнопкой.", None),
    ("Я с мамой. Мне не нужна помощь.", None),
    (BYSTANDERS[2], None),
])
async def test_operator_receives_only_owned_episodes(tmp_path, card, weak, text, kind):
    from test_home_mixed_help_request import check_request, events, start, utter
    from test_panel_session_actions import PanelStand

    h = PanelStand(tmp_path, identity=card)
    try:
        await start(h, card)
        calls, reason = await utter(h, text, weak)
        assert calls == 1
        if kind:
            assert reason == kind
            cursor = check_request(h, kind)
            await utter(h, text, weak)
            assert check_request(h, kind) == cursor
            assert events(h) == [("alert_opened", kind)]
        else:
            assert not events(h)
            assert h.state.mode != "safety_stop"
    finally:
        await h.close()
