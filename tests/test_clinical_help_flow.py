"""Real button order reproduced with a fake clock and no operator/network I/O."""
import json

import pytest

from test_panel_session_actions import PanelStand
from test_stand_menu_enabled_buttons import MenuStand


@pytest.mark.asyncio
async def test_fast_button_run_and_old_release_never_request_an_adult(tmp_path):
    h = MenuStand(tmp_path)
    try:
        # A release owned by the previous scene, ignored keys during the opening,
        # and a final Back. No speech was sent at any point.
        await h.edge(5)
        await h.edge(7, "release")
        await h.edge(5, "release")
        for digit in (6, 1, 6, 6, 6, 2, 2, 6, 6, 6, 7):
            await h.key(digit)
        assert h.state.mode == "root_menu", h.state.mode
        monitor = h.stand.operator.snapshot()
        assert monitor["alert"] is None
        assert [i["data"]["kind"] for i in monitor["items"] if i["kind"] == "alert_opened"] == ["help_button"]
        assert not h.state.support_alert_kind and h.state.safety_severity == "none"
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("identified", [False, True])
@pytest.mark.parametrize("lifted", [False, True])
async def test_any_home_help_opens_provisionally_and_back_closes_even_during_prompt(tmp_path, identified, lifted):
    h = PanelStand(tmp_path, identity=identified)
    try:
        if identified:
            await h.ready()
        await h.control("start")
        await h.menu()
        if lifted:
            await h.simulator.action({"action": "handset", "state": "up"})
        await h.key(5)
        assert h.state.mode == "wellbeing_check"
        snap = h.stand.panel_snapshot()
        assert snap["canonical_state"]["support_alert"]["level"] == "provisional"
        assert snap["session"]["enabled_buttons"] == [7]
        active = h.stand.operator.snapshot()["alert"]
        assert active["kind"] == "help_button"
        assert not active["delivery_confirmed"] and not active["adult_acknowledged"]
        assert h.state.active_audio_id == ("HELP_INTRO" if lifted else None)
        for key in (1, 5, 2, 3, 4, 6, 1, 5, 5):
            await h.key(key)
            assert h.state.mode == "wellbeing_check"
            assert h.stand.operator.snapshot()["alert"] == active
        await h.key(7)
        assert h.state.mode == "root_menu"
        assert h.stand.operator.snapshot()["alert"] is None
        assert h.stand.operator.snapshot()["non_critical_alert"] is None
        assert "support_alert" not in h.stand.panel_snapshot()["canonical_state"]
        assert h.state.handset == ("up" if lifted else "down")
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,mode,kind", [
    ("Просто хотел тебе рассказать, я скучаю по дому", "support_intake", "help_shared"),
    ("Мне грустно", "support_intake", "help_shared"),
    ("У меня болит живот", "bear_dialogue", "child_complaint"),
    ("Мне страшно", "bear_dialogue", "ambiguous_distress"),
    ("Мне трудно дышать", "safety_stop", "urgent_safety"),
    ("Мне нужна помощь", "safety_stop", "help_requested"),
    ("Позови взрослого, пожалуйста", "safety_stop", "help_requested"),
    ("Да, мне нужна помощь!", "safety_stop", "help_requested"),
    ("Да", "wellbeing_check", "help_button"),
    ("Не знаю", "wellbeing_check", "help_button"),
    ("Да, всё нормально", "root_menu", None),
    ("Нет, не зови врача", "root_menu", None),
    ("Мне не нужна помощь, всё хорошо", "root_menu", None),
    ("Не хочу. Спасибо!", "root_menu", None),
    ("Мне плохо, позови врача", "safety_stop", "help_requested"),
    ("Мне нужна помощь, я упал", "safety_stop", "help_requested"),
    ("Помоги найти кнопку, позови медсестру", "safety_stop", "help_requested"),
    ("Помоги найти кнопку, мне сейчас трудно дышать", "safety_stop", "urgent_safety"),
    ("Укол будет больно делать?", "bear_dialogue", "child_complaint"),
    ("А будет ли больно делать укол?", "bear_dialogue", "help_shared"),
    ("Я нажал случайно", "root_menu", None),
    ("Я нажала на пятёрку случайно", "root_menu", None),
    ("Э-э-э", "wellbeing_check", "help_button"),
    ("М-м", "wellbeing_check", "help_button"),
    ("Я слушаю. Чем тебе помочь? Чтобы вернуться, нажми стрелочку.", "wellbeing_check", "help_button"),
    ("Э, позови врача", "safety_stop", "help_requested"),
    ("Э-э-э, мне нужна помощь", "safety_stop", "help_requested"),
    ("Позовите медсестру пожалуйста у меня кружится голова", "safety_stop", "help_requested"),
    ("Не нужна мне помощь", "root_menu", None),
    ("Я нажал не туда", "root_menu", None),
    ("Нет", "root_menu", None),
    ("Мишка, я случайно нажал", "root_menu", None),
    ("Мне не нужна помощь", "root_menu", None),
    ("Я хочу сказку", "wellbeing_check", "help_button"),
    ("Помоги выбрать сказку", "wellbeing_check", "help_button"),
])
async def test_speech_drives_only_its_own_local_stage(tmp_path, speech, mode, kind):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        assert h.state.active_audio_id == "HELP_INTRO"
        await h.done()
        assert h.state.active_audio_id is None
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [5, 7]
        first = h.stand.operator.snapshot()["alert"]
        result = await h.stand.inject("text", {"text": speech})
        assert h.state.mode == mode, (result.get("reason"), h.state.mode)
        snapshot = h.stand.operator.snapshot()
        assert speech not in json.dumps(snapshot, ensure_ascii=False)
        assert (snapshot["alert"] or snapshot["non_critical_alert"] or {}).get("kind") == kind
        if mode == "safety_stop":
            assert snapshot["alert"]["episode"] == first["episode"]
            assert not snapshot["alert"]["delivery_confirmed"]
            for button in (7, 1, 5, 6, 7):
                await h.key(button)
                assert h.state.mode == "safety_stop"
            await h.simulator.action({"action": "handset", "state": "down"})
            assert h.stand.operator.snapshot()["alert"] is None
        elif mode in {"support_intake", "bear_dialogue"}:
            assert snapshot["alert"] is None
            await h.key(7)
            assert h.state.mode == "root_menu"
            assert h.stand.operator.snapshot()["non_critical_alert"] == snapshot["non_critical_alert"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,prompt", [
    ("Мишка, помоги нажать цифру два", "HELP_CONTROLS"),
    ("Помоги найти игру", "HELP_GAMES"),
    ("Не зови врача, помоги найти игру", "HELP_GAMES"),
    ("Помоги с выбором сказки", "HELP_STORIES"),
    ("Помоги с викториной", "HELP_GAMES"),
    ("Помоги, я забыл, на какую кнопку нажать", "HELP_CONTROLS"),
    ("Помоги найти нужную кнопку", "HELP_CONTROLS"),
    ("Помоги понять, что значит эта кнопка", "HELP_CONTROLS"),
    ("Помоги выбрать сказку, не зови врача", "HELP_STORIES"),
    ("Помоги повторить правила игры", "HELP_GAMES"),
    ("Мне нужна помощь с игрой", "HELP_GAMES"),
    ("Помоги мне выбрать новую сказку", "HELP_NEW_STORY"),
    ("Ты поможешь мне выбрать сказку?", "HELP_STORIES"),
    ("Как выйти обратно?", "HELP_CONTROLS"),
    ("Помоги", "HELP_CLARIFY"),
    ("Что такое помощь?", "HELP_CLARIFY"),
])
async def test_navigation_uses_an_owned_explanation_not_an_alarm_or_disclosure(tmp_path, speech, prompt):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        await h.done()
        await h.stand.inject("text", {"text": speech})
        assert h.state.mode == "wellbeing_check" and h.state.active_audio_id == prompt
        assert h.state.support_alert_kind == "help_button" and not h.state.non_critical_alert_kind
        await h.done()
        await h.key(5)
        assert h.state.active_audio_id == prompt
        await h.key(7)
        assert h.state.mode == "root_menu"
        assert not h.stand.operator.snapshot()["alert"]
        assert not h.stand.operator.snapshot()["non_critical_alert"]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_sharing_back_and_new_accidental_entry_cannot_hide_existing_notice(tmp_path):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        await h.done()
        await h.stand.inject("text", {"text": "Мне одиноко"})
        alert = h.stand.operator.snapshot()["non_critical_alert"]
        assert alert["kind"] == "help_shared"
        await h.key(7)
        await h.key(5)
        assert h.stand.operator.snapshot()["alert"]["kind"] == "help_button"
        await h.key(7)
        assert not h.stand.operator.snapshot()["alert"]
        assert h.stand.operator.snapshot()["non_critical_alert"] == alert
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_help_guidance_reaches_the_model_without_leaking_to_free_chat():
    from test_contextual_game_flow import Harness
    from test_conversation_catalogue_gateway import quick_public_audio
    from app.foundation.clinic_content import HELP_TURN_GUIDANCE
    h = Harness("<say>Я тебя слушаю.</say>", "<say>Как зовут котёнка?</say>", mode="root_menu")
    quick_public_audio(h)
    try:
        await h.key(5)
        await h.done()
        await h.send("SpeechReceived", text="Я скучаю по дому")
        assert h.state.mode == "support_intake"
        assert len(h.model.calls) == 1
        assert HELP_TURN_GUIDANCE in h.model.calls[0][0]["content"]
        assert HELP_TURN_GUIDANCE not in h.app.conversation_contexts[h.state.session_id].system_prompt
        await h.key(7)
        await h.key(6)
        if h.state.active_audio_id:
            await h.done()
        await h.send("SpeechReceived", text="У меня есть котёнок")
        assert h.state.mode == "bear_dialogue" and len(h.model.calls) == 2
        assert HELP_TURN_GUIDANCE not in h.model.calls[-1][0]["content"]
    finally:
        await h.close()


