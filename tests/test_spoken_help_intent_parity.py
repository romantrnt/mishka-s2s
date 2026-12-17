"""Synthetic ASR and typed-authority parity without operator I/O."""

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.scene_menus import story_guide_request
from clinical_menu_guide_helpers import completions, frames, key, scene, sync_sequence
from app.foundation.s2s import STTResult

BUTTON = [
    "Мишка, помоги мне найти кнопочку пять",
    "Мишка помоги нажать на пятёрочку",
    "Помоги нажать на пятую кнопочку, Мишка",
    "Помоги Мишка найти кнопочку номер пять",
]
GUIDANCE = [
    *BUTTON,
    "Помоги мне с новой сказкой",
    "Мишка пожалуйста помоги мне со своей историей",
    "Помоги мне с новой сказкой, Мишка",
    "Помоги Мишка с новой сказкой",
    "Помоги мне победить в этой игре",
    "Помоги мне нажать на пятую кнопочку",
]
CALLS = [
    "Мне нужна помощь, Мишка!",
    "Мне нужна помощь Мишка",
    "Позови пожалуйста медсестру мне нужна помощь",
    "Мне нужна помощь позови медсестру пожалуйста",
    "Мишка, что на 5? Мне нужна помощь",
    "Вызови, пожалуйста, взрослого",
    "Мишка вызови врача. Хочу поиграть",
    "Хочу поиграть вызови врача Мишка",
    "Мишка я один тут вызови медсестру",
    "Я здесь одна, позови пожалуйста взрослого",
    "Помоги найти пятую кнопочку мне нужна помощь",
    "Мне нужна помощь помоги мне с новой сказкой",
    "Помоги мне с новой сказкой мне нужна помощь",
    "Помоги мне с новой сказкой вызови медсестру",
]
FRAMED = [
    "Мишка сказал мне нужна помощь",
    "В сказке герой сказал мне нужна помощь Мишка",
    "Петя в книжке крикнул: «Позови, пожалуйста, медсестру, мне нужна помощь»",
    "Герой попросил позови пожалуйста медсестру мне нужна помощь",
    "Мне нужна помощь Мишка сказал в сказке",
    "Если кто то попросит позови пожалуйста медсестру",
    "Что значит фраза мне нужна помощь Мишка",
    "Мишка прочитай вслух вызови взрослого я тут один",
    "Не позови пожалуйста медсестру случайно",
    "Помоги выбрать сказку про персонажа который вызвал врача",
    "Мама, помоги мне с новой сказкой",
    "Мне сегодня помощь не нужна Мишка",
    "Мишка я один тут можно позвать кого нибудь в сказке",
    "Помоги Мишке в сказке найти кнопочку пять",
]
MODES = ["exhibition_menu_tutorial_buttons", "menu_ready", "root_menu", "personal_story_theme",
         "wellbeing_check", "game_active", "bear_dialogue", "exhibition_name_capture"]


@pytest.mark.parametrize("speech,expected", [(x, False) for x in GUIDANCE + FRAMED] +
                                            [(x, True) for x in CALLS])
def test_full_turn_before_any_audio_or_model(speech, expected):
    for mode in MODES:
        assert (classify_intent(speech, mode=mode) == "help_request") == expected, mode


@pytest.mark.parametrize("speech", BUTTON + [
    "Мишка помоги мне с новой сказкой",
    "Помоги Мишка с новой сказкой",
    "Помоги со своей историей, Мишка!",
])
def test_a_directed_request_for_instruction_is_a_guide(speech):
    assert story_guide_request(speech) == "addressed"


async def voice(h, stand, speech, confidence=.99):
    sync_sequence(h, stand)
    received, reasons = [], []

    class ASR:
        async def transcribe(self, raw, cancelled):
            received.append(len(raw.samples))
            return STTResult(speech, confidence, 0., False)

    async def updated(_, result):
        reasons.append(result["reason"])

    h.app.s2s_audio.recognizer = ASR()
    h.app.audio_update_hook = updated
    await frames(stand, .25, 12)
    await frames(stand, 0., 18)
    await completions(h)
    assert len(received) == 1
    return reasons


PARITY = [(i, speech, False) for i, speech in enumerate(GUIDANCE[:6] + FRAMED[:5])]
PARITY += [(i + len(PARITY), speech, True) for i, speech in enumerate(CALLS[:10])]


@pytest.mark.asyncio
@pytest.mark.parametrize("idx,speech,critical", PARITY, ids=[str(i) for i, _, _ in PARITY])
@pytest.mark.parametrize("channel", ("tour", "dashboard"))
async def test_ingress_channel_does_not_change_local_escalation(tmp_path, idx, speech, critical, channel):
    if channel == "dashboard":
        from test_stand_menu_enabled_buttons import MenuStand

        stand = MenuStand(tmp_path)
        try:
            result = await stand.stand.inject("text", {"text": speech})
            snapshot = stand.stand.operator.snapshot()
            assert bool(snapshot["alert"]) == critical, (result.get("reason"), stand.state.mode)
            if critical:
                assert stand.state.mode == "safety_stop"
                assert snapshot["alert"]["kind"] == "help_requested"
                assert not snapshot["alert"]["delivery_confirmed"]
            else:
                assert stand.state.mode != "safety_stop"
        finally:
            await stand.close()
    else:
        async with scene("tour") as (h, stand):
            monitor = OperatorMonitor()
            h.app.technical_state_observer = monitor.observe
            reasons = await voice(h, stand, speech)
            snapshot = monitor.snapshot()
            assert bool(snapshot["alert"]) == critical, (reasons, h.state.mode)
            if critical:
                assert reasons == ["help_requested"] and h.state.mode == "safety_stop"
                assert not snapshot["alert"]["delivery_confirmed"]
                assert len([i for i in snapshot["items"] if i["kind"] == "alert_opened"]) == 1
            else:
                assert h.state.mode != "safety_stop"
                if speech in BUTTON[:3] or speech == "Мишка пожалуйста помоги мне со своей историей":
                    assert reasons == ["story_menu_guide"]
                await key(h, stand, 1)
                assert h.state.mode == "game_menu"


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,prompt", [
    ("Мишка, помоги мне найти кнопочку пять", "HELP_CONTROLS"),
    ("Мишка, пожалуйста, помоги мне с новой сказкой", "HELP_NEW_STORY"),
    ("Помоги мне победить в этой игре", "HELP_GAMES"),
    ("Помоги мне с новой сказкой, Мишка", "HELP_NEW_STORY"),
])
async def test_guidance_from_inside_help_keeps_a_reversible_button_notice(tmp_path, speech, prompt):
    from test_stand_menu_enabled_buttons import MenuStand

    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        await h.done()
        original = h.stand.operator.snapshot()["alert"]
        await h.stand.inject("text", {"text": speech})
        assert h.state.mode == "wellbeing_check" and h.state.active_audio_id == prompt
        assert h.stand.operator.snapshot()["alert"] == original
        await h.key(7)
        assert h.state.mode == "root_menu"
        assert not h.stand.operator.snapshot()["alert"]
    finally:
        await h.close()
