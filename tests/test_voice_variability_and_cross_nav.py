"""Tests for colloquial/noisy voice routing, self-correction, negation/past guards, and cross-mode jumps."""
from __future__ import annotations

import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.canonical_services import classify_intent
from app.foundation.voice_controls import navigation_intent


@pytest.mark.parametrize("mode", ["root_menu", "bear_dialogue", "game_active", "fixed_story_playing"])
def test_colloquial_noisy_and_self_corrected_voice_routes_cleanly(mode):
    roman = "Бяяя, Мишка, я хачу паслушать так называемые текстоговорительные ебаторительные сказко-истории"
    assert navigation_intent(roman, mode=mode) == "open_fixed_story_menu"
    assert classify_intent(roman, mode=mode) == "open_fixed_story_menu"

    assert navigation_intent("Хочу играть… нет, лучше сказку", mode=mode) == "open_fixed_story_menu"
    assert navigation_intent("Давай в слова, ой, нет, лучше в викторину", mode=mode) == "play_named_game"

    # Negations and past-tense mentions must NEVER launch stories/games
    assert navigation_intent("не хочу сказку", mode=mode) in (None, "stop_story")
    assert navigation_intent("вчера слушал сказку", mode=mode) is None
    assert classify_intent("вчера слушал сказку", mode=mode) == "free_speech"


def test_cross_mode_voice_transitions_and_dialogue_return():
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", "s-nav", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["s-nav"]
    st.mode = "bear_dialogue"
    st.expected_inputs = ["speech", "button_7", "handset_down"]

    # Jump directly from bear_dialogue -> fixed_story_menu without going through root_menu
    d1 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-nav", 2, st.state_version, "uart_audio", {
        "intent": classify_intent("Хочу сказку", mode=st.mode),
        "safety_severity": "none", "safety_reason": "deterministic",
    }, "c2", 2.0, 2.0), transient_text="Хочу сказку", personal_welcome_answer_verified=True)
    assert d1["state"]["mode"] == "fixed_story_menu"
    assert d1["state"]["activity_return_mode"] == "bear_dialogue"

    # Jump directly from fixed_story_menu -> game_menu -> back returns to bear_dialogue
    d2 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-nav", 3, st.state_version, "uart_audio", {
        "intent": classify_intent("Давай поиграем в какую-нибудь игру", mode=st.mode),
        "safety_severity": "none", "safety_reason": "deterministic",
    }, "c3", 3.0, 3.0), transient_text="Давай поиграем в какую-нибудь игру", personal_welcome_answer_verified=True)
    assert d2["state"]["mode"] == "game_menu"
    assert d2["state"]["activity_return_mode"] == "bear_dialogue"

    # Exit game_menu via "Не хочу больше играть" -> returns to bear_dialogue
    d3 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-nav", 4, st.state_version, "uart_audio", {
        "intent": classify_intent("Не хочу больше играть", mode=st.mode),
        "safety_severity": "none", "safety_reason": "deterministic",
    }, "c4", 4.0, 4.0), transient_text="Не хочу больше играть", personal_welcome_answer_verified=True)
    assert d3["state"]["mode"] == "bear_dialogue"


def test_direct_game_exit_and_safety_stop_guards():
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", "s-g", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["s-g"]
    rt._start_game(st, "word_game", 2.0, from_dialogue=True)
    assert st.mode == "game_active"

    # "Не хочу больше играть" genuinely exits the active game back to bear_dialogue
    dec = rt.handle(CanonicalEvent("VoiceIntentReady", "s-g", 2, st.state_version, "uart_audio", {
        "intent": classify_intent("Не хочу больше играть", mode=st.mode),
        "safety_severity": "none", "safety_reason": "deterministic",
    }, "c2", 3.0, 3.0), transient_text="Не хочу больше играть", personal_welcome_answer_verified=True)
    assert dec["state"]["mode"] == "bear_dialogue"

    # safety_stop blocks voice transitions
    rt._enter_local_safety(st, severity="urgent", reason="urgent_safety")
    blocked = rt.handle(CanonicalEvent("VoiceIntentReady", "s-g", 3, st.state_version, "uart_audio", {
        "intent": "open_fixed_story_menu", "safety_severity": "none", "safety_reason": "deterministic",
    }, "c3", 4.0, 4.0), transient_text="Хочу сказку", personal_welcome_answer_verified=True)
    assert blocked["state"]["mode"] == "safety_stop"
