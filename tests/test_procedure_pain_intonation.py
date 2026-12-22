"""Tests for contextual + prosodic disambiguation of 'укол делать больно'."""
from __future__ import annotations

import numpy as np
import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.clinic_content import PROCEDURE_PAIN_CLARIFY, PROCEDURE_PAIN_QUESTION
from app.foundation.speech_intonation import (
    analyze_speech_intonation,
    classify_procedure_pain_utterance,
)


def _synth_pitch_contour(f0_points: list[float], sample_rate: int = 16000, duration_s: float = 1.2) -> np.ndarray:
    n = int(sample_rate * duration_s)
    t = np.linspace(0.0, duration_s, n, endpoint=False)
    f0 = np.interp(np.linspace(0.0, 1.0, n), np.linspace(0.0, 1.0, len(f0_points)), f0_points)
    phase = 2.0 * np.pi * np.cumsum(f0) / sample_rate
    wave = 0.5 * np.sin(phase) + 0.25 * np.sin(2.0 * phase) + 0.12 * np.sin(3.0 * phase)
    return wave.astype(np.float32)


def test_analyze_speech_intonation_distinguishes_rising_falling_and_flat():
    rising = _synth_pitch_contour([180.0, 185.0, 190.0, 235.0, 260.0])
    ik3_trochaic = _synth_pitch_contour([185.0, 190.0, 185.0, 250.0, 235.0, 170.0])
    falling = _synth_pitch_contour([210.0, 200.0, 185.0, 155.0, 140.0])
    flat = _synth_pitch_contour([190.0, 192.0, 189.0, 191.0, 190.0])

    assert analyze_speech_intonation(rising, 16000).label == "question"
    assert analyze_speech_intonation(ik3_trochaic, 16000).label == "question"
    assert analyze_speech_intonation(falling, 16000).label == "statement"
    assert analyze_speech_intonation(flat, 16000).label == "ambiguous"

    # Young child (ages 1-4) high-F0 rising IK-3 contour (380 Hz -> 520-580 Hz)
    # must not octave-alias below 500 Hz into a falling statement.
    toddler_ik3 = _synth_pitch_contour([375.0, 385.0, 380.0, 520.0, 580.0, 510.0])
    assert analyze_speech_intonation(toddler_ik3, 16000).label == "question"


def test_procedure_pain_ignores_whisper_question_mark_and_uses_intonation_or_context():
    # Identical text with and without Whisper '?' must follow audio intonation, not punctuation.
    assert classify_procedure_pain_utterance("Укол делать больно.", intonation="question") == "question"
    assert classify_procedure_pain_utterance("Укол делать больно?", intonation="statement") == "experience"

    # Without audio intonation and without context, Whisper '?' alone stays ambiguous (never guesses).
    assert classify_procedure_pain_utterance("Укол делать больно?", intonation=None) == "ambiguous"
    assert classify_procedure_pain_utterance("Укол делать больно.", intonation="ambiguous") == "ambiguous"

    # Conversational context resolves when audio intonation is absent.
    assert classify_procedure_pain_utterance("Укол делать больно", support_choice="ask") == "question"
    assert classify_procedure_pain_utterance("Укол делать больно", support_choice="tell") == "experience"

    # Explicit personal experience or general pain disclosures remain experience / None (standard concern).
    assert classify_procedure_pain_utterance("Мне сделали укол, было больно") == "experience"
    assert classify_procedure_pain_utterance("Мне больно") is None
    assert classify_procedure_pain_utterance("У меня болит живот") is None


def test_canonical_runtime_routes_question_experience_and_ambiguous_distinctly():
    for kind, expected_reason, expected_audio in [
        ("question", "procedure_pain_question", "PROCEDURE_PAIN_QUESTION"),
        ("ambiguous", "procedure_pain_ambiguous", "PROCEDURE_PAIN_CLARIFY"),
        ("experience", "concern_dialogue_empathy", "BOUNDED_EMPATHY"),
    ]:
        rt = CanonicalRuntime(exhibition_mode=True)
        sid = f"sess-{kind}"
        rt.handle(CanonicalEvent("HandsetLifted", sid, 1, 0, "uart", {}, "c1", 1.0, 1.0))
        state = rt.sessions[sid]
        state.mode = "bear_dialogue"
        state.safety_severity = "none"
        state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
        res = rt.handle(
            CanonicalEvent(
                "VoiceIntentReady", sid, 2, state.state_version, "uart_audio",
                {
                    "intent": "free_speech",
                    "safety_severity": "concern",
                    "safety_reason": "deterministic",
                    "procedure_pain_kind": kind,
                },
                "c2", 2.0, 2.0,
            ),
            transient_text="укол делать больно",
            personal_welcome_answer_verified=True,
        )
        assert res["reason"] == expected_reason
        if expected_audio == "BOUNDED_EMPATHY":
            assert res["state"]["mode"] == "bear_dialogue"
            assert any(e.get("type") == "bounded_dialogue_turn" for e in res["effects"])
        else:
            spoken = [e for e in res["effects"] if e.get("content_id") == expected_audio]
            assert spoken, f"Expected {expected_audio} in {res['effects']}"
            # Never promise that the injection will be painless.
            txt = spoken[0]["text"].casefold()
            assert "не больно" not in txt and "совсем не больно" not in txt and "безболезн" not in txt
            assert PROCEDURE_PAIN_QUESTION in spoken[0]["text"] or PROCEDURE_PAIN_CLARIFY in spoken[0]["text"]
