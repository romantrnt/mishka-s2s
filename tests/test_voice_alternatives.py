"""A visitor can weigh up activities, choose one, change their mind, or ask for help."""
import pytest

from app.foundation.activity_requests import (
    catalogue_request_candidate, named_game_candidate, named_story_candidate,
)
from app.foundation.s2s import ResponseTagParser
from app.foundation.voice_controls import navigation_intent
from test_activity_request_gate import classified
from test_conversation_focus import wire, statement
from test_home_mixed_help_request import check_request, events
from test_opening_subject_boundaries import drain, prepare
from test_public_chat_continuity import pcm

ALTERNATIVES = [
    "Хочу квиз или игру в слова.",
    "Хочу сказку или игру.",
    "Давай поиграем, или послушаем сказку?",
    "Включи игру в слова либо викторину.",
    "Хочу викторину, либо игру.",
    "Открой сказки, или давай в слова.",
    "Включи Айболита либо Телефон.",
    "Хочу играть, или нет?",
    "Хочу новую сказку или обычную.",
    "Мишка, давай поиграем или поговорим.",
]


@pytest.mark.parametrize("phrase", ALTERNATIVES)
@pytest.mark.asyncio
async def test_an_alternative_never_becomes_consent_to_any_candidate(phrase):
    for mode in ("root_menu", "menu_ready", "game_menu", "fixed_story_menu", "bear_dialogue"):
        assert navigation_intent(phrase, mode=mode) is None
    assert not named_game_candidate(phrase)
    assert not named_story_candidate(phrase)
    assert not catalogue_request_candidate(phrase)
    gate, attempted = classified()
    for proposal in ('<action type="open_catalog" catalog="games"/>',
                     '<action type="open_catalog" catalog="stories"/>',
                     '<action type="offer_game" game_id="quiz"/>',
                     '<action type="play_story" story_id="fixed_aibolit_v1"/>'):
        action = ResponseTagParser().parse(proposal)[0]
        assert not await gate.authorize(phrase, action, object())
    assert not attempted


@pytest.mark.parametrize("phrase,target", [
    ("Хочу игры или сказки. Нет, хочу викторину!", "quiz"),
    ("Квиз либо сказка, хотя нет, давай в слова.", "word_game"),
    ("В книге было «квиз или игра», а я хочу викторину.", "quiz"),
    ("Открой «Вопросы Мишки».", "quiz"),
])
@pytest.mark.asyncio
async def test_only_current_choice_reaches_independent_authorization(phrase, target):
    assert named_game_candidate(phrase) == target
    action = ResponseTagParser().parse(f'<action type="offer_game" game_id="{target}"/>')[0]
    gate, requests = classified()
    assert await gate.authorize(phrase, action, object())
    assert len(requests) == 1
    assert phrase in requests[0]["messages"][-1]["content"]


