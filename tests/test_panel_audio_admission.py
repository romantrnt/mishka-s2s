"""A real scoped browser-audio action never changes the physical hook."""
import pytest

from app.foundation.domain import Event
from app.foundation.events import EventValidationError, parse_event
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
async def test_browser_sound_cannot_unmute_quiet_panel_visit_without_lifting(tmp_path, identity):
    h = PanelStand(tmp_path, identity=identity)
    try:
        if identity:
            await h.ready()
        await h.control("start")
        await h.menu()
        assert h.state.silent_mode and h.state.handset == "down"
        old = h.scope()
        result = await h.control("enable_audio", {**old, "state_version": h.state.state_version})
        assert result["reason"] == "panel_audio_unavailable", result
        assert not h.state.audio_open and h.state.silent_mode
        assert "enable_audio" not in h.stand.panel_snapshot()["simulator"]["session"]["session_actions"]
        assert h.state.interaction_route == "panel" and h.state.handset == "down"
        assert not h.app.sessions.get("stand").handset_up
        assert not h.stand._headless_audio_accepting()
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_only_lift_resumes_pending_dialogue_and_late_action_cannot_reopen_end(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.menu()
        await h.key(6)
        assert h.state.mode == "awaiting_handset" and h.state.pending_mode == "bear_dialogue"
        scope = {**h.scope(), "state_version": h.state.state_version}
        result = await h.control("enable_audio", scope)
        assert result["reason"] == "panel_audio_unavailable", result
        assert h.state.mode == "awaiting_handset" and h.state.pending_mode == "bear_dialogue"
        ring = dict(h.app._active_audio["stand"])
        assert ring["content_id"] == "RINGTONE" and h.state.handset == "down"
        await h.simulator.action({"action": "handset", "state": "up"})
        assert not h.state.pickup_ring_pending
        assert h.state.mode == "bear_dialogue" and h.state.pending_mode is None
        assert h.state.active_audio_id == "DIALOGUE_INTRO" and h.state.handset == "up"
        await h.done(ring)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
        await h.control("end")
        result = await h.control("enable_audio", scope)
        assert result["error"]["code"] == "stale_simulator_epoch"
        assert not h.state.interaction_open and not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_audio_enable_is_internal_only_and_cannot_start_an_inactive_visit(tmp_path):
    h = PanelStand(tmp_path)
    try:
        with pytest.raises(EventValidationError):
            parse_event({"type": "SessionAudioEnabled"}, "stand", 1)
        result = await h.app.receive_async(Event("SessionAudioEnabled", "stand", 1, 1., "forged", {}, "forged"))
        assert result["reason"] == "session_action_untrusted"
        result = await h.control("enable_audio", {**h.scope(), "state_version": 0})
        assert result["reason"] == "panel_audio_unavailable"
        assert h.state is None or not h.state.interaction_open
        assert not h.app._active_audio
    finally:
        await h.close()


async def enable(h):
    return await h.control("enable_audio", {**h.scope(), "state_version": h.state.state_version})


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["fixed", "authored", "free_lights", "catch_light", "repeat_pattern", "find_pair", "press_together"])
@pytest.mark.parametrize("try_sound", [False, True])
async def test_quiet_selection_is_an_invitation_or_a_real_silent_game(tmp_path, selection, try_sound):
    h = PanelStand(tmp_path)
    streams = []
    # This application test captures the owned output port; browser transport
    # streaming itself is exercised independently, without an invented WS owner.
    h.app.audio._private_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream))
    try:
        await h.control("start")
        await h.menu()
        await h.key(2 if selection == "fixed" else 3 if selection == "authored" else 1)
        assert not h.app._active_audio and not h.stand._interaction_audio_accepting()
        renderer = h.app.bounded_s2s.tts
        assert not renderer.texts
        games = ("free_lights", "catch_light", "repeat_pattern", "find_pair", "press_together")
        slot = games.index(selection) + 1 if selection in games else 1
        chosen = h.state.scene_menu_descriptor["items"][slot - 1]["id"]
        await h.key(slot)
        game = selection in games
        if game:
            assert h.state.mode == "game_active"
            assert h.state.active_game_id == chosen == selection
            run_id = h.state.game_engine_state.run_id
            assert not h.app._active_audio and not getattr(h.app, "_game_prewarm_tasks", {})
        else:
            assert h.state.mode == "awaiting_handset"
            ring = dict(h.app._active_audio["stand"])
            assert ring["content_id"] == "RINGTONE"
        assert not renderer.texts and not h.app._personal_stories
        if try_sound:
            assert (await enable(h))["reason"] == "panel_audio_unavailable"
            assert h.state.handset == "down" and not h.app.sessions.get("stand").handset_up
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.state.handset == "up" and h.app.sessions.get("stand").handset_up
        if game:
            assert h.state.mode == "game_active" and h.state.active_game_id == chosen
            assert h.state.game_engine_state.run_id == run_id
            # The lift gets one joint wave/ring, not a spoken game restart.
            assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
            assert h.state.pickup_ring_pending
            await h.done()
            assert h.state.game_engine_state.run_id == run_id and not h.state.pickup_ring_pending
            assert not h.app._active_audio and not renderer.texts
            return
        assert not h.state.pickup_ring_pending
        assert h.state.pending_mode is None and h.state.pending_story_theme is None
        if selection == "fixed":
            assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == chosen
        elif selection == "authored":
            assert h.state.mode == "personal_story_playing" and renderer.texts
            handle, stream = streams[-1]
            first, _ = await anext(stream)
            assert first.samples and first.token == handle.token and first.session_id == "stand"
        assert h.app._active_audio
        current = dict(h.app._active_audio["stand"])
        await h.done(ring)
        assert h.app._active_audio["stand"] == current
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_quiet_help_day_stay_usable_without_audio_or_microphone(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(5)
        assert h.state.mode == "wellbeing_check" and h.state.support_alert_kind == "help_button"
        assert not h.app._active_audio and not h.stand._interaction_audio_accepting()
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [7]
        await h.key(1)
        assert h.state.mode == "wellbeing_check" and not h.app._active_audio
        await h.key(7)
        assert h.state.mode == "root_menu"
        assert h.stand.operator.snapshot()["alert"] is None
        # A second immediate Back is bounce, not selection of My Day.
        assert (await h.key(7))["reason"] == "submenu_back_bounce_ignored"
        assert h.state.mode == "root_menu"
        h.harness.clock.advance(.7)
        await h.key(7)
        await h.key(1)
        assert h.state.mode == "schedule_weather" and h.state.pending_tool == "schedule"
        assert h.app._active_audio["stand"]["content_id"] == "RINGTONE"
        assert not h.app.bounded_s2s.tts.texts
        assert not h.stand.panel_snapshot()["simulator"]["microphone"]["eligible"]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_audio_enable_rechecks_readiness_after_delay_and_rejects_idle_and_stale_state(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        scope = {**h.scope(), "state_version": h.state.state_version}
        await h.key(7)
        assert (await h.control("enable_audio", scope))["reason"] == "stale_state_version"
        assert h.state.silent_mode
        async def lost_readiness(*args):
            h.simulator.admits_users = lambda: False
        h.simulator.before_input = lost_readiness
        assert (await enable(h))["error"]["code"] == "runtime_unavailable"
        assert h.state.silent_mode
        h.simulator.admits_users = lambda: True
        async def no_delay(*args):
            return None
        h.simulator.before_input = no_delay
        h.state.interaction_idle = True
        assert "enable_audio" not in h.stand.panel_snapshot()["simulator"]["session"]["session_actions"]
        assert (await enable(h))["reason"] == "panel_audio_unavailable"
        assert h.state.silent_mode
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_lift_plays_current_menu_once_and_duplicate_enable_does_not_extend_idle(tmp_path):
    from test_handset_menu_refresh import buffered_stand
    h = buffered_stand(tmp_path)
    try:
        await h.control("start")
        await h.key(2)
        assert not h.app._active_audio
        assert (await enable(h))["reason"] == "panel_audio_unavailable"
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
        await h.done()
        assert h.state.scene_menu_phase == "narrating"
        lease = dict(h.app._active_audio["stand"])
        owner = dict(h.app._engagement_owners["stand"])
        h.harness.clock.advance(10)
        assert (await enable(h))["reason"] == "panel_audio_already_enabled"
        assert h.app._active_audio["stand"] == lease
        assert h.app._engagement_owners["stand"] == owner
    finally:
        await h.close()
