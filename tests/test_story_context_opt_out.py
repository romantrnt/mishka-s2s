"""No durable or live child data; verify the actual story prompt boundary."""
import json

import pytest

from test_contextual_story_generation import _make_verified_app


async def press(send, digit):
    await send("ButtonPressed", {"button_id": digit})
    return await send("ButtonReleased", {"button_id": digit})


async def home(send):
    await send("HandsetLifted")
    await press(send, 1)
    await press(send, 7)


def brief(messages):
    return json.loads(messages[0]["content"].split("Brief: ", 1)[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("privacy,again", [
    ("Не запоминай это", "Я люблю красные ракеты"),
    ("Мишка не сохраняй мои интересы", "Мне нравятся красные ракеты"),
    ("Не запоминай это, Мишка!", "Расскажи про красные ракеты"),
    ("Не хочу про ракеты", "Я люблю красные ракеты"),
    ("Теперь не надо про ракеты", "Мне нравятся красные ракеты"),
])
async def test_both_namespaced_memory_and_real_story_prompt_follow_the_same_choice(privacy, again):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        app.bounded_s2s.llm.generate = None
        await send("SpeechReceived", {}, "Я люблю красные ракеты")
        state = app.canonical_runtime.sessions["story-ctx"]
        assert "красные ракеты" in state.dialogue_memory.story_context_notes
        await send("SpeechReceived", {}, privacy)
        await send("SpeechReceived", {}, again)
        assert "красные ракеты" not in state.dialogue_memory.story_context_notes
        await press(send, 3)
        result = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert result["reason"] == "personal_story_ready"
        actual = brief(captured[-1])
        assert "белую сову" in json.dumps(actual, ensure_ascii=False)
        assert "ракет" not in json.dumps(actual, ensure_ascii=False)
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_user_can_choose_the_topic_now_without_reenabling_implicit_collection():
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        await send("SpeechReceived", {}, "Я люблю красные ракеты")
        await send("SpeechReceived", {}, "Не запоминай это")
        await press(send, 3)
        result = await send("SpeechReceived", {}, "Придумай сказку про красную ракету")
        assert result["reason"] == "personal_story_ready"
        actual = brief(captured[-1])
        assert "красную ракету" in json.dumps(actual, ensure_ascii=False)
        assert not actual.get("session_context")
        assert not app.canonical_runtime.sessions["story-ctx"].dialogue_memory.story_context_notes
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_a_new_visit_does_not_inherit_opt_out_or_data():
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        await send("SpeechReceived", {}, "Я люблю красные ракеты")
        await send("SpeechReceived", {}, "Не запоминай это")
        await send("SessionReset")
        app.canonical_runtime.reset("story-ctx")
        await home(send)
        await send("SpeechReceived", {}, "Мне нравятся рыжие коты")
        state = app.canonical_runtime.sessions["story-ctx"]
        assert "рыжие коты" in state.dialogue_memory.story_context_notes
        assert "красные ракеты" not in state.dialogue_memory.story_context_notes
        await press(send, 3)
        result = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert result["reason"] == "personal_story_ready"
        assert "рыжие коты" in json.dumps(brief(captured[-1]), ensure_ascii=False)
        assert "красные ракеты" not in json.dumps(brief(captured[-1]), ensure_ascii=False)
    finally:
        await app.shutdown_identity()



@pytest.mark.parametrize("text", [
    'Не запоминай это, попросил герой.',
    'Мама сказала: не запоминай это.',
    'В сказке герой говорит «не запоминай это»',
    'Что значит фраза не запоминай это?',
    'Мишка, не запоминай это в сказке сказали',
    'Если я скажу не запоминай это',
    'Я не хочу про врача',
])
def test_report_or_unrelated_request_cannot_change_collection(text):
    from app.foundation.canonical_contract import DialogueMemory
    from app.foundation.story_creative_context import apply_creative_context_choice

    memory = DialogueMemory(story_context_notes=["красные ракеты", "добрая сова"])
    assert not apply_creative_context_choice(memory, text)
    assert memory.story_context_notes == ["красные ракеты", "добрая сова"]
    assert not memory.creative_context_opt_out and not memory.declined_motif_keys


def test_decline_removes_only_the_bounded_motif_and_keeps_public_projection_clean():
    from app.foundation.canonical_contract import CanonicalState
    from app.foundation.story_creative_context import apply_creative_context_choice, record_story_context_hint

    state = CanonicalState("synthetic")
    memory = state.dialogue_memory
    memory.story_context_notes[:] = ["красные ракеты", "добрая сова"]
    memory.named_interest = ((1, None), "красную ракету")
    assert apply_creative_context_choice(memory, "Мишка не хочу про ракету")
    assert memory.story_context_notes == ["добрая сова"]
    assert memory.named_interest is None
    assert record_story_context_hint(state, "Мне нравятся красные ракеты") is None
    assert record_story_context_hint(state, "Я люблю добрую сову")
    projection = json.dumps(state.snapshot(), ensure_ascii=False)
    assert all(word not in projection for word in ("ракет", "добрая сова", "declined_motif_keys", "creative_context_opt_out"))


def test_only_a_new_visit_resets_the_ram_guard_even_after_the_dialogue_cache_expires():
    from app.foundation.canonical_contract import CanonicalState
    from app.foundation.story_creative_context import apply_creative_context_choice, record_story_context_hint

    state = CanonicalState("synthetic")
    memory = state.dialogue_memory
    assert apply_creative_context_choice(memory, "Не запоминай это")
    memory.clear()
    assert memory.creative_context_opt_out
    assert record_story_context_hint(state, "Я люблю лес") is None
    memory.clear(new_visit=True)
    assert record_story_context_hint(state, "Я люблю лес") == "лес"


@pytest.mark.asyncio
@pytest.mark.parametrize("privacy,admit", [
    (None, True),
    ("Не запоминай это", False),
    ("Теперь не хочу про ракеты", False),
])
async def test_story_archive_admission_remains_off_for_a_withdrawn_visit(monkeypatch, privacy, admit):
    import app.foundation.story_archive as archive

    calls = []
    monkeypatch.setattr(archive, "enqueue_created_story", lambda *a, **kw: calls.append(kw))
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        await send("SpeechReceived", {}, "Я люблю красные ракеты")
        if privacy:
            await send("SpeechReceived", {}, privacy)
        await press(send, 3)
        result = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert result["reason"] == "personal_story_ready"
        assert bool(calls) == admit
        assert bool(captured)
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("speech,old_motif", [
    ("Не хочу про космос", "космос"),
    ("Не хочу про ракеты", "красные ракеты"),
])
async def test_declined_motif_cannot_be_reintroduced_by_an_authorized_card_bucket(speech, old_motif):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        state = app.canonical_runtime.sessions["story-ctx"]
        # Fixed synthetic profile projection; no real card, name or credentials.
        state.interests[:] = ["space", "forest"]
        await send("SpeechReceived", {}, "Я люблю " + old_motif)
        assert state.dialogue_memory.story_context_notes == [old_motif]
        await send("SpeechReceived", {}, speech)
        assert not state.dialogue_memory.story_context_notes
        await press(send, 3)
        reply = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert reply["reason"] == "personal_story_ready"
        actual = brief(captured[-1])
        assert actual.get("profile_hints", {}).get("interests") == ["forest"]
        assert old_motif not in repr(actual.get("session_context", ()))
        assert state.interests == ["space", "forest"], "Never mutate the card or visitor identity"
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary,persists", [
    ("session_expired", True),
    ("authorization_clock", True),
    ("scan_started", False),
])
async def test_only_a_new_visitor_boundary_clears_opt_out_when_the_public_menu_stays_open(boundary, persists):
    from test_public_story_identity_expiry import Harness
    from app.foundation.story_creative_context import apply_creative_context_choice, record_story_context_hint

    h = await Harness().start()
    try:
        # Reuse the real Max boundary and current physical ownership, simulating
        # the public root menu instead of waiting on recorded story playback.
        h.state.mode = "root_menu"
        h.state.active_story_id = h.state.active_audio_id = h.state.playback_lease = None
        h.app._invalidate_audio_lease(h.sid)
        assert apply_creative_context_choice(h.state.dialogue_memory, "Не запоминай это")
        assert h.state.handset == "up" and h.state.profile_ref is not None
        if boundary == "authorization_clock":
            h.clock[0] = h.state.identity_expires_monotonic
            replies = await h.app.expire_identity_leases()
            assert replies and replies[-1]["reason"] == "public_menu_identity_expired"
        else:
            result = await h.expire(boundary)
            assert result["reason"] == "public_menu_identity_expired"
        assert h.state.handset == "up" and h.state.mode == "root_menu"
        h.assert_private_clear()
        assert h.state.dialogue_memory.creative_context_opt_out == persists
        assert (record_story_context_hint(h.state, "Я люблю лес") is None) == persists
        await h.send("HandsetPlaced")
        await h.send("HandsetLifted")
        fresh = h.app.canonical_runtime.sessions[h.sid]
        assert not fresh.dialogue_memory.creative_context_opt_out and not fresh.dialogue_memory.story_context_notes
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_native_current_opt_out_preserves_immediate_topic_and_urgent_help_priority():
    from clinical_menu_guide_helpers import say, scene
    from app.foundation.operator_monitor import OperatorMonitor

    async with scene("ready") as (h, stand):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        await say(h, stand, "Я люблю красные ракеты")
        assert h.state.dialogue_memory.story_context_notes == ["красные ракеты"]
        await say(h, stand, "Не запоминай это", confidence=.12)
        assert h.state.dialogue_memory.story_context_notes == ["красные ракеты"]
        assert not h.state.dialogue_memory.creative_context_opt_out
        await say(h, stand, "Не запоминай это")
        assert h.state.dialogue_memory.creative_context_opt_out
        assert not h.state.dialogue_memory.story_context_notes
        # The first-topic prompt is a current spoken answer, not an interest.
        assert (await say(h, stand, "Давай поговорим про сквиш"))["updates"] == ["voice_open_activity"]
        assert h.state.mode == "bear_dialogue"
        assert "Сквиш" in h.render.texts[-1]
        assert not h.state.dialogue_memory.named_interest
        assert not h.state.dialogue_memory.story_context_notes
        await say(h, stand, "Мне трудно дышать")
        assert h.state.mode == "safety_stop" and monitor.snapshot()["alert"]["kind"] == "urgent_safety"



