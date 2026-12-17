"""End-of-conversation, help and false-activation boundaries on synthetic hardware."""
import json

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.system_prompt import attention_request
from app.foundation.voice_controls import dialogue_farewell
from clinical_menu_guide_helpers import say, scene
from test_voice_goodbye import check_farewell, dialogue, finish, phone, sink, talk

GOODBYES = [
    "Всё, Мишка, пока.", "Ну всё, Мишка, до свидания!", "Ладно, Здоровяк, до встречи",
    "Всё, спасибо, пока-пока", "Ну, Мишка, до скорого!", "Мишка, всё, пока, спасибо.",
]
HELP = [
    "Всё, Мишка, пока. Мне нужна помощь.",
    "Мне нужна помощь! Ну всё, Мишка, до свидания.",
    "Ну, Мишка, пока, но мне помощь нужна!",
    "Мишка, ты меня слышишь? Мне нужна помощь.",
    "Мишка, Мишка, ну Мишка! Помоги мне!",
    "Мишка, что делает пятёрка? Мне нужна помощь.",
    "Мне нужна помощь. Ого, Мишка, а что такое новая сказка?",
    "Мишка, в чём разница между четвёркой и шестёркой? Мне нужна помощь!",
]


@pytest.mark.parametrize("text", GOODBYES)
def test_natural_farewell_is_a_whole_turn(text):
    assert dialogue_farewell(text)
    assert classify_intent(text, mode="bear_dialogue") != "help_request"


@pytest.mark.parametrize("text", [
    "Мишка, пока не уходи", "Ну всё, Мишка, пока я слушаю сказку, останься здесь",
    "Мой друг сказал: всё, Мишка, пока", "«Всё, Мишка, пока»", "Когда ты скажешь пока?",
    "Всё ещё рано прощаться", "Ладно, подожди пока", "Пока мне не хочется",
    "Мишка до встречи с мамой ещё далеко?", "Не надо говорить пока-пока",
    "Мишка, а до свидания это как?", "Мишка, спасибо, пока рассказывай",
    "Мишка, пока, но мне нужна помощь с игрой", "Мишка, Мишка, ну Мишка!",
])
def test_no_truncated_clauses_or_quoted_or_reported_goodbyes(text):
    assert not dialogue_farewell(text)


@pytest.mark.parametrize("text", [
    "Мишка, Мишка, ну Мишка", "Эй, Здоровяк, ты меня слушаешь?",
    "Мишка, ты тут?", "Мишка, ты слышишь меня?", "Алло, Мишка, ты на месте?",
])
def test_dialogue_does_not_treat_check_in_as_topic_change(text):
    assert attention_request(text)


@pytest.mark.parametrize("text", [
    "Мишка, ты меня слышишь, давай в игры", "Мишка, Мишка, скажи мне",
    "Сказал «Мишка, ты меня слушаешь?»", "Это Мишка, Мишка мне нравится",
    "Ого, Мишка, новая сказка", "Ты слышишь, как шумит вода?",
])
def test_request_body_is_not_discarded_as_wake(text):
    assert not attention_request(text)


@pytest.mark.parametrize("mode", ["bear_dialogue", "game_active", "menu_ready", "fixed_story_menu"])
@pytest.mark.parametrize("text", HELP)
def test_complete_direct_plea_has_precedence(mode, text):
    assert classify_intent(text, mode=mode) == "help_request"
    assert not dialogue_farewell(text)


@pytest.mark.parametrize("mode", ["bear_dialogue", "menu_ready"])
@pytest.mark.parametrize("text", [
    "Всё, Мишка, пока. Мне не нужна помощь.", "Мне помощь не нужна, Мишка, пока.",
    "«Всё, Мишка, пока. Мне нужна помощь»", "Мишка, скажи: мне нужна помощь",
    "Мишка, ты меня слышишь? Мне нужна помощь с игрой",
    "Мишка, что такое новая сказка? Мне нужна помощь с ответом",
    "Мишка, что значит «мне нужна помощь»?", "Мишка, что такое мне нужна помощь?",
    "Мишка, что делает пятёрка, если мне нужна помощь?",
    "Мишка, пятёрка нужна, если мне нужна помощь?", "Ого, Мишка, а что такое новая сказка?",
    "Вчера мне нужна помощь была, Мишка, пока", "Что делает пятёрка? Мне нужна помощь с игрой",
    "Мама, ты меня слышишь? Мне нужна помощь.", "Друг сказал: мне нужна помощь. Мишка, пока",
    "Мишка, как спросить нужна ли мне помощь?", "Мишка, давай играть в помощь",
])
def test_negative_report_question_and_third_person_do_not_escalate(mode, text):
    assert classify_intent(text, mode=mode) != "help_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", GOODBYES[:3])
@pytest.mark.parametrize("card,age,name", [
    (True, 2, "Саша"), (True, 5, "Саша"), (True, 7, "Саша"), (False, None, None),
])
async def test_natural_exit_runs_owned_farewell_then_returns_all_controls(tmp_path, text, card, age, name):
    async with phone(tmp_path, card=card, age=age, name=name) as (h, tap, edge, adv, _):
        await dialogue(h, tap, edge, adv)
        index = sink(h)
        result = await talk(h, text)
        assert result["reason"] == "dialogue_goodbye"
        if name:
            assert name not in json.dumps(result.get("outputs"), ensure_ascii=False, default=str)
        word = "Пока, Саша." if name else "Пока."
        tail = "До встречи!" if age == 2 else "Буду рад слышать тебя снова."
        check_farewell(h, index, f"{word} {tail}")
        await finish(h, adv, first_home=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", HELP)
async def test_tour_never_answers_a_guide_instead_of_an_explicit_request(text):
    async with scene("tour") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        result = await say(h, stand, text)
        assert result["updates"] == ["help_requested"]
        assert h.state.mode == "safety_stop" and h.state.active_audio_id == "PHRASE_091"
        snap = monitor.snapshot()
        assert snap["alert"]["kind"] == "help_requested"
        assert not snap["alert"]["adult_acknowledged"] and not snap["alert"]["delivery_confirmed"]
        assert len([i for i in snap["items"] if i["kind"] == "alert_opened"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [HELP[0], HELP[3], HELP[5]])
@pytest.mark.parametrize("card", [False, True], ids=["guest", "card"])
async def test_mixed_dialogue_does_not_finish_or_go_home_when_help_is_needed(tmp_path, text, card):
    from test_farewell_help_priority import check_request, dialogue as begin, pcm, PanelStand
    h = PanelStand(tmp_path, identity=card)
    try:
        await begin(h, card)
        result, _ = await pcm(h, text, .99)
        assert result["reason"] == "help_requested"
        assert h.state.active_audio_id == "PHRASE_091"
        check_request(h, "help_requested")
    finally:
        await h.close()
