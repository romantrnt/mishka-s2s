"""A complete, confident self-introduction can answer both guest questions once."""
import json

import pytest

from test_guest_self_introduction import check_state, name_capture
from test_name_initial_quiet import bind
from test_spontaneous_guest_name import post_aec_reply

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("text,name,age", [
    ("Меня зовут Лёша, мне пять лет.", "Лёша", 5),
    ("Мишка, меня зовут Лёша, мне пять лет", "Лёша", 5),
    ("Привет, меня зовут Лена, мне пять лет", "Лена", 5),
    ("Эм, меня зовут Андрюша, мне 6 лет", "Андрюша", 6),
    ("Я Андрюша, мне пять лет", "Андрюша", 5),
    ("Мишка, привет! Мне пять лет, меня зовут Лёша.", "Лёша", 5),
    ("Мне четыре года и меня зовут Андрюша", "Андрюша", 4),
    ("Меня зовут Соня мне 6 лет", "Соня", 6),
    ("Мне семь лет, а меня зовут Али-Муса", "Али-Муса", 7),
])
async def test_name_and_explicit_age_are_acknowledged_before_greeting(text, name, age):
    from app.foundation.canonical_contract import exhibition_age_words
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        assert h.state.display_name == name
        assert h.state.reported_age == h.state.age_years == age
        assert h.state.age_band_source == "exhibition_voice"
        assert h.state.mode == "exhibition_age_complete"
        assert h.state.active_audio_id == "AGE_ACCEPTED"
        assert h.render.texts[-1] == f"Тебе {exhibition_age_words(age)}. Спасибо!"
        assert [t["kind"] for t in h.state.dialogue_memory.bounded_turns] == ["name", "age_selection"]
        assert text not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        await h.complete()
        assert h.state.active_audio_id == "NAME_GREETING"
        await h.complete()
        assert h.state.mode == "exhibition_onboarding_complete"
        await h.send("HandsetPlaced")
        await h.name(hint=False)
        assert h.state.reported_age is h.state.age_years is h.state.display_name is None
        assert not h.state.dialogue_memory.bounded_turns


@pytest.mark.parametrize("text,name", [
    ("Меня зовут Лёша, мне пять", "Лёша"),
    ("Меня зовут Лёша, мне пять лет?", "Лёша"),
    ("Меня зовут Лёша, мне, кажется, пять лет", "Лёша"),
    ("Меня зовут Лёша, а брату пять лет", "Лёша"),
    ("Меня зовут Лёша, мне пять или шесть лет", None),
    ("Меня зовут Лёша, мне скоро пять лет", "Лёша"),
    ("Меня зовут Лёша, мне пять лет, у меня два кота", "Лёша"),
    ("Меня зовут Настя, ой, точнее Лиза, мне пять лет", "Лиза"),
    ("Мне пять лет и меня зовут Полина, точнее Катя", "Катя"),
    ("Меня зовут Соня, мне 12 лет", "Соня"),
])
async def test_incomplete_ambiguous_or_corrected_declarations_do_not_set_age(text, name):
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        assert h.state.reported_age is h.state.age_years is None
        check_state(h, name)
        if name is None:
            assert h.state.mode == "exhibition_name_capture"


async def test_name_confirmation_does_not_confirm_an_uncertain_age():
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, "Мне пять лет и меня зовут Полина", confidence=.72)
        assert h.state.active_audio_id == "NAME_CONFIRMATION"
        await h.complete()
        await post_aec_reply(h, stand, "Да")
        assert h.state.display_name == "Полина"
        assert h.state.reported_age is h.state.age_years is None
        assert h.state.active_audio_id == "PHRASE_108"


async def test_combined_answer_graph_permission_is_voice_only_and_safety_scoped():
    from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer
    graph = CanonicalLangGraphAuthorizer()
    for source, intent in (("exhibition_name_question", "exhibition_name_verified"),
                           ("exhibition_name_capture", "free_speech")):
        def allowed(event="VoiceIntentReady", action=intent, safety="none"):
            return graph.authorize(source, "exhibition_age_complete", event,
                                   intent=action, safety_level=safety)["ok"]
        assert allowed()
        for event in ("ButtonPressed", "SpeechStarted", "AudioCompleted", "AudioFailed", "DialogueFallback"):
            assert not allowed(event)
        assert not allowed(action="help_request")
        assert not allowed(action="exhibition_name_skip")
        assert not allowed(safety="urgent")
        assert not allowed(safety="concern")


async def test_hangup_during_acknowledgement_cannot_greet_a_new_visitor():
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, "Меня зовут Лёша, мне пять лет")
        assert h.state.active_audio_id == "AGE_ACCEPTED"
        old = dict(h.app._active_audio[h.sid])
        await h.send("HandsetPlaced")
        await h.name(hint=False)
        await h.send("AudioCompleted", {**old, "response_id": "AGE_ACCEPTED"})
        assert h.state.active_audio_id == "PHRASE_099"
        assert h.state.reported_age is h.state.age_years is h.state.display_name is None
        assert not h.state.dialogue_memory.bounded_turns


async def test_another_source_cannot_inherit_the_recognizers_confidence():
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await h.send("SpeechReceived", {"_name_confident": True}, "Меня зовут Соня, мне пять лет")
        assert h.state.display_name == "Соня"
        assert h.state.active_audio_id == "PHRASE_108"
        assert h.state.reported_age is h.state.age_years is None

@pytest.mark.parametrize("text", [
    "Привет, я Андрюша, а брату пять лет",
    "Я Лена, мне пять лет?",
    "Мишка, мне вроде пять лет, меня зовут Лёша",
    "Эм, меня зовут Соня, мне пять или шесть лет",
    "Мишка, меня зовут Лёша, мне пять лет назад подарили мяч",
    "Она сказала: «Я Лена, мне пять лет»",
])
async def test_greeting_does_not_authorize_uncertain_age(text):
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        assert h.state.reported_age is h.state.age_years is None
        assert h.state.active_audio_id != "AGE_ACCEPTED"
