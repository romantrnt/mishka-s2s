"""Name semantics through actual APP/VAD; transcripts and playback are synthetic."""
import json

import pytest

from app.foundation.name_understanding import name_question, reversed_name_declaration
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech


@pytest.mark.parametrize("text", ["Мишка как меня зовут", "Мишка, как меня зовут?", "Как меня зовут",
    "Меня как зовут", "Здоровяк ты помнишь моё имя", "Ты знаешь как меня зовут?", "Напомни мне моё имя",
    "Привет Мишка как меня зовут", "Пожалуйста скажи как меня зовут",
    "Мишка. Как меня зовут?", "Здоровяк…Как меня зовут?", "Мишка!?.. . Как меня зовут?"])
def test_name_question_is_not_an_introduction_with_or_without_asr_punctuation(text):
    from app.foundation.canonical_contract import normalize_exhibition_name
    assert name_question(text)
    assert normalize_exhibition_name(text) is None


@pytest.mark.parametrize("text", ["Меня Мишкой зовут", "Меня зовут Мишка", "Я Мишка", "Мишка",
    "Мама сказала «как меня зовут»", "Мишка расскажи как зовут кота", "Не говори как меня зовут",
    "Мама сказала: Мишка. Как меня зовут?", "«Мишка. Как меня зовут?»", "Мишка. Не говори как меня зовут"])
def test_declaration_quoted_report_or_other_question_does_not_request_the_current_name(text):
    assert not name_question(text)


@pytest.mark.parametrize("text,name,uncertain", [("Меня Мишкой зовут", "Мишка", True),
    ("Меня Сашей зовут", "Саша", False), ("Меня Романом зовут", "Роман", False),
    ("Меня Вэллой зовут", "Вэллой", True)])
def test_reversed_naming_cue_uses_known_inflection_and_never_commits_a_predicted_name(text, name, uncertain):
    from app.foundation.canonical_contract import normalize_exhibition_name, exhibition_name_uncertain
    assert reversed_name_declaration(text) == (name, uncertain)
    assert normalize_exhibition_name(text) == name
    assert exhibition_name_uncertain(text) is uncertain


@pytest.mark.parametrize("broken", [False, True])
def test_optional_morphology_absent_preserves_the_literal_only_for_confirmation(monkeypatch, broken):
    from app.foundation import word_game
    def missing():
        if broken:
            raise ImportError("synthetic optional dictionary absent")
        return None
    monkeypatch.setattr(word_game, "_morphology", missing)
    assert reversed_name_declaration("Меня Мишкой зовут") == ("Мишкой", True)
    assert reversed_name_declaration("Меня Вэллой зовут") == ("Вэллой", True)


def test_bare_assistant_name_is_ambiguous_but_never_blacklisted_as_a_possible_child_name():
    from app.foundation.canonical_contract import normalize_exhibition_name, exhibition_name_uncertain
    assert normalize_exhibition_name("Мишка") == "Мишка"
    assert exhibition_name_uncertain("Мишка")
    assert normalize_exhibition_name("Привет Мишка") is None
    assert normalize_exhibition_name("Я Мишка") == "Мишка"


@pytest.mark.asyncio
@pytest.mark.parametrize("route,text", [("typed", "Мишка как меня зовут"),
                                      ("recognized_pcm", "Мишка. Как меня зовут?")])
async def test_name_question_during_actual_name_capture_cannot_write_a_name_or_skip_onboarding(route, text):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, route, text)
        assert h.state.mode == "exhibition_name_capture" and h.state.active_audio_id == "NAME_ANSWER"
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and not h.state.dialogue_memory.bounded_turns
        assert h.state.profile_ref is None and not h.state.identity_capabilities
        await h.complete()
        assert h.state.mode == "exhibition_name_capture" and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("text,candidate", [("Меня Мишкой зовут", "Мишка"), ("Мишка", "Мишка"),
                                          ("Меня Вэллой зовут", "Вэллой")])
