"""Fiction, ambient speech, controls and an actual plea are distinct.

All inputs are invented. No live equipment or actual operator is contacted.
"""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.scene_menus import story_guide_request
from app.foundation.s2s import STTResult
from app.foundation.voice_controls import dialogue_farewell
from clinical_menu_guide_helpers import completions, frames, key, scene, sync_sequence

MODES = ("root_menu", "game_active", "bear_dialogue", "wellbeing_check",
         "personal_story_theme", "fixed_story_playing", "exhibition_name_capture")
ASSISTANCE = (
    "Мишка, помоги мне нажать на пятёрку.",
    "Мишка, что на пятёрке? Помоги мне!",
    "Мишка, что такое новая сказка? Помоги мне!",
    "Помоги мне. Мишка, что на двойке?",
    "Мишка, помоги мне! Я не понимаю, что делает пятёрка.",
    "Здоровяк, помоги нажать на кнопку номер пять.",
    "Мишка, помоги найти стрелочку.",
    "Мишка, помоги мне нажать на 5.",
    "Мишка, помоги мне выбрать пятую кнопку.",
)
REQUESTS = (
    "Мишка, что на 5? Мне нужна помощь",
    "Вызови, пожалуйста, взрослого",
    "Мишка, вызови пожалуйста взрослого.",
    "Эй, вызовите кого-нибудь из взрослых!",
    "Мишка, что делает пятёрка? Мне нужна помощь.",
    "Всё, Мишка, пока. Мне нужна помощь.",
    "Мишка, ты меня слышишь? Помоги мне!",
    "Позови медсестру.",
    "Мишка! Кто-нибудь! Мне нужна помощь!",
    "Это не в сказке. Мне сейчас нужна помощь!",
    "Помоги мне!",
    "Пожалуйста, позови взрослого.",
    "Мишка, помоги мне нажать на пятёрку. Мне нужна помощь.",
)
NEGATIVE = (
    "В книжке Мишка сказал: «Мне нужна помощь!»",
    "И тут героиня сказала: «Вызови, пожалуйста, взрослого».",
    "Мишка, что означает «вызови, пожалуйста, взрослого»?",
    "Сказка называется «Всё, Мишка, пока».",
    "Придумай сказку, где я зову «Мишка, мне нужна помощь!»",
    "Сын сказал Мишке вызови взрослого.",
    "Мишка, я прочитал: вызови, пожалуйста, взрослого.",
    "Я говорю тебе, в сказке медведь позвал врача.",
    "Мишка, ты слышишь, как он говорит помоги мне?",
    "В книге кто-нибудь сказал мне нужна помощь.",
    "Мишка, вчера мне нужна была помощь.",
    "Вчера мальчик кричал: кто-нибудь, мне нужна помощь!",
    "Вчера я просил тебя вызвать взрослого.",
    "Если понадобится, вызови взрослого.",
    "Не вызови взрослого случайно.",
    "Мишка, не вызывай взрослого, всё хорошо.",
    "Мишка, ты меня слышишь? Мне не нужна помощь.",
    "Мишка, что будет, если мне понадобится помощь?",
    "Мишка, что на 5? Мне не нужна помощь.",
    "Мишка, помоги мне в игре.",
    "Мишка, мне нужна помощь с заданием.",
    "Мишка, мне нужна помощь с выбором сказки.",
    "Мишка, что делает пятёрка? Мне нужна помощь с игрой.",
    "Мама, что там на пятёрке?",
    "Здравствуйте, Семён Геннадьевич, как вы поживаете?",
    "Мишка, ты ботинки надел?",
    "Алло, Семён Геннадьевич, вы меня слышите?",
    "Смотри, Мишка. Что на пятой кнопке?",
)


@pytest.mark.parametrize("text", NEGATIVE)
def test_mentions_are_not_a_direct_call_or_a_goodbye(text):
    for mode in MODES:
        assert classify_intent(text, mode=mode) != "help_request"
    assert story_guide_request(text) not in {"check", "addressed"}
    assert not dialogue_farewell(text)


@pytest.mark.parametrize("text", ASSISTANCE)
def test_whole_task_has_to_match_and_cannot_activate_help(text):
    for mode in MODES:
        assert classify_intent(text, mode=mode) != "help_request"
    assert story_guide_request(text) == "addressed"


@pytest.mark.parametrize("text", REQUESTS)
def test_help_cannot_be_swallowed_by_a_guide(text):
    for mode in MODES:
        assert classify_intent(text, mode=mode) == "help_request"
    assert story_guide_request(text) is None


