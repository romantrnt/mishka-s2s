#!/usr/bin/env python3
"""Canonical runtime checks with synthetic input and owned audio terminals."""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.foundation.canonical_contract import (
    CanonicalEvent, CanonicalRuntime, FixedStoryManifest, VoiceManifest,
    validate_generated_story,
)
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer


def event(kind, sequence, *, version, payload=None, timestamp=1.0):
    return CanonicalEvent(kind, "acceptance", sequence, version, "test",
                          payload or {}, f"c-{sequence}", timestamp)


def start_free_light_game(runtime):
    """Exercise the real menu interruption and owned instruction terminals."""
    sequence = 0
    result = {"state": {"state_version": 0}}

    def send(kind, payload=None):
        nonlocal sequence, result
        sequence += 1
        result = runtime.handle(event(kind, sequence,
            version=result["state"]["state_version"], payload=payload), None)
        return result

    send("AnonymousStart")
    send("HandsetLifted")
    send("ButtonPressed", {"button_id": 1})
    assert result["state"]["mode"] == "game_menu"
    send("ButtonReleased", {"button_id": 1})
    assert send("ButtonPressed", {"button_id": 1})["reason"] == "game_started"
    send("ButtonReleased", {"button_id": 1})
    assert result["state"]["active_game_id"] == "free_lights"
    for expected_audio in ("PHRASE_020", "GAME_PROMPT"):
        assert result["state"]["active_audio_id"] == expected_audio
        send("AudioCompleted", {"response_id": expected_audio,
             "playback_lease": result["state"]["playback_lease"]})
    assert result["state"]["mode"] == "game_active"
    return result, sequence


def main() -> None:
    clock = [0.0]
    runtime = CanonicalRuntime(now=lambda: clock[0],
        stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    state = runtime.handle(event("AnonymousStart", 1, version=0), None)["state"]
    assert state["age_band"] == "3-5"
    down = runtime.handle(event("ButtonPressed", 2, version=1, payload={"button_id": 4}), None)
    assert down["reason"] == "handset_required"
    lifted = runtime.handle(event("HandsetLifted", 3, version=2), None)
    assert lifted["reason"] == "pickup_ring_before_deferred_action"
    assert lifted["state"]["mode"] == "awaiting_handset"
    assert lifted["state"]["pending_mode"] == "support_menu"
    pickup = lifted["state"]
    assert pickup["active_audio_id"] == "WELCOME_RING" and pickup["playback_lease"]
    lifted = runtime.handle(event("AudioCompleted", 4, version=pickup["state_version"],
        payload={"response_id": "WELCOME_RING", "playback_lease": pickup["playback_lease"]}), None)
    assert lifted["state"]["mode"] == "support_menu"
    assert lifted["state"]["pending_mode"] is None
    game_runtime = CanonicalRuntime(now=lambda: clock[0],
        stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    game_start, sequence = start_free_light_game(game_runtime)
    placed = game_runtime.handle(event("HandsetPlaced", sequence + 1, version=game_start["state"]["state_version"]), None)
    assert any(effect["type"] == "game_continue_visual" for effect in placed["effects"])
    clock[0] = 301.0
    resumed = game_runtime.handle(event("HandsetLifted", sequence + 2, version=placed["state"]["state_version"], timestamp=301.0), None)
    assert resumed["state"]["dialogue_memory"]["status"] == "expired"
    help_runtime = CanonicalRuntime(stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    help_runtime.handle(event("AnonymousStart", 1, version=0), None)
    help_runtime.handle(event("HandsetLifted", 2, version=1), None)
    help = help_runtime.handle(event("ButtonPressed", 3, version=2, payload={"button_id": 5}), None)
    assert help["reason"] == "help_priority" and help["state"]["mode"] == "wellbeing_check"
    help_runtime.handle(event("ButtonPressed", 4, version=3, payload={"button_id": 7}), None)
    down = help_runtime.handle(event("HandsetPlaced", 5, version=4), None)
    assert down["state"]["mode"] == "idle"
    assert down["reset_session"] is True
    stale = runtime.handle(event("ButtonPressed", 8, version=0, payload={"button_id": 1}), None)
    assert stale["reason"] == "stale_state_version"
    fixed = CanonicalRuntime(stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    fixed.handle(CanonicalEvent("AnonymousStart", "fixed", 1, 0, "test"), None)
    menu = fixed.handle(CanonicalEvent("ButtonPressed", "fixed", 2, 1, "test", {"button_id": 2}), None)
    assert menu["state"]["mode"] == "fixed_story_menu"
    needs_handset = fixed.handle(CanonicalEvent("ButtonPressed", "fixed", 3, 2, "test", {"button_id": 1}), None)
    assert needs_handset["reason"] == "story_handset_required"
    lifted_story = fixed.handle(CanonicalEvent("HandsetLifted", "fixed", 4, 3, "test"), None)
    assert lifted_story["reason"] == "pickup_ring_before_deferred_action"
    story_state = lifted_story["state"]
    started = fixed.handle(CanonicalEvent("AudioCompleted", "fixed", 5,
        story_state["state_version"], "test", {"response_id": "WELCOME_RING",
        "playback_lease": story_state["playback_lease"]}), None)
    assert started["reason"] == "fixed_story_started_after_handset"
    assert started["state"]["active_story_id"] == "fixed_aibolit_v1"
    voice_readiness = VoiceManifest("content/audio/voice_manifest.json").readiness()
    assert voice_readiness["ready"]
    assert voice_readiness["approved_recorded_count"] == 102
    graph_status = CanonicalLangGraphAuthorizer().status()
    assert graph_status["scenario_id"] == "canonical_product" and graph_status["topology"][0] == "ingress"
    game_resume = CanonicalRuntime(stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    playing, sequence = start_free_light_game(game_resume)
    onhook = game_resume.handle(event("HandsetPlaced", sequence + 1, version=playing["state"]["state_version"]), None)
    resumed_game = game_resume.handle(event("HandsetLifted", sequence + 2, version=onhook["state"]["state_version"]), None)
    assert resumed_game["state"]["mode"] == "game_active" and resumed_game["reason"] == "game_voice_join"
    help_guard = CanonicalRuntime(stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."))
    help_guard.handle(event("AnonymousStart", 1, version=0), None)
    help_guard.handle(event("VoiceIntentReady", 2, version=1, payload={"intent": "help_request", "safety_severity": "urgent"}), None)
    blocked_help = help_guard.handle(event("ButtonPressed", 3, version=2, payload={"button_id": 5}), None)
    assert blocked_help["state"]["mode"] == "safety_stop"
    ok, reason = validate_generated_story(
        {"title": "Добрая прогулка", "text": "Мишка помог другу и они спокойно вернулись домой.",
         "age_band": "3-5", "estimated_duration_sec": 70, "safety_tags": [], "ending_state": "safe_resolved"},
        {"age_band": "3-5", "display_name": "Лена", "forbidden_topics": []},
    )
    assert ok and reason is None
    print("canonical contract acceptance: OK")

if __name__ == "__main__":
    main()