async def test_ambiguous_declared_name_stays_private_until_owned_confirmation_and_is_not_authorization(text, candidate):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", text)
        assert h.state.pending_name == candidate and h.state.display_name is None
        assert h.state.active_audio_id == "NAME_CONFIRMATION" and not h.state.dialogue_memory.bounded_turns
        assert candidate not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        assert h.app._canonical_audio_context(h.sid).profile.display_name is None
        await h.complete()
        await speech(h, "recognized_pcm", "Да")
        assert h.state.display_name == candidate and h.state.onboarding_name_collected
        assert h.state.profile_ref is None and not h.state.identity_capabilities
        assert h.state.dialogue_memory.bounded_turns == [{"kind": "name", "value": candidate}]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Да, верно.", "Да,верно", "Да верно"])
async def test_actual_pcm_comma_confirmation_commits_guest_name_and_answers_the_next_name_question(answer):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", "Меня Мишкой зовут")
        assert h.state.pending_name == "Мишка" and h.state.active_audio_id == "NAME_CONFIRMATION"
        await h.complete()
        assert h.state.name_confirmation_ready
        result = await speech(h, "recognized_pcm", answer)
        assert result["reason"] == "exhibition_age_question_started"
        assert h.state.display_name == "Мишка" and h.state.pending_name is None
        assert h.state.onboarding_name_collected and h.state.profile_ref is None and not h.state.identity_capabilities
        await h.complete()
        await speech(h, "recognized_pcm", "Мишка. Как меня зовут?")
        assert h.state.active_audio_id == "NAME_ANSWER" and h.render.texts[-1] == "Тебя зовут Мишка."
        assert h.state.profile_ref is None and not h.state.identity_capabilities
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["да,но нет", "да нет", "«Да, верно»", "«Верно»"])
async def test_negated_or_quoted_confirmation_cannot_commit_the_pending_name(answer):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", "Меня Мишкой зовут"); await h.complete()
        await speech(h, "recognized_pcm", answer)
        assert h.state.display_name is None and not h.state.onboarding_name_collected
        assert not h.state.dialogue_memory.bounded_turns
        if answer.startswith("«"):
            assert h.state.mode == "exhibition_name_capture" and h.state.pending_name == "Мишка"
            assert h.state.name_confirmation_ready
            assert {"speech", "button_1", "button_5", "button_7"} <= set(h.state.expected_inputs)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_actual_silent_hold_six_then_lift_answers_unknown_name_without_collecting_one():
    h = ChildHarness()
    try:
        await h.button(6)
        h.clock[0] += 5.1
        await h.app.flush_silent_hold_timers()
        await h.release(6)
        assert h.state.mode == "menu_ready" and h.state.handset == "down"
        await h.send("HandsetLifted")
        await speech(h, "recognized_pcm", "Мишка как меня зовут")
        assert h.state.mode == "menu_ready" and h.state.active_audio_id == "NAME_ANSWER"
        assert h.state.display_name is None and h.state.pending_name is None
        assert h.state.profile_ref is None and not h.state.identity_capabilities
        assert not h.state.dialogue_memory.bounded_turns
        await h.complete()
        assert h.state.mode == "menu_ready" and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_known_current_visit_name_is_answered_privately_without_granting_authorization():
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", "Меня зовут Рома")
        await h.complete()
        assert h.state.mode == "exhibition_age_selection"
        before = list(h.state.dialogue_memory.bounded_turns)
        await speech(h, "recognized_pcm", "Мишка как меня зовут")
        assert h.state.active_audio_id == "NAME_ANSWER" and "Рома" in h.render.texts[-1]
        assert "Рома" not in json.dumps(h.app.last_canonical_effects, ensure_ascii=False)
        assert "Рома" not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        assert h.state.profile_ref is None and not h.state.identity_capabilities
        assert h.state.dialogue_memory.bounded_turns == before
        await h.complete()
        assert h.state.mode == "exhibition_age_selection" and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_name_question_does_not_confirm_a_pending_guess_and_old_confirmation_terminal_is_stale():
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", "Меня Мишкой зовут")
        old = dict(h.app._active_audio[h.sid])
        attempts = h.state.name_confirmation_attempts
        await speech(h, "typed", "Мишка как меня зовут")
        assert h.state.active_audio_id == "NAME_ANSWER" and h.state.display_name is None
        assert "Мишка" not in h.render.texts[-1]
        await h.send("AudioCompleted", {**old, "response_id": old["content_id"]})
        assert h.state.active_audio_id == "NAME_ANSWER" and not h.state.name_confirmation_ready
        await h.complete()
        assert h.state.active_audio_id == "NAME_CONFIRMATION" and h.state.pending_name == "Мишка"
        assert h.state.name_confirmation_attempts == attempts and not h.state.name_confirmation_ready
        await h.complete()
        await speech(h, "recognized_pcm", "Да")
        assert h.state.display_name == "Мишка" and h.state.onboarding_name_collected
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("expiry_event", ["IdentityAuthorizationExpired", "ClientProfileCleared"])
async def test_identified_name_answer_pcm_cannot_outlive_personalization_authority(expiry_event):
    from app.foundation.config import Settings
    from app.foundation.domain import Event
    from app.foundation.stand import HardwareIntegrationStand
    h = ChildHarness()
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    original = stand.application
    try:
        await h.name(); await h.complete()
        await speech(h, "typed", "Я Рома"); await h.complete()
        h.state.mode = "root_menu"  # Public-menu fixture; the expiry itself uses real authorized APP ingress.
        assert h.state.mode == "root_menu"
        h.app.optional_identity = h.app.canonical_runtime.optional_identity = True
        h.app.max_json = expiry_event == "ClientProfileCleared"
        h.state.profile_status = "identified"
        h.state.profile_ref = "synthetic-A"
        h.state.identity_request_id = "synthetic-request-A"
        h.state.identity_expires_monotonic = 1000.
        h.state.identity_capabilities = ["personalize"]
        h.app._identity_requests[h.sid] = {"request_id": h.state.identity_request_id}
        await speech(h, "typed", "Мишка как меня зовут")
        stand.application = h.app; stand.active_session_id = h.sid
        handle = h.played[-1]
        binding = (h.state.profile_ref, h.state.identity_request_id)
        assert stand._pcm_owner_current(handle, binding)
        h.clock[0] = 1000.
        assert not stand._pcm_owner_current(handle, binding)
        h.seq += 1
        expired = await h.app._receive_canonical_event(Event(expiry_event, h.sid,
            h.seq, 100., "identity", {"request_id": binding[1], "reason_code": "session_expired"}, "synthetic-expiry", h.clock[0]),
            identity_event_authorized=True)
        assert expired["reason"] == "public_menu_identity_expired"
        assert h.state.profile_status == "anonymous"
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert {e["type"] for e in h.app.last_canonical_effects} >= {"audio_stop", "capture_open", "identity_cleared"}
        assert not stand._pcm_owner_current(handle, binding)
        assert "speech" in h.state.expected_inputs and "audio_completed" not in h.state.expected_inputs
        stale = await h.send("AudioCompleted", {"response_id": "NAME_ANSWER", "playback_lease": handle.playback_lease})
        assert stale["reason"] == "stale_exhibition_audio_completion" and h.state.active_audio_id is None
        h.state.profile_status = "identified"
        h.state.profile_ref, h.state.identity_request_id = "synthetic-B", "synthetic-request-B"
        h.state.identity_expires_monotonic = 2000.
        h.state.identity_capabilities = ["personalize"]
        h.app._identity_requests[h.sid] = {"request_id": h.state.identity_request_id}
        assert h.app._identity_scope_live(h.sid, "personalize")
        assert not stand._pcm_owner_current(handle, binding)
    finally:
        stand.application = original
        await h.close(); await stand.aclose()


@pytest.mark.asyncio
async def test_guest_name_answer_pcm_keeps_its_empty_identity_binding_without_identity_takeover():
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    h = ChildHarness()
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    original = stand.application
    try:
        await h.name(); await h.complete()
        await speech(h, "typed", "Я Рома"); await h.complete()
        await speech(h, "typed", "Мишка как меня зовут")
        stand.application = h.app; stand.active_session_id = h.sid
        handle = h.played[-1]
        assert stand._pcm_owner_current(handle, (None, None))
        h.state.profile_ref, h.state.identity_request_id = "synthetic-B", "synthetic-request-B"
        assert not stand._pcm_owner_current(handle, (None, None))
    finally:
        stand.application = original
        await h.close(); await stand.aclose()