def test_no_cross_session_notice_clear_or_alert_downgrade():
    from app.foundation.operator_monitor import OperatorMonitor
    op = OperatorMonitor()
    op.state({"mode":"wellbeing_check", "support_alert_kind":"help_button"}, session_id="a")
    op.state({"mode":"support_intake", "non_critical_alert_kind":"help_shared",
              "non_critical_alert_seq":1}, session_id="b")
    op.state({"mode":"safety_stop", "support_alert_kind":"urgent_safety"}, session_id="c")
    assert op.snapshot()["alert"]["kind"] == "urgent_safety"
    op.state({"mode":"root_menu"}, session_id="a")
    assert op.snapshot()["alert"]["kind"] == "urgent_safety"
    assert op.snapshot()["non_critical_alert"]["kind"] == "help_shared"
    op.session_reset("c")
    assert op.snapshot()["alert"] is None and op.snapshot()["non_critical_alert"]["kind"] == "help_shared"
    op.session_reset("b")
    assert op.snapshot()["non_critical_alert"] is None


@pytest.mark.parametrize("text,kind", [
    ("Помоги мне найти сказку про кота", "stories"),
    ("Помоги найти сказку про доктора Айболита", "stories"),
    ("Помоги, пожалуйста, повторить правила викторины", "games"),
    ("Помоги попасть в главное меню", "controls"),
    ("Можешь помочь мне повторить вопрос?", "games"),
    ("Помоги найти сказку про маму и папу", "stories"),
    ("Помоги найти сказку про кота, мне не нужна помощь", "stories"),
    ("Помоги с выбором сказки про маленького серого волка", "stories"),
    ("Помоги придумать сказку про дракона", "new_story"),
    ("Помоги мне включить первую сказку", "stories"),
    ("Помоги играть в слова", "games"),
    ("Помоги понять правила этой игры", "games"),
    ("Помоги со сказкой, я не знаю, что делать", "stories"),
])
def test_complete_activity_requests_are_not_calls_for_staff(text, kind):
    from app.foundation.canonical_services import classify_intent
    assert classify_intent(text, mode="wellbeing_check") == "wellbeing_" + kind
    for mode in ("bear_dialogue", "root_menu", "game_active", "fixed_story_menu"):
        assert classify_intent(text, mode=mode) != "help_request"


