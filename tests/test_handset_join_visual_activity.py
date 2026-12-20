"""Clinical on-hook games/menus retain their usable lighting when voice joins."""
import pytest

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event


@pytest.mark.asyncio
@pytest.mark.parametrize("buttons,expected_mode", [
    ([1], "game_menu"), ([5], "wellbeing_check"),
    ([7], "schedule_weather"), ([1, 3], "game_active"),
])
async def test_lift_does_not_replace_visual_activity_controls(tmp_path, buttons, expected_mode):
    from test_handset_menu_refresh import buffered_stand, silent_entry
    h = buffered_stand(tmp_path)
    try:
        await silent_entry(h)
        for button in buttons:
            await h.key(button)
        state = h.state
        assert state.mode == expected_mode and state.handset == "down"
        if expected_mode == "game_active":
            assert state.active_game_id == "repeat_pattern"
            assert not any(h.app.led.output.snapshot().values())
            await h.harness.advance(.451)
            await h.app.flush_game_timers()
            assert state.game_engine_state.phase == "demonstrate"
        before = {k for k, value in h.app.led.output.snapshot().items() if value}
        assert before
        result = await h.simulator.action({"action": "handset", "state": "up"})
        assert result["reason"] == "panel_handset_lifted" and state.handset == "up"
        assert state.active_audio_id == "WELCOME_RING" and state.mode == expected_mode
        active = {k for k, value in h.app.led.output.snapshot().items() if value}
        if expected_mode in {"game_active", "wellbeing_check"}:
            assert active == before | {"4"}
        else:
            assert active == {"13", "14"}
        await h.harness.advance(.361)
        h.app.led.advance_effects(h.harness.clock.now())
        after = {k for k, value in h.app.led.output.snapshot().items() if value}
        assert before <= after
        result = await h.done()
        assert state.mode == expected_mode and not state.pickup_ring_pending
        if expected_mode == "schedule_weather":
            assert state.active_audio_id == "MENU_DAY" and not state.scene_menu_refresh_required
        elif expected_mode == "game_menu":
            assert state.active_audio_id == "MENU_GAME"
        elif expected_mode == "wellbeing_check":
            assert state.active_audio_id == "HELP_INTRO"
        else:
            assert not h.app._active_audio and "button" in state.expected_inputs
            assert any(e.get("type") == "capture_open" for e in result["outputs"])
    finally:
        await h.close()



@pytest.mark.asyncio
@pytest.mark.parametrize("button,mode", [(2, "fixed_story_menu"), (3, "personal_story_theme")])
async def test_clinical_silent_catalogue_survives_lift_without_starting_a_story(button, mode):
    app, *_ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"), background_scheduler=False)
    sid = "clinical-voice-catalogue"
    async def send(kind, seq, payload=None):
        return await app.receive_async(Event(kind, sid, seq, 1., "test", payload or {}, f"catalogue:{seq}", 1.))
    try:
        down = await send("ButtonPressed", 1, {"button_id": button})
        assert down["reason"] == "button_mode"
        assert app.canonical_runtime.sessions[sid].mode == mode
        assert app.canonical_runtime.sessions[sid].pending_mode is None
        assert not app._active_audio
        await send("ButtonReleased", 2, {"button_id": button})
        await send("HandsetLifted", 3)
        assert app.canonical_runtime.sessions[sid].handset == "up"
        assert app.canonical_runtime.sessions[sid].active_story_id is None
        assert app.canonical_runtime.sessions[sid].mode == mode
    finally:
        await app._cleanup_session_resources(sid)
