from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.foundation.canonical_contract import (
    CanonicalRuntime,
    CanonicalState,
    normalize_exhibition_age,
)
from app.foundation.config import Settings
from app.foundation.canonical_contract import CanonicalEvent
from app.foundation.menu_content import _fuzzy_catalogue_choice, numbered_choice
from app.foundation.spoken_numbers import normalize_spoken_numbers
from app.foundation.stand import create_stand_app
from app.foundation.system_prompt import build_system_prompt
from app.foundation.voice_pipeline import _apply_shtorm_pronunciation
from app.foundation import word_game


def _ev(event_type: str, session_id: str = "s-expo", seq: int = 1, sv: int = 0, **payload) -> CanonicalEvent:
    return CanonicalEvent(
        event_type=event_type,
        session_id=session_id,
        sequence=seq,
        state_version=sv,
        source="api",
        payload=payload,
        correlation_id=f"c-{seq}",
        timestamp=1796558400.0 + seq,
    )


def _active_state(session_id: str, *, age_band: str = "3-5", mode: str = "bear_dialogue") -> CanonicalState:
    return CanonicalState(
        session_id=session_id,
        age_band=age_band,
        handset="up",
        mode=mode,
    )


def test_praise_rotation_and_label() -> None:
    rt = CanonicalRuntime()
    state = CanonicalState(session_id="s-praise")
    first = rt._next_praise(state, label="три")
    second = rt._next_praise(state, label="три")
    assert first != second
    assert "три" in first.lower() or first in {"Верно!", "Получилось!", "Отлично!"}


def test_repeat_pattern_progress_praise_and_calm_retry() -> None:
    clock = [10.0]
    rt = CanonicalRuntime(monotonic_now=lambda: clock[0], exhibition_mode=True)
    rt.handle(_ev("HandsetLifted", "s-rp", 1))
    st = rt.sessions["s-rp"]
    st.mode = "game_menu"
    st.safety_severity = "none"
    dec = rt._start_game(st, "repeat_pattern", clock[0])
    state = rt.sessions["s-rp"]
    engine = state.game_engine_state
    assert engine is not None and engine.game_id == "repeat_pattern"
    if engine.phase == "instruction":
        from app.foundation.game_engine import begin_demonstration
        state.game_engine_state = begin_demonstration(engine, clock[0])
        engine = state.game_engine_state
    assert engine.phase == "demonstrate"
    from dataclasses import replace as dc_replace
    state = rt.sessions["s-rp"]
    state.game_engine_state = dc_replace(state.game_engine_state, phase="playing", demonstration_deadline=None, pattern=(1, 2), answer_index=0, held=())
    state.game_audio_stage = "playing"
    state.active_audio_id = None
    target = state.game_engine_state.pattern[0]
    wrong = 1 if target != 1 else 2

    # Wrong press gives calm GAME_HINT
    clock[0] = 12.0
    dec_wrong = rt.handle(_ev("ButtonPressed", "s-rp", 15, sv=rt.sessions["s-rp"].state_version, button_id=wrong))
    assert any(eff.get("type") == "dialogue_prompt" and eff.get("content_id") == "GAME_HINT" for eff in dec_wrong["effects"])

    # Fresh round completion -> GAME_PRAISE + success wave + preserved demonstration_deadline
    rt.handle(_ev("HandsetLifted", "s-rp2", 1))
    st2 = rt.sessions["s-rp2"]
    st2.mode = "game_menu"
    st2.safety_severity = "none"
    rt._start_game(st2, "repeat_pattern", clock[0])
    st2.game_engine_state = begin_demonstration(st2.game_engine_state, clock[0])
    st2.game_engine_state = dc_replace(st2.game_engine_state, phase="playing", demonstration_deadline=None, pattern=(1, 2), answer_index=0, held=())
    st2.game_audio_stage = "playing"
    st2.active_audio_id = None
    seq_no = 20
    dec_ok = None
    last_press_t = 13.0
    for btn in tuple(rt.sessions["s-rp2"].game_engine_state.pattern):
        last_press_t = 13.0 + seq_no
        clock[0] = last_press_t
        dec_ok = rt.handle(_ev("ButtonPressed", "s-rp2", seq_no, sv=rt.sessions["s-rp2"].state_version, button_id=btn))
        seq_no += 1
    state = rt.sessions["s-rp2"]
    assert dec_ok is not None
    assert any(eff.get("type") == "dialogue_prompt" and eff.get("content_id") == "GAME_PRAISE" for eff in dec_ok["effects"])
    assert any(eff.get("type") == "game_lighting" and eff.get("animation") == "success" for eff in dec_ok["effects"])
    assert state.game_engine_state.phase == "demonstrate"
    assert state.game_engine_state.demonstration_deadline >= last_press_t + 0.35


