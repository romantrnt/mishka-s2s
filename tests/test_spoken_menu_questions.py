"""Public controls only. Actual application owner, fake AEC and scripted PCM."""
import pytest

from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.scene_menus import (
    STORY_GUIDE_CREATE, STORY_GUIDE_NEW, STORY_GUIDE_PICK, STORY_GUIDE_ROOT, story_guide_request,
)
from clinical_menu_guide_helpers import complete, key, playback_started, say, scene, sync_sequence

CALL = "Мишка, Мишка, ну Мишка!"
QUESTION = "Ого, Мишка, а что такое новая сказка?"


@pytest.mark.parametrize("text", [
    QUESTION, "Эй, Здоровяк! Скажи мне, пожалуйста, зачем нужна двойка?",
    "Мишка, что будет, если я нажму на кнопку 6?", "Мишка, про что четвёрка?",
    "Мишка! Что на пятой кнопке?", "Мишка, что делает стрелочка?",
    "Мишка, а в чём разница между четвёркой и шестёркой?",
    "Мишка, для чего кнопка номер четыре?", "Ой, Мишка, объясни, как работает шестёрка",
    "Мишка, можешь подсказать, что будет на тройке?", "Мишка, Мишка, что значит своя история?",
])
def test_direct_full_control_questions(text):
    assert story_guide_request(text) == "addressed"


@pytest.mark.parametrize("text", [
    "Здравствуйте, Семён Геннадьевич, как вы поживаете?", "Мишка два", "Нажми пять",
    "Мама сказала: Мишка, что делает пятёрка?", "Мишка, я знаю, что делает пятёрка",
    "Я спросил у Мишки, зачем нужна кнопка пять", "Мишка, не надо", "Эй, Дима, ты тут?",
    "Мишка, что делает пять плюс шесть?", "Мишка, что такое кнопка 9?",
    "Мне шесть с половиной", "Мишка, что такое пятый этаж?", "Слышишь?",
    "Давай играть в кнопки пять и шесть", "«Мишка, что на пятой кнопке?»",
    "Саша, что будет, если нажать на кнопку пять?", "Мишка, ты тут сидишь?",
    "Мишка, ты слышишь, как я рассказываю сказку?", "Мишка, давай включим помощь",
    "Мишка, что значит своя история? Мне нужна помощь!", "Мишка, Мишка, я рассказал историю",
    "Мишка, ты меня слышишь? Не нажимай пять", "Мишка я думал, что ты меня слышишь",
])
def test_not_a_menu_explanation(text):
    assert story_guide_request(text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    QUESTION, "Ой! Мишка, что такое своя сказка?", "Мишка! Мишка! Что значит новая история?",
])
async def test_first_time_question_can_interrupt_without_choosing_a_tale(text):
    async with scene("tour") as (h, stand):
        old = dict(h.app._active_audio[h.sid])
        result = await say(h, stand, text)
        assert result["updates"] == ["story_menu_guide"]
        assert h.state.mode == "menu_ready" and not h.state.root_menu_heard
        assert h.render.texts[-1] in {STORY_GUIDE_ROOT, STORY_GUIDE_NEW}
        owner = h.played[-1]
        sync_sequence(h, stand)
        await h.send("AudioCompleted", {**old, "response_id": "PHRASE_008"})
        assert stand._pcm_owner_current(owner, None)
        await key(h, stand, 3)
        assert not stand._pcm_owner_current(owner, None)
        assert h.state.mode == "personal_story_theme"


