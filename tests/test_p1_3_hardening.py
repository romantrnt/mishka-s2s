from pathlib import Path

import pytest
from test_p1_2_behavior import _driver, _owned_story_pickup

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, FixedStoryManifest
from app.foundation.led_contract import canonical_led_state_from_lighting
from app.foundation.lighting import LIGHTING_ELEMENT_IDS, BUTTON_FILL_ELEMENTS
from app.safety.incidents import IncidentLogger


def _event(kind, seq, version, payload=None):
    return CanonicalEvent(kind, "p1-3", seq, version, "test", payload or {}, f"p1-3-{seq}", 100.0)


@pytest.mark.parametrize("confirm_early", [False, True])
def test_story_analysis_preserves_confirmed_controls_and_completion(confirm_early):
    runtime = CanonicalRuntime(
        stories=FixedStoryManifest("content/stories/fixed_manifest.json", "."),
        allow_development_placeholders=True,
    )
    send = _driver(runtime, "p1-3", _event)
    started = _owned_story_pickup(send)
    original_lease = started["state"]["playback_lease"]
    unknown = send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "none"})
    assert unknown["reason"] == "story_speech_analysis"
    assert unknown["state"]["mode"] == "story_speech_analysis"
    assert unknown["state"]["playback_lease"] == original_lease
    assert unknown["effects"] == [{"type": "story_speech_analysis", "playback_continues": True}]
    paused = send("VoiceIntentReady", {"intent": "pause_story", "safety_severity": "none"})
    assert paused["state"]["mode"] == "story_pause_announcement"
    pause_lease = paused["state"]["playback_lease"]
    assert pause_lease != original_lease
    assert any(e["type"] == "story_audio_pause" for e in paused["effects"])
    assert not runtime.sessions["p1-3"].story_checkpoint_confirmed

    stale = send("AudioCompleted", {"response_id": "fixed_aibolit_v1", "playback_lease": original_lease})
    assert stale["state"]["mode"] == "story_pause_announcement"
    assert stale["state"]["playback_lease"] == pause_lease

    if confirm_early:
        checkpoint = send("StoryPositionUpdated", {"story_id": "fixed_aibolit_v1", "offset_ms": 700})
        assert checkpoint["reason"] == "story_checkpoint_updated"
    paused_ready = send("AudioCompleted", {"response_id": "PHRASE_062", "playback_lease": pause_lease})
    assert paused_ready["state"]["mode"] == "story_paused"
    if not confirm_early:
        refused = send("VoiceIntentReady", {"intent": "resume_story", "safety_severity": "none"})
        assert refused["reason"] == "story_checkpoint_pending"
        assert refused["state"]["mode"] == "story_paused"
        checkpoint = send("StoryPositionUpdated", {"story_id": "fixed_aibolit_v1", "offset_ms": 700})
        assert checkpoint["reason"] == "story_checkpoint_updated"
    assert runtime.sessions["p1-3"].story_checkpoint_confirmed

    resumed = send("VoiceIntentReady", {"intent": "resume_story", "safety_severity": "none"})
    assert resumed["state"]["mode"] == "story_resume_announcement"
    resume_lease = resumed["state"]["playback_lease"]
    resumed_ready = send("AudioCompleted", {"response_id": "PHRASE_064", "playback_lease": resume_lease})
    assert resumed_ready["state"]["mode"] == "fixed_story_playing"
    story_lease = resumed_ready["state"]["playback_lease"]
    assert story_lease and story_lease not in {original_lease, pause_lease, resume_lease}
    assert runtime.sessions["p1-3"].dialogue_memory.story_checkpoint == {
        "story_id": "fixed_aibolit_v1", "offset_ms": 700}
    analysis = send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "none"})
    assert analysis["state"]["mode"] == "story_speech_analysis"
    assert analysis["state"]["playback_lease"] == story_lease
    stale = send("AudioCompleted", {"response_id": "fixed_aibolit_v1", "playback_lease": original_lease})
    assert stale["state"]["mode"] == "story_speech_analysis"
    assert stale["state"]["playback_lease"] == story_lease
    completed = send("AudioCompleted", {"response_id": "fixed_aibolit_v1", "playback_lease": story_lease})
    assert completed["reason"] == "fixed_story_finished"
    assert completed["state"]["mode"] == "fixed_story_choice_wave"


def test_incident_log_is_metadata_only(tmp_path):
    path = tmp_path / "incidents.jsonl"
    IncidentLogger(path).log("s", "input", "block", "urgent", "секрет ребёнка")
    raw = path.read_text(encoding="utf-8")
    assert "секрет ребёнка" not in raw
    assert '"text_length"' in raw and '"text_sha256"' in raw and '"text":' not in raw


def test_ui_projection_is_derived_from_canonical_elements():
    state = canonical_led_state_from_lighting({str(element): 0 for element in LIGHTING_ELEMENT_IDS})
    assert state["targets"] == []
    state = canonical_led_state_from_lighting({str(element): (1 if element == BUTTON_FILL_ELEMENTS[1] else 0) for element in LIGHTING_ELEMENT_IDS})
    assert state["targets"] == [1] and state["colors"]["1"] == "red"