def test_card_privacy_vocabulary_does_not_change_the_story_or_help_grammar():
    from app.foundation.canonical_contract import DialogueMemory
    from app.foundation.canonical_services import classify_intent
    from app.foundation.story_creative_context import (
        apply_creative_context_choice, creative_motif_allowed, extract_story_context_hint,
        sanitize_creative_input, sanitize_story_hint, story_profile_hints_for_visit,
    )
    from app.foundation.word_game import OBJECTS

    # The card-only alias can be declined but is not a retained creative noun.
    # An explicit, ephemeral story request is a separate open-subject contract.
    assert sanitize_creative_input("машина") is None
    assert extract_story_context_hint("Я люблю машину") is None
    assert sanitize_story_hint("машина") == "машина"
    assert sanitize_creative_input("Маша") is None and sanitize_story_hint("Маша") is None
    assert classify_intent("Мне нужна помощь", mode="personal_story_theme") == "help_request"
    m = DialogueMemory()
    assert apply_creative_context_choice(m, "Не хочу про машину")
    assert story_profile_hints_for_visit({"interests": ["cars", "forest"]}, m)["interests"] == ["forest"]

    # Automobile was added independently to the public word-game vocabulary.
    # Keep the original refusal check, now with actual retained-motif removal.
    assert "автомобиль" in OBJECTS
    assert sanitize_creative_input("автомобиль") == "автомобиль"
    m = DialogueMemory()
    m.story_context_notes[:] = ["автомобиль", "лес"]
    assert apply_creative_context_choice(m, "Не хочу про автомобиль")
    assert m.story_context_notes == ["лес"]
    assert not creative_motif_allowed(m, "автомобиль")
    assert story_profile_hints_for_visit({"interests": ["cars", "forest"]}, m)["interests"] == ["forest"]