def test_word_game_opening_praise_and_letters() -> None:
    intro = word_game.introduction("5-7", opening=True)
    assert word_game.OPENING_WORD in intro
    assert "на букву Т" in intro
    assert word_game.next_letter("банан") == "н"
    assert word_game.next_letter("сыр") == "р"
    assert word_game.next_letter("ветвь") == "в"

    turn = word_game.play("тигр", word_game.WordState(), "5-7")
    assert turn.accepted is True
    assert turn.text.startswith(turn.state.used[-1].capitalize() + ". ")
    assert not any(p in turn.text for p in ("Верно!", "Отлично!", "Хорошее слово!", "Получилось!", "Точно!"))
    assert "букву" in turn.text


def test_shtorm_pronunciation_lore_and_letters() -> None:
    lore = _apply_shtorm_pronunciation("Меня собрала команда ARCHIDIGITAL для выставки в Крокус Экспо.")
    assert "Архид+иджитал" in lore
    assert "Кр+окус +Экспо" in lore
    for letter, spoken in [("В", "вэ"), ("Н", "эн"), ("Р", "эр")]:
        out = _apply_shtorm_pronunciation(f"Твоё слово на букву {letter}.")
        assert f"букву {spoken}" in out


def test_voice_normalization_and_diminutive_matching() -> None:
    assert normalize_exhibition_age("Мне четыре") == 4
    assert normalize_exhibition_age("мне 4") == 4
    assert normalize_exhibition_age("мне шесть годиков") == 6
    assert numbered_choice(normalize_spoken_numbers("второй")) == 2
    choice = _fuzzy_catalogue_choice(
        "про белочку",
        "fixed_story_menu",
        (("story_belochka", "Белка и шишка"), ("story_ezhik", "Ёжик в лесу")),
    )
    assert choice == "story_belochka"


def test_system_prompt_lore_and_venue_context() -> None:
    exh = build_system_prompt(profile={"name": "Аня"}, state={"mode": "bear_dialogue"}, venue_context="exhibition")
    assert "Архидиджитал" in exh
    assert "Крокус Экспо" in exh
    assert "Наше Здоровье" in exh
    assert '"venue_context":"exhibition"' in exh

    clin = build_system_prompt(profile={"name": "Аня"}, state={"mode": "bear_dialogue"}, venue_context="clinical")
    assert "Наше Здоровье" in clin
    assert '"venue_context":"clinical"' in clin


def test_operator_venue_context_endpoint_auth_and_toggle(monkeypatch) -> None:
    monkeypatch.setenv("MISHKA_PROFILE", "mock")
    monkeypatch.setenv("MISHKA_ALLOW_NONCANONICAL_PORT", "1")
    monkeypatch.setenv("STAND_ACCESS_TOKEN", "test-expo-token")
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "exhibition")
    settings = Settings.from_env()
    api = create_stand_app(settings)
    with TestClient(api) as client:
        unauth = client.post("/stand/operator/venue-context", json={"venue_context": "clinical"})
        assert unauth.status_code == 401

        auth_headers = {"x-stand-token": "test-expo-token"}
        ok = client.post("/stand/operator/venue-context", json={"venue_context": "clinical"}, headers=auth_headers)
        assert ok.status_code == 200
        assert ok.json()["venue_context"] == "clinical"
        health = client.get("/stand/health", headers=auth_headers).json()
        assert health["venue_context"] == "clinical"

        bad = client.post("/stand/operator/venue-context", json={"venue_context": "unknown"}, headers=auth_headers)
        assert bad.status_code == 422


