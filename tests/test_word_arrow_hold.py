"""The words prompt keeps its turn until the physical exit is recognized."""
import pytest

from app.foundation.game_engine import EXIT_READY_S, EXIT_RECOGNITION_S, next_deadline
from app.foundation.game_presentation import _prompt_owns_lights
from test_immersive_game_routing import Route


def timer(r):
    e = r.state.game_engine_state
    return r.send("GameTimer", dict(run_id=e.run_id,
        round_generation=e.round_generation, timer_generation=e.timer_generation,
        gesture_generation=e.seven_gesture_generation, deadline=next_deadline(e)))


@pytest.mark.parametrize("band", ["1-3", "4-5", "6-7"])
@pytest.mark.parametrize("stage", ["starting", "prompt", "playing"])
def test_short_arrow_does_not_cancel_a_word_turn(band, stage):
    r = Route(band)
    r.menu()
    r.start(5)
    if stage != "starting":
        r.done()
    if stage == "playing":
        r.done()
    assert r.state.game_audio_stage == stage and r.state.active_game_id == "word_game"
    old = (r.state.state_version, r.state.active_audio_id, r.state.playback_lease)
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for duration in (.15, .08, .42):
            assert r.press(7)["reason"] == "game_exit_pending"
            r.clock += duration
            if next_deadline(r.state.game_engine_state) <= r.clock:
                timer(r)
            assert _prompt_owns_lights(r.state.game_engine_state)
            result = r.release(7)
            assert result["reason"] == "game_exit_aborted"
            assert not result["effects"]
            assert (r.state.state_version, r.state.active_audio_id, r.state.playback_lease) == old
            r.clock += .08
    if stage == "starting":
        r.done()
    if stage != "playing":
        r.done()
    turn = r.send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "none"}, "Кот")
    assert turn["reason"] == "word_game_turn"


@pytest.mark.parametrize("band", ["1-3", "4-5", "6-7"])
def test_deliberate_hold_still_exits_words_and_consumes_release(band):
    r = Route(band)
    r.menu()
    r.start(5)
    r.done()
    started = r.clock
    r.press(7)
    assert next_deadline(r.state.game_engine_state) == started + EXIT_RECOGNITION_S
    r.clock = started + EXIT_RECOGNITION_S
    first = timer(r)
    assert first["reason"] == "game_exit_progress"
    assert any(effect["type"] == "audio_stop" for effect in first["effects"])
    assert not _prompt_owns_lights(r.state.game_engine_state)
    r.clock = started + EXIT_READY_S
    assert timer(r)["reason"] == "game_exited_by_long_button"
    r.release(7)
    assert r.state.mode == "game_menu" and not r.state.accepted_buttons_down
