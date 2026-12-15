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
async def test_lift_does_not_replace_visual_activity_controls(buttons, expected_mode):
    app, *_ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"), background_scheduler=False)
    sid = "visual-join"
    sequence = 0

    async def send(kind, payload=None):
        nonlocal sequence
        sequence += 1
        return await app.receive_async(Event(kind, sid, sequence, 1., "test", payload or {},
                                             f"join:{sequence}", 1.))

    try:
        for button in buttons:
            await send("ButtonPressed", {"button_id": button})
            await send("ButtonReleased", {"button_id": button})
        state = app.canonical_runtime.sessions[sid]
        assert state.mode == expected_mode
        assert state.handset == "down"
        if expected_mode == "game_active":
            # The current visual sequence has an actual lit demonstration;
            # free_lights intentionally has no static target between presses.
            assert state.active_game_id == "repeat_pattern"
            assert state.game_engine_state.phase == "demonstrate"
        before = dict(app.led.output.snapshot())
        assert any(before.values()), "visual controls must be visible before voice joins"
        result = await send("HandsetLifted")
        assert result["canonical_state"]["mode"] == expected_mode
        assert result["canonical_state"]["handset"] == "up"
        after = dict(app.led.output.snapshot())
        if expected_mode in {"game_active", "wellbeing_check"}:
            assert after == before
        else:
            assert all(after[element] for element, value in before.items() if value)
            assert len(state.scene_menu_descriptor["buttons"]) > 1
        if expected_mode == "schedule_weather":
            assert state.active_audio_id == "SECTION_DAY"
            assert not state.scene_menu_refresh_required
            lease = dict(app._active_audio[sid])
            completed = await send("AudioCompleted", dict(response_id=lease["content_id"],
                **{key: lease[key] for key in ("token", "generation", "playback_id", "playback_lease")}))
            assert state.scene_menu_phase == "ready" and state.active_audio_id is None
            assert any(effect.get("type") == "capture_open" for effect in completed["outputs"])
        else:
            assert any(effect.get("type") == "capture_open" for effect in result["outputs"])
    finally:
        await app._cleanup_session_resources(sid)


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
