"""End-to-end regressions for P0.1 (name extraction distortion) and P0.6 (authored story topic & identity)."""
from __future__ import annotations

import json
import pytest

from app.foundation.canonical_contract import (
    CanonicalEvent,
    CanonicalRuntime,
    exhibition_name_correction,
    exhibition_name_cue_only,
    exhibition_name_uncertain,
    normalize_exhibition_name,
)
from app.foundation.personal_story import (
    STORY_ID,
    extract_story_self_introduction,
    parse_story_request_with_identity,
    parse_story_topic_request,
    story_messages,
)
from app.foundation import story_creative_context as creative
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech
from test_personal_story_service import engine


@pytest.mark.parametrize(
    "utterance,expected_name,expected_uncertain",
    [
        ("меня зовут Рома", "Рома", False),
        ("меня звать Рома", "Рома", False),
        ("мизут рома", "Рома", True),
        ("мязовут рома", "Рома", True),
        ("мезовут рома", "Рома", True),
        ("мен зовут рома", "Рома", True),
        ("мя зовут рома", "Рома", True),
        ("миня зовут рома", "Рома", True),
        ("меня зут рома", "Рома", True),
        ("миня зут рома", "Рома", True),
        ("Иванов Рома", "Рома", False),
        ("Ромой", "Рома", True),
        ("я с мамой Леной, меня зовут Рома", "Рома", False),
        ("я пришел с мамой Леной, меня зовут Рома", "Рома", False),
        ("меня зовут Саша, нет, точнее Рома", "Рома", False),
        ("меня зовут Саша, ой нет, Рома", "Рома", False),
    ],
)
def test_p01_garbled_and_natural_name_introductions_extract_exact_name_without_mutating_to_roman(
    utterance, expected_name, expected_uncertain
):
    assert normalize_exhibition_name(utterance) == expected_name
    assert exhibition_name_uncertain(utterance) is expected_uncertain
    assert not exhibition_name_cue_only(utterance)


@pytest.mark.parametrize(
    "garbage_utterance",
    [
        "хрфгл Рома",
        "бззквт Саша",
        "сказку про Рому",
        "книжку про Машу",
    ],
)
def test_p01_unknown_asr_prefix_or_prepositional_phrase_never_commits_first_token_as_name(garbage_utterance):
    assert normalize_exhibition_name(garbage_utterance) is None


def test_p01_name_correction_handles_negated_self_contrast():
    corr = exhibition_name_correction("нет, я не Саша, я Рома")
    assert corr is not None and normalize_exhibition_name(corr) == "Рома"
    corr2 = exhibition_name_correction("не Саша, а Рома")
    assert corr2 is not None and normalize_exhibition_name(corr2) == "Рома"


@pytest.mark.asyncio
async def test_p01_garbled_mizut_roma_confirms_roma_and_stores_roma_in_session():
    h = ChildHarness()
    try:
        await h.name()
        await h.complete()
        await speech(h, "recognized_pcm", "мизут рома", 0.85)
        # Must NOT silently commit 'Мизут' or 'Мизут Рома'; asks confirmation for exact 'Рома'.
        assert h.state.display_name is None
        assert h.state.pending_name == "Рома"
        assert h.state.active_audio_id == "NAME_CONFIRMATION"
        await h.complete()
        await speech(h, "recognized_pcm", "Да", 0.95)
        assert h.state.display_name == "Рома"
        assert h.state.dialogue_memory.bounded_turns == [{"kind": "name", "value": "Рома"}]
    finally:
        await h.close()


@pytest.mark.parametrize(
    "utterance,expected_bucket,expected_topic,expected_guest_name",
    [
        ("я хочу сказку про меня, меня зовут Рома", "лес", "меня", "Рома"),
        ("я хочу сказку про меня меня зовут Рома", "лес", "меня", "Рома"),
        ("Я хочу сказку про меня. Меня зовут Рома.", "лес", "меня", "Рома"),
        ("Хочу сказку про ёжика по имени Рома", "лес", "ёжика по имени Рома", None),
        ("Хочу сказку про ёжика, которого зовут Рома", "лес", "ёжика по имени Рома", None),
        ("Меня зовут Рома, а сказку хочу про поезд", "дружелюбные машины", "поезд", "Рома"),
        ("Хочу сказку про меня", "лес", "меня", None),
    ],
)
def test_p06_story_request_with_identity_handles_all_four_canonical_patterns(
    utterance, expected_bucket, expected_topic, expected_guest_name
):
    res_invent = parse_story_request_with_identity(utterance, require_invent=True)
    res_answer = parse_story_request_with_identity(utterance, allow_bare=True, allow_answer=True)
    assert res_invent == (expected_bucket, expected_topic, expected_guest_name)
    assert res_answer == (expected_bucket, expected_topic, expected_guest_name)


