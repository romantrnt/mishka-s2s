"""Tests for 3-way split (ordinary complaint / ambiguous pain / urgent lock) and deduplicated operator alerts."""
from __future__ import annotations

from pathlib import Path

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.canonical_services import SafetyClassifier, classify_intent


def _new_dialogue_runtime(sid: str = "s1") -> CanonicalRuntime:
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", sid, 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions[sid]
    st.mode = "bear_dialogue"
    st.safety_severity = "none"
    st.expected_inputs = ["speech", "button_7", "handset_down"]
    return rt


def test_ordinary_complaints_stay_in_bear_dialogue_with_deduped_non_critical_alert():
    clf = SafetyClassifier()
    for text in [
        "Мишка, мне так больно было сегодня на уколе",
        "Мне было страшно",
        "Я там плакал",
    ]:
        assert clf.classify(text).severity == "concern"

    rt = _new_dialogue_runtime("s-complaint")
    st = rt.sessions["s-complaint"]

    # First complaint -> stays in bear_dialogue, NO 5/7 menu, NO CONCERN preset, NO PHRASE_071, seq=1
    d1 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-complaint", 2, st.state_version, "uart_audio", {
        "intent": "free_speech", "safety_severity": "concern", "safety_reason": "deterministic",
    }, "c2", 2.0, 2.0), transient_text="Мишка, мне так больно было сегодня на уколе", personal_welcome_answer_verified=True)
    assert d1["state"]["mode"] == "bear_dialogue"
    assert "button_5" not in d1["state"]["expected_inputs"]
    assert not any(e.get("phrase_id") == "PHRASE_071" for e in d1["effects"])
    assert not any(e.get("preset") == "CONCERN" for e in d1["effects"])
    assert any(e.get("type") == "bounded_dialogue_turn" for e in d1["effects"])
    assert d1["state"]["non_critical_alert_kind"] == "child_complaint"
    assert d1["state"]["non_critical_alert_seq"] == 1

    # Repeated complaint in same episode -> stays in bear_dialogue and DOES NOT increment seq (deduped)
    d2 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-complaint", 3, st.state_version, "uart_audio", {
        "intent": "free_speech", "safety_severity": "concern", "safety_reason": "deterministic",
    }, "c3", 3.0, 3.0), transient_text="Мне было страшно", personal_welcome_answer_verified=True)
    assert d2["state"]["mode"] == "bear_dialogue"
    assert d2["state"]["non_critical_alert_seq"] == 1

    # Operator monitor sees deduped non-critical alert without conflating with urgent lock or claiming human saw it
    from app.foundation.operator_monitor import OperatorMonitor
    mon = OperatorMonitor()
    mon.state(d1["state"])
    mon.state(d2["state"])
    snap = mon.snapshot()
    assert snap["alert"] is None
    assert snap["non_critical_alert"] is not None
    assert snap["non_critical_alert"]["kind"] == "child_complaint"
    assert snap["non_critical_alert"]["seq"] == 1
    assert snap["non_critical_alert"]["adult_acknowledged"] is False
    assert snap["non_critical_alert"]["delivery_confirmed"] is False
    notices = [it for it in snap["items"] if it["kind"] == "support_notice"]
    assert len(notices) == 1

    # Console UI renders non_critical support alerts distinctly from urgent lock
    console_js = Path("app/foundation/console/console.js").read_text(encoding="utf-8")
    assert "support?.level === 'non_critical'" in console_js
    assert "child_complaint" in console_js

    # Next turn: child can leave bear_dialogue to root_menu and open stories normally!
    d3 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-complaint", 4, st.state_version, "uart_audio", {
        "intent": classify_intent("В главное меню", mode=st.mode), "safety_severity": "none", "safety_reason": "deterministic",
    }, "c4", 4.0, 4.0), transient_text="В главное меню", personal_welcome_answer_verified=True)
    assert d3["state"]["mode"] == "root_menu"
    d4 = rt.handle(CanonicalEvent("VoiceIntentReady", "s-complaint", 5, st.state_version, "uart_audio", {
        "intent": classify_intent("Хочу сказку", mode=st.mode), "safety_severity": "none", "safety_reason": "deterministic",
    }, "c5", 5.0, 5.0), transient_text="Хочу сказку", personal_welcome_answer_verified=True)
    assert d4["state"]["mode"] == "fixed_story_menu"


def test_ambiguous_bare_pain_asks_one_short_question_without_blocking():
    rt = _new_dialogue_runtime("s-ambig")
    st = rt.sessions["s-ambig"]
    dec = rt.handle(CanonicalEvent("VoiceIntentReady", "s-ambig", 2, st.state_version, "uart_audio", {
        "intent": "free_speech", "safety_severity": "concern", "safety_reason": "deterministic",
    }, "c2", 2.0, 2.0), transient_text="Мне больно", personal_welcome_answer_verified=True)
    assert dec["state"]["mode"] == "bear_dialogue"
    assert dec["reason"] == "ambiguous_pain_clarify"
    assert "button_5" not in dec["state"]["expected_inputs"]
    prompts = [e for e in dec["effects"] if e.get("content_id") == "PAIN_CLARIFY"]
    assert len(prompts) == 1
    assert "сейчас больно" in prompts[0]["text"]


def test_tense_negation_single_words_and_urgent_lock_separation():
    clf = SafetyClassifier()
    # Single words never auto-trigger urgent lock
    for w in ["укол", "больно", "страшно", "врач"]:
        assert clf.classify(w).severity != "urgent"
    # Negation with 'уже' is not distress
    assert clf.classify("мне уже не больно").severity == "none"

    # Explicit urgent request -> hard safety_stop lock with immediate urgent operator alert
    rt = _new_dialogue_runtime("s-urgent")
    st = rt.sessions["s-urgent"]
    intent = classify_intent("мне сейчас нужна помощь, позови взрослого", mode=st.mode)
    assert intent == "help_request"
    dec = rt.handle(CanonicalEvent("VoiceIntentReady", "s-urgent", 2, st.state_version, "uart_audio", {
        "intent": intent, "safety_severity": "none", "safety_reason": "deterministic",
    }, "c2", 2.0, 2.0), transient_text="мне сейчас нужна помощь, позови взрослого", personal_welcome_answer_verified=True)
    assert dec["state"]["mode"] == "safety_stop"
    assert dec["state"]["support_alert_kind"] == "help_requested"
    assert dec["state"]["expected_inputs"] == ["handset_down", "reset"]
    assert any(e.get("preset") == "SAFE_STOP" for e in dec["effects"])
    assert any(e.get("phrase_id") == "PHRASE_091" for e in dec["effects"])

    # Normal button press in safety_stop is blocked
    btn = rt.handle(CanonicalEvent("ButtonPressed", "s-urgent", 3, st.state_version, "uart", {"button_id": 2}, "c3", 3.0, 3.0))
    assert btn["state"]["mode"] == "safety_stop"
    # Handset down resets safety_stop
    down = rt.handle(CanonicalEvent("HandsetPlaced", "s-urgent", 4, st.state_version, "uart", {}, "c4", 4.0, 4.0))
    assert down["state"]["mode"] != "safety_stop"