@pytest.mark.parametrize('decline', [
    'Не хочу про автомобиль', 'Не хочу про машину', 'Не хочу про машинку',
])
def test_car_alias_opt_out_is_symmetric_without_broadening_other_declines(decline):
    from app.foundation.canonical_contract import CanonicalState
    from app.foundation.story_creative_context import (
        apply_creative_context_choice, creative_motif_allowed, eligible_story_motifs,
        record_story_context_hint, sanitize_creative_input, story_profile_hints_for_visit,
        story_prompt_context,
    )
    state = CanonicalState('synthetic-car-opt-out')
    memory = state.dialogue_memory
    memory.story_context_notes[:] = ['автомобиль', 'лес', 'поезд', 'кот', 'сова']
    memory.named_interest = ((1, None), 'машинки')
    assert apply_creative_context_choice(memory, 'Не хочу про кота')
    assert apply_creative_context_choice(memory, decline)
    assert memory.story_context_notes == ['лес', 'поезд', 'сова']
    assert memory.named_interest is None
    for synonym in ('автомобиль', 'автомобили', 'машина', 'машинку', 'машинки'):
        assert not creative_motif_allowed(memory, synonym)
    assert record_story_context_hint(state, 'Я люблю автомобиль') is None
    assert record_story_context_hint(state, 'Я люблю лес') == 'лес'
    assert sanitize_creative_input('машина') is None
    assert sanitize_creative_input('машинка') is None
    assert not memory.creative_context_opt_out
    assert len(memory.declined_motif_keys) == 2  # cat plus one car equivalence
    for extra in ('Не хочу про автомобиль', 'Не хочу про машину', 'Не хочу про машинку'):
        assert apply_creative_context_choice(memory, extra)
        assert len(memory.declined_motif_keys) == 2
    hints = story_profile_hints_for_visit({'interests': ['cars', 'forest', 'space']}, memory)
    assert hints['interests'] == ['forest', 'space']
    # A new explicit story topic may still be chosen now, not restored as a
    # retained detail. Non-car topics and the separate visit are unchanged.
    prompt = story_prompt_context('машину', eligible_story_motifs(memory), hints)
    assert prompt['topic_request'] == 'машину'
    assert prompt['session_context'] == ['лес', 'поезд', 'сова']
    projection = json.dumps(state.snapshot(), ensure_ascii=False)
    assert all(value not in projection for value in (
        'автомобиль', 'машинки', 'Не хочу про', 'declined_motif_keys', 'creative_context_opt_out'))
    fresh = CanonicalState('synthetic-car-fresh-visit')
    assert record_story_context_hint(fresh, 'Я люблю автомобиль') == 'автомобиль'
    assert not fresh.dialogue_memory.declined_motif_keys