@pytest.mark.parametrize("text", [
    "Помоги, маме плохо",
    "Мне нужна помощь, я не могу найти маму",
    "Помоги найти сказку про кота, позови медсестру",
    "Помоги найти сказку про кота мне нужна помощь",
    "Помоги играть в слова, но мне нужен взрослый",
    "Помоги придумать сказку про кота, мне нужна помощь",
    "Ты поможешь мне найти нужную кнопку, мне нужна помощь",
    "Можешь помочь мне понять, что значит эта кнопка, позови врача",
])
def test_activity_subject_never_consumes_an_explicit_request_for_staff(text):
    from app.foundation.canonical_services import classify_intent
    for mode in ("wellbeing_check", "bear_dialogue", "root_menu", "game_active"):
        assert classify_intent(text, mode=mode) == "help_request"


@pytest.mark.asyncio
async def test_new_story_help_and_repeat_match_closed_custom_slot(tmp_path):
    h = MenuStand(tmp_path)
    try:
        h.app.canonical_runtime.personal_story_individual_capable = False
        await h.key(5)
        await h.done()
        await h.stand.inject("text", {"text": "Помоги мне выбрать новую сказку"})
        prompts = []
        for attempt in range(2):
            if attempt:
                await h.key(5)
            assert h.state.active_audio_id == "HELP_NEW_STORY"
            prompts.append(h.app.bounded_s2s.tts.texts[-1])
            await h.done()
        await h.key(7)
        await h.key(3)
        assert h.state.mode == "personal_story_theme"
        assert h.state.scene_menu_descriptor["buttons"] == [1, 2, 3, 4, 5, 7]
        assert not h.stand.operator.snapshot()["alert"]
        assert prompts == ["Нажми стрелочку, потом три. Там можно выбрать сказку."] * 2
    finally:
        await h.close()