def test_p06_framing_boilerplate_never_becomes_story_subject_and_archive_stays_name_free():
    # Even if the subject after 'про' is blocked, framing 'я хочу сказку' must NEVER leak as topic.
    assert parse_story_topic_request("Я хочу сказку про врача", allow_bare=True, allow_answer=True) is None
    assert parse_story_topic_request("Я хочу сказку про Машу", allow_bare=True, allow_answer=True) is None
    assert creative.sanitize_story_hint("я хочу сказку") is None
    assert creative.sanitize_story_hint("хочу сказку") is None
    # Bare personal names remain blocked; fictional hero names never enter archive creative_inputs.
    assert creative.sanitize_story_hint("меня, про Машу") is None
    assert creative.sanitize_story_hint("Маша") is None
    assert creative.sanitize_creative_input("ёжика по имени Рома") is None
    assert creative.story_creative_inputs("ёжика по имени Рома") == {"theme": [], "profile": [], "session": []}
    # Self-intro splitter never misinterprets fictional character naming.
    assert extract_story_self_introduction("Хочу сказку про ёжика по имени Рома") == (
        "Хочу сказку про ёжика по имени Рома",
        None,
    )


@pytest.mark.asyncio
async def test_p06_end_to_end_self_story_with_name_vs_hedgehog_named_roma_vs_train_story(monkeypatch):
    async def no_cat(*a, **kw):
        raise AssertionError("custom story must not render catalogue story")

    monkeypatch.setattr("app.foundation.demo_story_audio.render", no_cat)

    # 1. "я хочу сказку про меня, меня зовут Рома" -> stores guest name Рома, confirms про тебя, plays full story.
    h1 = ChildHarness()
    fix1 = engine("4-5")
    ack1: list[str] = []
    orig_play1 = h1.app._play_typed_audio
    def _cap1(sid, audio, effect, *a, **kw):
        if effect.get("content_id") == "PERSONAL_STORY_STARTING" and effect.get("text"):
            ack1.append(str(effect["text"]))
        return orig_play1(sid, audio, effect, *a, **kw)
    h1.app._play_typed_audio = _cap1
    h1.app.bounded_s2s.llm = fix1.llm
    h1.app.bounded_s2s.tts = fix1.tts
    h1.app.bounded_s2s.voice = fix1.voice
    h1.app.bounded_s2s.response_validator = fix1.response_validator
    try:
        await h1.name()
        await h1.button(1); await h1.release(1)  # skip name
        await h1.button(4); await h1.release(4)  # age 4
        await h1.complete()
        await h1.send("ExhibitionOnboardingComplete")
        await h1.button(3); await h1.release(3)  # personal_story_theme
        await h1.button(6); await h1.release(6)  # individual_story_topic
        await h1.complete()
        res = await speech(h1, "recognized_pcm", "я хочу сказку про меня, меня зовут Рома", 0.90)
        assert res["reason"] == "personal_story_ready"
        assert h1.state.display_name == "Рома"
        assert h1.state.mode == "personal_story_playing" and h1.state.active_story_id == STORY_ID
        assert ack1 == ["Хорошо, Рома, придумаю сказку про тебя."]
        assert not any("я хочу сказку" in t.casefold() for t in ack1)
        brief1 = json.loads(fix1.llm.calls[0][0]["content"].split("Brief: ", 1)[1])
        assert brief1["topic_request"] == "меня"
    finally:
        await h1.close()

    # 2. "Хочу сказку про ёжика по имени Рома" -> does NOT set visitor display_name, keeps hero name in brief.
    h2 = ChildHarness()
    fix2 = engine("4-5")
    ack2: list[str] = []
    orig_play2 = h2.app._play_typed_audio
    def _cap2(sid, audio, effect, *a, **kw):
        if effect.get("content_id") == "PERSONAL_STORY_STARTING" and effect.get("text"):
            ack2.append(str(effect["text"]))
        return orig_play2(sid, audio, effect, *a, **kw)
    h2.app._play_typed_audio = _cap2
    h2.app.bounded_s2s.llm = fix2.llm
    h2.app.bounded_s2s.tts = fix2.tts
    h2.app.bounded_s2s.voice = fix2.voice
    h2.app.bounded_s2s.response_validator = fix2.response_validator
    try:
        await h2.name()
        await h2.button(1); await h2.release(1)
        await h2.button(4); await h2.release(4)
        await h2.complete()
        await h2.send("ExhibitionOnboardingComplete")
        await h2.button(3); await h2.release(3)
        await h2.button(6); await h2.release(6)
        await h2.complete()
        res2 = await speech(h2, "recognized_pcm", "Хочу сказку про ёжика по имени Рома", 0.90)
        assert res2["reason"] == "personal_story_ready"
        assert h2.state.display_name is None
        assert ack2 == ["Хорошо, придумаю сказку про ёжика по имени Рома."]
        sys_msg2 = fix2.llm.calls[0][0]["content"]
        brief2 = json.loads(sys_msg2.split("Brief: ", 1)[1])
        assert brief2["topic_request"] == "ёжика по имени Рома"
        assert "fictional hero a name" in sys_msg2
    finally:
        await h2.close()

    # 3. "Меня зовут Рома, а сказку хочу про поезд" -> sets guest name Рома, hero is train, listener_name=Рома.
    h3 = ChildHarness()
    fix3 = engine("4-5")
    ack3: list[str] = []
    orig_play3 = h3.app._play_typed_audio
    def _cap3(sid, audio, effect, *a, **kw):
        if effect.get("content_id") == "PERSONAL_STORY_STARTING" and effect.get("text"):
            ack3.append(str(effect["text"]))
        return orig_play3(sid, audio, effect, *a, **kw)
    h3.app._play_typed_audio = _cap3
    h3.app.bounded_s2s.llm = fix3.llm
    h3.app.bounded_s2s.tts = fix3.tts
    h3.app.bounded_s2s.voice = fix3.voice
    h3.app.bounded_s2s.response_validator = fix3.response_validator
    try:
        await h3.name()
        await h3.button(1); await h3.release(1)
        await h3.button(4); await h3.release(4)
        await h3.complete()
        await h3.send("ExhibitionOnboardingComplete")
        await h3.button(3); await h3.release(3)
        await h3.button(6); await h3.release(6)
        await h3.complete()
        res3 = await speech(h3, "recognized_pcm", "Меня зовут Рома, а сказку хочу про поезд", 0.90)
        assert res3["reason"] == "personal_story_ready"
        assert h3.state.display_name == "Рома"
        assert ack3 == ["Хорошо, Рома, придумаю сказку про поезд."]
        brief3 = json.loads(fix3.llm.calls[0][0]["content"].split("Brief: ", 1)[1])
        assert brief3["topic_request"] == "поезд"
        assert brief3["profile_hints"]["listener_name"] == "Рома"
    finally:
        await h3.close()


@pytest.mark.parametrize("utterance", [
    "Хочу сказку про кота, где меня зовут Рома",
    "Хочу сказку про кота по имени меня зовут Рома",
    "Хочу сказку про кота со словами меня зовут Рома",
    "Хочу сказку про кота, не меня зовут Рома",
    "Хочу сказку про кота, меня зовут Рома?",
    "Меня зовут Рома? Хочу сказку про кота",
    "Меня зовут Саша, хочу сказку про кота, меня зовут Рома",
])
def test_story_context_is_not_an_independent_visitor_name_declaration(utterance):
    assert extract_story_self_introduction(utterance) == (utterance, None)
    assert parse_story_request_with_identity(utterance, allow_bare=True, allow_answer=True) is None
    assert parse_story_request_with_identity(utterance, require_invent=True) is None
