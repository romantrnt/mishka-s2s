from datetime import datetime, timezone

import pytest

from app.foundation.age_policy import age_details, policy_for
from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState, FixedStoryManifest
from app.foundation.system_prompt import build_system_prompt, validate_response_plan


def _event(kind, seq, version, payload=None):
    return CanonicalEvent(kind, "p1-2", seq, version, "test", payload or {}, f"p1-2-{seq}", 100.0)


def test_age_policy_and_prompt_are_runtime_ready():
    details = age_details({"date_of_birth": "2020-10-12", "timezone": "UTC", "language": "ru-RU"}, now=datetime(2026, 10, 13, tzinfo=timezone.utc))
    assert details["age_years"] == 6 and details["age_band"] == "5-7" and details["age_band_source"] == "profile_dob"
    assert policy_for({"date_of_birth": "2020-10-12"}, now=datetime(2026, 10, 13, tzinfo=timezone.utc)).first_hint_after_seconds == 15
    prompt = build_system_prompt(profile={"display_name": "Миша", "date_of_birth": "2020-10-12"}, state={"mode": "bear_dialogue", "handset": "up"})
    assert "PROFILE_CONTEXT" in prompt and "safety_intent" in prompt and "UART" not in prompt
    plan = validate_response_plan({"intent": "free_dialogue", "confidence": 0.8, "requested_transition": "bear_dialogue"}, allowed_transitions={"bear_dialogue"})
    assert plan.confidence == 0.8


def _driver(runtime, session_id, event_factory):
    seq = 0

    def send(kind, payload=None):
        nonlocal seq
        seq += 1
        state = runtime.sessions.get(session_id)
        return runtime.handle(event_factory(kind, seq, state.state_version if state else 0, payload))

    return send


def _owned_story_pickup(send):
    assert send("AnonymousStart")["state"]["mode"] == "anonymous_visual"
    assert send("ButtonPressed", {"button_id": 2})["state"]["mode"] == "fixed_story_menu"
    send("ButtonReleased", {"button_id": 2})
    selected = send("ButtonPressed", {"button_id": 1})
    assert selected["state"]["mode"] == "awaiting_handset"
    send("ButtonReleased", {"button_id": 1})
    pickup = send("HandsetLifted")
    assert pickup["reason"] == "pickup_ring_before_deferred_action"
    assert pickup["state"]["mode"] == "awaiting_handset"
    assert pickup["state"]["handset"] == "up"
    assert pickup["state"]["active_audio_id"] == "WELCOME_RING"
    lease = pickup["state"]["playback_lease"]
    assert lease and not any(e["type"] == "play_fixed_story" for e in pickup["effects"])
    # The pickup animation and owned welcome strike are a real gate: a
    # wrong lease cannot start narration, only this recorded terminal can.
    stale = send("AudioCompleted", {"response_id": "WELCOME_RING", "playback_lease": "other-owner"})
    assert stale["state"]["mode"] == "awaiting_handset"
    assert stale["state"]["playback_lease"] == lease
    started = send("AudioCompleted", {"response_id": "WELCOME_RING", "playback_lease": lease})
    assert started["reason"] == "fixed_story_started_after_handset"
    assert started["state"]["mode"] == "fixed_story_playing"
    assert started["state"]["active_audio_id"] == "fixed_aibolit_v1"
    assert started["state"]["playback_lease"] and started["state"]["playback_lease"] != lease
    assert sum(e["type"] == "play_fixed_story" for e in started["effects"]) == 1
    return started