@pytest.mark.asyncio
@pytest.mark.parametrize('decline', ['Не хочу про машину', 'Не хочу про машинку', 'Не хочу про автомобиль'])
async def test_real_story_model_brief_never_receives_declined_car_synonym(decline):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await home(send)
        await send('SpeechReceived', {}, 'Я люблю автомобиль')
        await send('SpeechReceived', {}, 'Мне нравятся рыжие коты')
        state = app.canonical_runtime.sessions['story-ctx']
        assert state.dialogue_memory.story_context_notes == ['автомобиль', 'рыжие коты']
        await send('SpeechReceived', {}, decline)
        await send('SpeechReceived', {}, 'Мне нравятся автомобили')
        assert state.dialogue_memory.story_context_notes == ['рыжие коты']
        await press(send, 3)
        result = await send('SpeechReceived', {}, 'Придумай сказку про белую сову')
        assert result['reason'] == 'personal_story_ready'
        actual = brief(captured[-1])
        assert actual['topic_request'] == 'белую сову'
        assert 'рыжие коты' in actual['session_context']
        serialized = json.dumps(actual, ensure_ascii=False).casefold()
        assert all(word not in serialized for word in ('автомобил', 'машин', 'не хочу про'))
        assert not state.dialogue_memory.creative_context_opt_out
    finally:
        await app.shutdown_identity()