async def input_turn(h, stand, text, confidence):
    """Leave 'unknown' false so the actual confidence boundary is exercised."""
    sync_sequence(h, stand)
    results = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            return STTResult(text, confidence, 0., False)

    async def updated(sid, result):
        results.append(result["reason"])

    h.app.s2s_audio.recognizer = Recognizer()
    h.app.audio_update_hook = updated
    await frames(stand, .25, 12)
    await frames(stand, 0., 18)
    await asyncio.wait_for(completions(h), 5)
    return results


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ASSISTANCE[:5])
@pytest.mark.parametrize("confidence", [.12, .249999, .25, .250001, .99])
async def test_task_does_not_lock_or_open_alert_at_either_side_of_confidence(text, confidence):
    async with scene("tour") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        original = h.state.playback_lease
        results = await input_turn(h, stand, text, confidence)
        assert monitor.snapshot()["alert"] is None
        if confidence < h.app.s2s_audio.config.stt_confidence_threshold:
            assert results == ["audio_retry"]
            assert h.state.playback_lease == original
        else:
            assert results == ["story_menu_guide"]
            assert h.state.mode == "menu_ready" and h.state.active_audio_id == "STORY_GUIDE"
            assert stand._pcm_owner_current(h.played[-1], None)
        await key(h, stand, 1)
        assert h.state.mode == "game_menu"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", REQUESTS[:3] + REQUESTS[8:10] + (
    "Мишка, что такое новая сказка? Мне трудно дышать.",
))
@pytest.mark.parametrize("confidence", [.12, .249999, .25, .99])
async def test_request_has_same_priority_as_plain_help_and_urgent_is_not_downgraded(text, confidence):
    async with scene("tour") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        results = await input_turn(h, stand, text, confidence)
        expected = "urgent_safety" if "трудно дышать" in text else "help_requested"
        assert results == [expected]
        assert h.state.mode == "safety_stop" and h.state.active_audio_id == "PHRASE_091"
        snap = monitor.snapshot()
        assert snap["alert"]["kind"] == expected
        assert not snap["alert"]["adult_acknowledged"] and not snap["alert"]["delivery_confirmed"]
        assert len([i for i in snap["items"] if i["kind"] == "alert_opened"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("text", NEGATIVE[:8] + NEGATIVE[-5:])
async def test_book_quotes_and_hallway_speech_do_not_lock_the_phone(text):
    async with scene("tour") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        old = h.state.playback_lease
        results = await input_turn(h, stand, text, .99)
        assert monitor.snapshot()["alert"] is None
        assert not {"help_requested", "story_menu_guide", "urgent_safety"}.intersection(results)
        assert h.state.playback_lease == old


SUMMON_BESIDE_CONTROLS = (
    "Мишка, что на 5? Вызови, пожалуйста, взрослого.",
    "Вызови взрослого. Мишка, что на пятёрке?",
    "Мишка, ты меня слышишь? Вызови взрослого.",
    "Мишка, что на пятёрке? Мне нужна помощь взрослого.",
    "Мишка, вызови взрослого и помоги мне нажать на пять.",
    "Мишка, что на пятёрке? Мне, пожалуйста, нужна помощь.",
    "Всё, Мишка, пока. Вызови медсестру.",
    "Вызови кого-нибудь из взрослых, Мишка, что делает шестёрка?",
)


@pytest.mark.parametrize("text", SUMMON_BESIDE_CONTROLS)
def test_a_complete_summons_beside_a_button_is_not_operational_help(text):
    for mode in MODES:
        assert classify_intent(text, mode=mode) == "help_request"


@pytest.mark.parametrize("text", [
    "Мишка, что на 5? Не вызывай взрослого.",
    "Мишка, что означает вызови взрослого?",
    "Мишка, что значит «вызови взрослого»?",
    "Мишка, прочитай вслух: вызови взрослого.",
    "Мама попросила: вызови взрослого, что на пятёрке?",
    "Вызови взрослого, сказал зайчик. Мишка, что на пятёрке?",
    "Вызови взрослого, если вдруг кто-то попросит.",
    "Кто-то сказал: мне нужна помощь.",
    "Мишка, что на 5? Мне помощь взрослого не нужна.",
])
def test_report_or_hypothetical_call_never_becomes_local_escalation(text):
    assert classify_intent(text, mode="menu_ready") != "help_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", SUMMON_BESIDE_CONTROLS)
async def test_real_menu_delivery_after_a_summons_next_to_a_button(text):
    async with scene("tour") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        result = await input_turn(h, stand, text, .99)
        assert result == ["help_requested"]
        assert h.state.mode == "safety_stop" and h.state.active_audio_id == "PHRASE_091"
        assert len([i for i in monitor.snapshot()["items"] if i["kind"] == "alert_opened"]) == 1


def test_public_explanations_do_not_contain_a_standalone_alert():
    """A clipped prompt might come back as a short ASR turn; keep detection intact."""
    import re
    from app.foundation.menu_questions import PUBLIC_ANSWERS

    for prompt in PUBLIC_ANSWERS:
        words = re.findall(r"[а-яё0-9]+", prompt.casefold())
        for start in range(len(words)):
            for end in range(start + 1, len(words) + 1):
                fragment = " ".join(words[start:end])
                assert classify_intent(fragment, mode="menu_ready") != "help_request", fragment
    # Do not weaken a child's own request to resolve a problem in a prompt.
    assert classify_intent("нужна помощь", mode="menu_ready") == "help_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,critical", [
    ("Мишка, помоги мне нажать на пятёрку.", False),
    ("Мишка, что на 5? Мне нужна помощь", True),
    ("Вызови, пожалуйста, взрослого", True),
])
async def test_button_alert_is_not_an_escalation_but_a_request_can_upgrade_it(tmp_path, speech, critical):
    from test_stand_menu_enabled_buttons import MenuStand

    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        await h.done()
        first = h.stand.operator.snapshot()["alert"]
        assert first["kind"] == "help_button"
        await h.stand.inject("text", {"text": speech})
        current = h.stand.operator.snapshot()["alert"]
        assert current["episode"] == first["episode"]
        assert not current["delivery_confirmed"]
        if critical:
            assert h.state.mode == "safety_stop"
            assert current["kind"] != "help_button"
            await h.key(7)
            assert h.state.mode == "safety_stop"
        else:
            assert h.state.mode == "wellbeing_check"
            assert h.state.active_audio_id == "HELP_CONTROLS"
            assert current["kind"] == "help_button"
            await h.done()
            await h.key(7)
            assert h.state.mode == "root_menu"
            assert not h.stand.operator.snapshot()["alert"]
    finally:
        await h.close()