@pytest.mark.parametrize("words,intent", [
    ("Расскажи или спроси", "open_support_menu"),
    ("Мне нужна помощь", "help_request"),
    ("Хочу сказку.", "open_fixed_story_menu"),
    ("Хочу послушать сказку или поиграть. Нет, лучше викторину!", "play_named_game"),
    ("Я передумал, давай поиграем.", "open_game_menu"),
])
def test_actual_titles_and_definite_choices_still_work(words, intent):
    assert navigation_intent(words, mode="root_menu") == intent


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("next_words,expected", [
    ("Хочу квиз.", "game_started"),
    ("Позови взрослого.", "help_requested"),
    ("Мне трудно дышать.", "urgent_safety"),
])
async def test_six_pcm_clarification_then_real_choice_or_assistance(tmp_path, monkeypatch, card, next_words, expected):
    h, _ = await prepare(tmp_path, monkeypatch, card)
    try:
        await h.key(6)
        await drain(h)
        h.app.bounded_s2s.activity_request_gate, attempts = classified()
        model = wire(monkeypatch, statement("Во что сначала сыграем?"))
        phrase = "Хочу квиз или игру в слова."
        result = await pcm(h, phrase, .99)
        assert result["reason"] == "dialogue_turn" and h.state.mode == "bear_dialogue"
        assert not attempts and not events(h) and not h.state.pending_game_offer
        assert len(model) == 1 and model[0]["messages"][-1]["content"] == phrase
        assert "выбрать" in model[0]["messages"][-2]["content"]
        assert [branch["properties"]["type"]["enum"] for branch in model[0]["format"]["oneOf"]] == [["say"]]
        await drain(h)
        result = await pcm(h, next_words, .99)
        assert result["reason"] == expected
        if expected == "game_started":
            assert h.state.active_game_id == "quiz" and len(attempts) == 1
            assert h.state.game_return_mode == "bear_dialogue"
            assert not events(h)
        else:
            assert not attempts
            check_request(h, expected)
            assert events(h) == [("alert_opened", expected)]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase,key,next_phrase,slot", [
    ("Мишка, хочу вторую игру", 1, "Хочу вторую игру", 2),
    ("Мишка, хочу первую сказку", 2, "Хочу первую сказку", 1),
    ("Мишка, я выбираю сказку вторую", 2, "Я выбираю сказку вторую", 2),
    ("Мишка, хочу вторую тему", 3, "Вторую тему", 2),
])
async def test_number_needs_its_page_then_maps_to_the_visible_item(tmp_path, monkeypatch, phrase, key, next_phrase, slot):
    h, model = await prepare(tmp_path, monkeypatch, False)
    try:
        h.app.canonical_runtime.stories.stories["fixed_neznayka_v1"]["display_title"] = "Лесная сказка"
        if key == 3:
            from test_story_refresh_recovery import providers
            from app.foundation.validation import AsyncResponseValidator
            llm, mini, *_ = await providers()
            h.app.bounded_s2s.llm = llm
            h.app.bounded_s2s.response_validator = AsyncResponseValidator(mini=mini)
        output = h.app.bounded_s2s.tts
        result = await pcm(h, phrase, .99)
        assert result["reason"] == "voice_menu_clarification"
        assert h.state.mode in {"root_menu", "menu_ready"} and not model and not events(h)
        assert not h.state.active_story_id and not h.state.active_game_id
        tip = output.texts[-1].casefold()
        assert ("нажми " + {1: "один", 2: "два", 3: "три"}[key]) in tip
        assert h.state.active_audio_id == "MENU_CLARIFY"
        old = dict(h.app._active_audio["stand"])
        await h.key(key)
        page = h.state.scene_menu_descriptor
        expected = next(i["id"] for i in page["items"] if i["slot"] == slot)
        assert not (h.state.active_story_id or h.state.active_game_id)
        owner = h.state.playback_lease
        await h.done(old)
        assert h.state.playback_lease == owner
        await drain(h)
        if key == 3:
            assert h.state.mode == "personal_story_theme" and expected
            assert navigation_intent(next_phrase, mode=h.state.mode, descriptor=page) == "menu_select_2"
        else:
            await pcm(h, next_phrase, .99)
            assert (h.state.active_story_id if key == 2 else h.state.active_game_id) == expected
        assert not model and not events(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("page,phrase", [
    (None, "Мишка, хочу сказку или поиграть."),
    (1, "Мишка, хочу викторину или игру в слова."),
    (2, "Мишка, хочу Айболита или Телефон."),
])
async def test_home_and_submenu_accept_one_choice_without_losing_the_page(tmp_path, monkeypatch, page, phrase):
    h, model = await prepare(tmp_path, monkeypatch, True)
    try:
        h.app.canonical_runtime.stories.stories["fixed_neznayka_v1"]["display_title"] = "Лесная сказка"
        if page:
            await h.key(page)
            await drain(h)
            if h.state.scene_menu_phase == "repeat_listen":
                await pcm(h, "Нет", .99)
        before = h.state.mode
        descriptor = h.state.scene_menu_descriptor
        assert not h.state.active_audio_id
        response = await pcm(h, phrase, .99)
        assert response["reason"] == ("scene_menu_choice_clarification" if page else "voice_menu_clarification")
        assert not model and not events(h) and h.state.mode == before
        assert descriptor == h.state.scene_menu_descriptor
        assert "один" in h.app.bounded_s2s.tts.texts[-1].casefold()
        previous = dict(h.app._active_audio["stand"])
        await h.key(2)
        chosen = h.state.mode
        assert chosen == {None: "fixed_story_menu", 1: "game_active", 2: "fixed_story_playing"}[page]
        await h.done(previous)
        assert h.state.mode == chosen and not events(h)
    finally:
        await h.close()


@pytest.mark.parametrize("phrase", [
    "Какая игрушка лучше, поезд или машинка?", "Хочу узнать, кто выше, жираф или носорог.",
    "Придумай имя лисичке или волчонку.", "Мама сказала: хочу игру или сказку.",
    "Расскажи, почему игрушки делают из дерева или металла.",
    "Давай поговорим про игрушки или животных.",
])
def test_ordinary_questions_are_not_activity_choices(phrase):
    from app.foundation.system_prompt import conversation_focus
    focus = conversation_focus(phrase, [], name=None, young=False, older=False)
    assert not focus or focus.speech != "choice"


@pytest.mark.parametrize("words,expected", [
    ("Хочу узнать расписание", "open_schedule_weather"),
    ("Я хочу узнать, какая погода", "open_schedule_weather"),
    ("Хочу узнать про клинику", "open_support_menu"),
    ("Хочу игрушку", None),
    ("Почему я хочу играть", "ask_mishka_now"),
    ("Я хочу узнать, почему летают машины", None),
])
def test_day_and_clinic_queries_keep_their_routes(words, expected):
    assert navigation_intent(words, mode="root_menu") == expected


@pytest.mark.asyncio
async def test_an_unresolved_alternative_cannot_get_a_receipt_from_an_overconfident_classifier():
    from app.foundation.activity_requests import ActivityRequestGate

    class Permissive:
        async def classify(self, *args):
            return True

    action = ResponseTagParser().parse('<action type="open_catalog" catalog="games"/>')[0]
    gate = ActivityRequestGate(Permissive())
    assert await gate.authorize("Хочу игры.", action, object())
    for phrase in ALTERNATIVES:
        assert not await gate.authorize(phrase, action, object())


@pytest.mark.asyncio
@pytest.mark.parametrize("page,phrase", [
    (1, "Хочу квиз или игру в слова"),
    (2, "Хочу сказку Айболит либо Телефон"),
])
async def test_alternatives_are_not_yes_to_an_unrelated_repeat_question(tmp_path, monkeypatch, page, phrase):
    h, model = await prepare(tmp_path, monkeypatch, False)
    try:
        h.app.canonical_runtime.stories.stories["fixed_neznayka_v1"]["display_title"] = "Лесная сказка"
        await h.key(page)
        await drain(h)
        assert h.state.scene_menu_phase == "repeat_listen"
        old = h.state.scene_menu_descriptor
        ignored = await pcm(h, phrase, .99)
        assert ignored["reason"] == "background_speech_ignored"
        assert h.state.scene_menu_phase == "repeat_listen" and not h.state.active_audio_id
        result = await pcm(h, "Мишка, " + phrase, .99)
        assert result["reason"] == "scene_menu_choice_clarification"
        assert h.state.active_audio_id == "CATALOGUE_CLARIFY"
        assert h.state.scene_menu_descriptor == old and h.state.scene_menu_phase == "ready"
        assert not model and not events(h)
        await h.key(1)
        assert h.state.mode == ("game_active" if page == 1 else "fixed_story_playing")
    finally:
        await h.close()


@pytest.mark.parametrize("phrase,opts", [
    ("Про космос или про море", {"allow_bare": True, "allow_answer": True}),
    ("Хочу историю про космос либо про море", {"require_invent": True}),
    ("Лучше про море или про лес", {"require_switch": True}),
])
def test_a_choice_between_two_topics_is_not_a_request_for_both_or_a_switch(phrase, opts):
    from app.foundation.personal_story import parse_story_topic_request
    assert parse_story_topic_request(phrase, **opts) is None
    assert parse_story_topic_request("Про море и про лес", allow_bare=True)[1] == "море и лес"
    assert parse_story_topic_request("Про лилию", allow_bare=True)[1] == "лилию"