@pytest.mark.asyncio
@pytest.mark.parametrize("slot,five,seven", [
    (0, "выслушаю", "погоду"), (1, "в слова", "вернёт"), (2, "сказку", "вернёт"),
    (3, "историю", "вернёт"), (4, "не нужна", "вернёт"), (7, "не нужна", "вернёт"),
])
async def test_attention_follow_up_and_arrow_are_owned_by_the_page(slot, five, seven):
    async with scene("tour" if not slot else "ready") as (h, stand):
        if slot:
            await key(h, stand, slot)
            if h.state.active_audio_id:
                await playback_started(h)
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        page = h.state.mode if slot else "menu_ready"
        for index, (text, expected) in enumerate([
            (CALL, "Я здесь"), ("Про пятёрку", five), ("Мишка, а что делает стрелочка?", seven),
        ]):
            if index:
                await complete(h, stand)
            result = await say(h, stand, text)
            assert result["updates"] == ["story_menu_guide"]
            assert h.state.mode == page and h.state.active_audio_id == "STORY_GUIDE"
            assert expected in h.render.texts[-1] and stand._pcm_owner_current(h.played[-1], None)
            assert monitor.snapshot()["alert"] is None
        await complete(h, stand)
        # The owned follow-up was consumed, not a global always-on command.
        assert "story_menu_guide" not in (await say(h, stand, "Про пятёрку"))["updates"]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["tour", "ready", "story"])
async def test_presence_check_then_question_while_answering(where):
    async with scene(where) as (h, stand):
        assert (await say(h, stand, "Мишка, ты меня слышишь?"))["updates"] == ["story_menu_guide"]
        before = h.played[-1]
        first = dict(h.app._active_audio[h.sid])
        assert "Я здесь" in h.render.texts[-1]
        assert (await say(h, stand, "Что такое своя история?"))["updates"] == ["story_menu_guide"]
        second = h.played[-1]
        assert not stand._pcm_owner_current(before, None)
        sync_sequence(h, stand)
        await h.send("AudioCompleted", {**first, "response_id": "STORY_GUIDE"})
        assert stand._pcm_owner_current(second, None)
        assert h.render.texts[-1] in {STORY_GUIDE_ROOT, STORY_GUIDE_NEW, STORY_GUIDE_PICK, STORY_GUIDE_CREATE}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["profile", "timer", "page"])
async def test_follow_up_does_not_cross_users_or_menus(change):
    async with scene("tour") as (h, stand):
        await say(h, stand, CALL)
        await complete(h, stand)
        if change == "profile":
            h.app._profile_context_generations[h.sid] = 5
        elif change == "timer":
            h.clock[0] += 9.
        else:
            await key(h, stand, 2)
            await playback_started(h)
        result = await say(h, stand, "Про пятёрку")
        assert "story_menu_guide" not in result["updates"]


@pytest.mark.asyncio
@pytest.mark.parametrize("slot,phrase", [
    (0, "поболтать"), (1, "не нужна"), (2, "не нужна"), (3, "не нужна"),
    (4, "не нужна"), (7, "не нужна"),
])
async def test_no_topic_invitation_for_unavailable_generation(slot, phrase):
    async with scene("tour" if not slot else "ready") as (h, stand):
        if slot:
            await key(h, stand, slot)
            await playback_started(h)
        result = await say(h, stand, "Мишка, что будет, если нажать на шестёрку?")
        assert result["updates"] == ["story_menu_guide"]
        assert phrase in h.render.texts[-1] and stand._pcm_owner_current(h.played[-1], None)


@pytest.mark.asyncio
async def test_six_on_capable_story_page_is_not_chat_and_does_not_execute():
    from test_personal_story_service import engine
    async with scene("story") as (h, stand):
        service = engine("4-5")
        h.app.bounded_s2s.llm = service.llm
        h.app.bounded_s2s.response_validator = service.response_validator
        await say(h, stand, "Мишка, что будет, если нажать на шестёрку?")
        assert h.state.mode == "personal_story_theme" and h.render.texts[-1] == STORY_GUIDE_CREATE
        assert stand._pcm_owner_current(h.played[-1], None)
        await complete(h, stand)
        await key(h, stand, 6)
        assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"