def test_story_emotional_reaction_keeps_playback_and_game_has_safety_escape():
    manifest = FixedStoryManifest("content/stories/fixed_manifest.json", ".")
    runtime = CanonicalRuntime(stories=manifest, allow_development_placeholders=True)
    send = _driver(runtime, "p1-2", _event)
    assert send("AnonymousStart")["state"]["mode"] == "anonymous_visual"
    assert send("ButtonPressed", {"button_id": 1})["state"]["mode"] == "game_menu"
    send("ButtonReleased", {"button_id": 1})
    active = send("ButtonPressed", {"button_id": 1})
    send("ButtonReleased", {"button_id": 1})
    assert active["state"]["active_game_id"] == "free_lights"
    run = runtime.sessions["p1-2"].game_engine_state.run_id

    # An ordinary speech command cannot bypass the closed microphone on
    # the cradle. Five is a valid game button, not a global help shortcut.
    cold = send("VoiceIntentReady", {"intent": "help_request", "safety_severity": "none"})
    assert cold["reason"] == "voice_handset_required"
    assert cold["state"]["mode"] == "game_active"
    joined = send("HandsetLifted")
    assert joined["reason"] == "game_voice_join"
    assert runtime.sessions["p1-2"].audio_open
    assert runtime.sessions["p1-2"].game_engine_state.run_id == run
    send("ButtonPressed", {"button_id": 5})
    send("ButtonReleased", {"button_id": 5})
    assert runtime.sessions["p1-2"].game_engine_state.run_id == run
    assert not runtime.sessions["p1-2"].support_alert_kind

    safety = send("VoiceIntentReady", {"intent": "help_request", "safety_severity": "none"})
    assert safety["reason"] == "help_requested"
    assert safety["state"]["mode"] == "safety_stop"
    assert safety["state"]["active_game_id"] is None
    assert runtime.sessions["p1-2"].support_alert_kind == "help_requested"
    assert any(e.get("preset") == "SAFE_STOP" for e in safety["effects"])
    assert any(e["type"] == "capture_close" for e in safety["effects"])

    runtime.reset("p1-2")
    send = _driver(runtime, "p1-2", _event)
    started = _owned_story_pickup(send)
    story_lease = started["state"]["playback_lease"]
    reaction = send("VoiceIntentReady", {"intent": "emotional_reaction", "safety_severity": "none"})
    assert reaction["reason"] == "story_reaction_ignored"
    assert reaction["state"]["mode"] == "fixed_story_playing"
    assert reaction["state"]["playback_lease"] == story_lease
    assert reaction["state"]["active_audio_id"] == "fixed_aibolit_v1"
    assert reaction["effects"] == [{"type": "story_speech_analysis", "playback_continues": True,
                                     "intent": "emotional_reaction"}]


@pytest.mark.asyncio
async def test_game_contextual_help_and_real_adult_request_keep_separate_authority(tmp_path):
    from test_stand_menu_enabled_buttons import MenuStand

    h = MenuStand(tmp_path)
    h.app.canonical_runtime.exhibition_mode = False
    try:
        await h.key(1)
        await h.key(1)
        assert h.state.mode == "game_active" and h.state.active_game_id == "free_lights"
        run = h.state.game_engine_state.run_id
        for _ in range(8):
            if "stand" not in h.app._active_audio:
                break
            await h.done()
        assert "stand" not in h.app._active_audio
        clarification = await h.harness.speech_result("Мишка, помоги мне в игре.")
        assert clarification["reason"] not in {"help_requested", "urgent_safety"}
        assert h.state.mode == "game_active" and h.state.game_engine_state.run_id == run
        assert h.state.safety_severity == "none" and not h.stand.operator.snapshot()["alert"]
        request = await h.harness.speech_result("Позови взрослого, пожалуйста.")
        assert request["reason"] == "help_requested"
        assert h.state.mode == "safety_stop" and h.state.game_engine_state is None
        assert h.stand.operator.snapshot()["alert"]["kind"] == "help_requested"
    finally:
        await h.close()


def test_exhibition_button_six_starts_bear_dialogue_capture():
    from app.foundation.clinic_content import CHAT_OPEN

    runtime = CanonicalRuntime(exhibition_mode=True)
    texts = []
    for _ in range(5):
        runtime.sessions["p1-2"] = CanonicalState(
            session_id="p1-2", mode="menu_ready", handset="up",
            expected_inputs=[f"button_{button}" for button in range(1, 8)],
        )
        result = runtime.handle(_event("ButtonPressed", 1, 0, {"button_id": 6}))
        assert result["reason"] == "bear_dialogue_started"
        assert result["state"]["mode"] == "bear_dialogue"
        assert result["state"]["expected_inputs"] == ["speech", "button_7", "handset_down"]
        assert [effect["type"] for effect in result["effects"]] == [
            "exhibition_menu_selected", "lighting_preset", "capture_open", "dialogue_prompt",
        ]
        prompt = result["effects"][-1]
        assert prompt["content_id"] == "DIALOGUE_INTRO"
        assert prompt["playback_lease"] == result["state"]["playback_lease"]
        assert prompt["text"] in CHAT_OPEN
        texts.append(prompt["text"])
    # The public invitation bag must not be reduced to the obsolete one
    # phrase as a way to make this acceptance test pass.
    assert len(set(texts)) == len(texts)
