"""Regression tests for live stand 13:57:29-37 age voice capture & journal separation."""
import asyncio
from dataclasses import replace

import pytest

from app.foundation.canonical_contract import (
    exhibition_age_clarification_kind,
    normalize_exhibition_age,
)
from app.foundation.s2s import STTResult
from test_age_retry_capture_continuity import age_capture, finish_age
from test_child_button_access import ChildHarness
from test_game_prompt_capture_continuity import complete, completions
from test_headless_capture_discontinuity import frames
from test_onboarding_voice_slots import age_entry, speech


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Шесть лет.", 6),
        ("шесть лет", 6),
        ("шесть лет мне", 6),
        ("мне шесть годиков", 6),
        ("мне 6", 6),
        ("6 лет мне", 6),
        ("шесть с половиной лет мне", 6.5),
    ],
)
def test_natural_age_forms_parse_unambiguously(text, expected):
    assert normalize_exhibition_age(text) == expected
    assert exhibition_age_clarification_kind(text) is None


@pytest.mark.parametrize(
    ("text", "expected_kind"),
    [
        ("Не 6 лет.", "negation"),
        ("мне не 6", "negation"),
        ("нет, не шесть", "negation"),
        ("5 или 6", "conflict"),
        ("мне пять или шесть лет", "conflict"),
        ("5-6", "conflict"),
    ],
)
def test_negation_and_conflicting_ages_require_clarification(text, expected_kind):
    assert normalize_exhibition_age(text) is None
    assert exhibition_age_clarification_kind(text) == expected_kind


@pytest.mark.asyncio
async def test_1357_frames_during_retry_audio_survive_completion_and_select_age():
    """Recognized speech at confidence .558 during retry playback can select reversed spoken age."""
    async with age_capture("непонятно", "шесть лет мне", held=(0,)) as (
        h,
        stand,
        recognized,
        results,
        entered,
        release,
    ):
        await frames(stand, 0.25, 12)
        await frames(stand, 0.0, 18)
        await asyncio.wait_for(entered[0].wait(), 2)
        release[0].set()
        await completions(h)
        assert h.state.active_audio_id == "PHRASE_075"

        # Frames arrive WHILE PHRASE_075 is still playing (state_version = V0 + 1).
        await frames(stand, 0.0078125, 4)
        await complete(h, stand)
        await finish_age(h, stand)

        assert results == ["exhibition_age_unrecognized", "exhibition_age_selected"]
        assert h.state.age_years == 6
        assert len(recognized) == 2


@pytest.mark.asyncio
async def test_negation_then_conflict_then_natural_answer_and_button_fallback():
    h = ChildHarness()
    try:
        await age_entry(h)
        r1 = await speech(h, "recognized_pcm", "Не 6 лет.")
        assert r1["reason"] == "exhibition_age_clarification_started"
        assert h.state.active_audio_id == "AGE_CLARIFY"
        await h.complete()
        assert "speech" in h.state.expected_inputs

        r2 = await speech(h, "recognized_pcm", "5 или 6")
        assert r2["reason"] == "exhibition_age_clarification_started"
        assert h.state.active_audio_id == "AGE_CLARIFY"
        await h.complete()
        assert "speech" in h.state.expected_inputs

        r3 = await speech(h, "recognized_pcm", "шесть лет мне")
        assert r3["reason"] == "exhibition_age_selected"
        assert h.state.age_years == 6
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_button_fallback_remains_active_after_voice_errors():
    h = ChildHarness()
    try:
        await age_entry(h)
        await speech(h, "recognized_pcm", "Не 6 лет.")
        await h.complete()
        r_btn = await h.button(6)
        assert r_btn["reason"] == "exhibition_age_selected"
        assert h.state.age_years == 6
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_journal_separates_asr_rejected_and_selected_events(tmp_path):
    h = ChildHarness()
    h.app._init_session_journal(
        replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path))
    )
    try:
        await age_entry(h)
        h.app._journal_asr(h.sid, type("R", (), {"stt": STTResult("Не 6 лет.", 0.50, 10.0, False), "turn": None})())
        await speech(h, "recognized_pcm", "Не 6 лет.")
        await h.complete()

        h.app._journal_asr(h.sid, type("R", (), {"stt": STTResult("шесть лет мне", 0.55, 10.0, False), "turn": None})())
        await speech(h, "recognized_pcm", "шесть лет мне")
        await asyncio.gather(*(asyncio.shield(t) for t in tuple(h.app._journal_jobs)))

        events = h.app._journal_snapshot(h.sid)["events"]
        labels = [e.get("label", "") for e in events]
        assert any(lbl.startswith("ASR выдал текст") for lbl in labels)
        assert any(lbl.startswith("Команда не принята:") for lbl in labels)
        assert any(lbl == "Возраст выбран" for lbl in labels)
    finally:
        await h.close()