@pytest.mark.asyncio
async def test_duplicate_does_not_restart_but_different_full_question_takes_ownership():
    async with scene("tour") as (h, stand):
        first = "Мишка, а в чём разница между четвёркой и шестёркой?"
        await say(h, stand, first)
        assert "четвёрке" in h.render.texts[-1] and "шестёрке" in h.render.texts[-1]
        before = h.played[-1]
        n = len(h.render.texts)
        await say(h, stand, first)
        assert len(h.render.texts) == n and stand._pcm_owner_current(before, None)
        second = await say(h, stand, "Мишка, для чего нужна кнопка пять?")
        assert second["updates"] == ["story_menu_guide"]
        assert not stand._pcm_owner_current(before, None)
        assert "выслушаю" in h.render.texts[-1]
        assert h.state.mode == "menu_ready" and stand._pcm_owner_current(h.played[-1], None)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,confidence", [
    ("Мишка, что будет, если нажать на кнопку пять?", .12),
    (CALL, .12), ("Мама, что означает кнопка 5?", .99), ("Что на пятой кнопке?", .99),
    ("Что делает шестёрка?", .99), ("Ого, Семён Геннадьевич, как поживаете?", .99),
])
async def test_uncertain_or_other_speaker_does_not_take_over(text, confidence):
    async with scene("tour") as (h, stand):
        old = h.state.playback_lease
        result = await say(h, stand, text, confidence)
        assert "story_menu_guide" not in result["updates"]
        assert h.state.active_audio_id == "PHRASE_008" and old == h.state.playback_lease


@pytest.mark.asyncio
async def test_address_is_not_lost_during_the_title_before_the_listing():
    from clinical_menu_guide_helpers import name_capture
    async with name_capture(hint=False) as (h, stand, _):
        await complete(h, stand)
        await key(h, stand, 7)
        await complete(h, stand)
        await key(h, stand, 4)
        await complete(h, stand)
        await h.send("ExhibitionOnboardingComplete")
        assert h.state.active_audio_id == "SECTION_ROOT"
        await playback_started(h)
        result = await say(h, stand, QUESTION)
        assert result["updates"] == ["story_menu_guide"]
        assert h.state.mode == "menu_ready" and not h.state.root_menu_heard
        assert h.render.texts[-1] in {STORY_GUIDE_NEW, STORY_GUIDE_ROOT}
        assert stand._pcm_owner_current(h.played[-1], None)


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [0, 1, 2, 3, 4, 7])
async def test_all_ordinals_explain_not_select(slot):
    async with scene("tour" if not slot else "ready") as (h, stand):
        if slot:
            await key(h, stand, slot)
            await playback_started(h)
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        page = h.state.mode if slot else "menu_ready"
        choices = "первой второй третьей четвёртой пятой шестой седьмой".split()
        for number, word in enumerate(choices, 1):
            if number > 1:
                await complete(h, stand)
            result = await say(h, stand, f"Мишка, а что на {word} кнопке?")
            assert result["updates"] == ["story_menu_guide"]
            assert h.state.mode == page and h.state.active_audio_id == "STORY_GUIDE"
            assert stand._pcm_owner_current(h.played[-1], None)
            assert monitor.snapshot()["alert"] is None
        if slot:
            assert "вернёт" in h.render.texts[-1]
        else:
            assert "погоду" in h.render.texts[-1]


@pytest.mark.parametrize("age", ["1-3", "4-5", "6-7"])
def test_catalogues_explain_actual_actions_and_disclose_no_card_values(age):
    from app.foundation.game_engine import IMMERSIVE_GAME_SPECS, ONHOOK_GAME_SPECS
    from app.foundation.menu_content import build_menu_page
    from app.foundation.menu_questions import control_reply, BACK, NEXT, NO_ACTION
    for specs, second, fifth in [
        (IMMERSIVE_GAME_SPECS, "вопрос", "слова"),
        (ONHOOK_GAME_SPECS, "огоньком", "вместе"),
    ]:
        page = build_menu_page("game_menu", age, game_specs=specs)
        assert second in control_reply(2, page) and fifth in control_reply(5, page)
        assert all(control_reply(n, page) for n in range(1, 6))
        assert control_reply(6, page) == NO_ACTION and control_reply(7, page) == BACK
    public = (("date", "Дата"), ("schedule", "Расписание"), ("weather", "Погода"),
              ("where_now", "Текущее занятие"), ("card_doctors", "Врачи в моей карточке"))
    first, second = (build_menu_page("schedule_weather", age, p, day_items=public) for p in (0, 1))
    assert "число" in control_reply(1, first) and "расписание" in control_reply(2, first)
    assert "занятие" in control_reply(1, second) and "врачах" in control_reply(2, second)
    assert control_reply(6, first) == NEXT and control_reply(7, second) == BACK