def test_clinical_complaint_and_urgent_safety_reset() -> None:
    from app.foundation.canonical_services import SafetyClassifier
    clf = SafetyClassifier()
    clock = [10.0]
    rt = CanonicalRuntime(monotonic_now=lambda: clock[0], exhibition_mode=True)
    rt.handle(_ev("HandsetLifted", "s-clin", 1))
    st = rt.sessions["s-clin"]
    st.mode = "bear_dialogue"
    st.safety_severity = "none"
    st.expected_inputs = ["speech", "button_7", "handset_down"]

    # Past-tense procedure complaint -> child_complaint, not safety_stop
    t1 = "Мне сегодня было больно на уколе"
    rt.handle(
        _ev("VoiceIntentReady", "s-clin", 2, sv=st.state_version, intent="free_speech", safety_severity=clf.classify(t1).severity, safety_reason="deterministic", confidence=0.95),
        transient_text=t1,
    )
    assert rt.sessions["s-clin"].non_critical_alert_kind == "child_complaint"
    assert rt.sessions["s-clin"].mode != "safety_stop"

    # Ambiguous pain -> PAIN_CLARIFY
    clock[0] = 11.0
    t2 = "Мне больно"
    dec_amb = rt.handle(
        _ev("VoiceIntentReady", "s-clin", 3, sv=rt.sessions["s-clin"].state_version, intent="free_speech", safety_severity=clf.classify(t2).severity, safety_reason="deterministic", confidence=0.95),
        transient_text=t2,
    )
    assert any(eff.get("content_id") == "PAIN_CLARIFY" for eff in dec_amb["effects"])

    # Urgent safety -> safety_stop + SAFE_STOP, HandsetPlaced -> standby
    clock[0] = 12.0
    t3 = "Помогите мне очень больно сейчас"
    dec_urg = rt.handle(
        _ev("VoiceIntentReady", "s-clin", 4, sv=rt.sessions["s-clin"].state_version, intent="safety", safety_severity="urgent", safety_reason="deterministic", confidence=0.99),
        transient_text=t3,
    )
    assert rt.sessions["s-clin"].mode == "safety_stop"
    assert rt.sessions["s-clin"].support_alert_kind == "urgent_safety"
    assert any(eff.get("preset") == "SAFE_STOP" for eff in dec_urg["effects"])

    clock[0] = 13.0
    rt.handle(_ev("HandsetPlaced", "s-clin", 5, sv=rt.sessions["s-clin"].state_version))
    assert rt.sessions["s-clin"].mode == "idle"
    assert rt.sessions["s-clin"].support_alert_kind is None


def test_negation_and_personal_story_topic_cancel() -> None:
    from app.foundation.canonical_services import classify_intent
    assert classify_intent("не хочу больше играть") == "no"
    assert classify_intent("нет, не надо") == "no"

    clock = [10.0]
    rt = CanonicalRuntime(monotonic_now=lambda: clock[0], exhibition_mode=True)
    rt.handle(_ev("HandsetLifted", "s-story", 1))
    st = rt.sessions["s-story"]
    st.mode = "personal_story_theme"
    st.substate = "individual_story_topic"
    st.safety_severity = "none"
    dec = rt._request_personal_story(st, "custom", custom_topic="ракету")
    assert any(
        eff.get("type") == "dialogue_prompt"
        and eff.get("content_id") == "PERSONAL_STORY_STARTING"
        and "ракету" in eff.get("text", "")
        for eff in dec["effects"]
    )
    assert any(eff.get("pattern") == "story_preparing_wave" for eff in dec["effects"])
    # Hangup cancels; late PersonalStoryReady must not play
    clock[0] = 11.0
    rt.handle(_ev("HandsetPlaced", "s-story", 2, sv=st.state_version))
    late = rt.handle(
        _ev("PersonalStoryReady", "s-story", 3, sv=rt.sessions["s-story"].state_version, story_id="s1"),
        personal_story_authorized=True,
    )
    assert late["reason"] == "personal_story_result_stale"
    assert rt.sessions["s-story"].mode != "personal_story_playing"
