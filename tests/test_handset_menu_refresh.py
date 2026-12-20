"""Pickup must refresh actual LED commands, even when a chooser's slots stay the same."""
import pytest

from app.foundation.canonical_services import BUTTON_ELEMENTS
from app.foundation.canonical_contract import CanonicalRuntime, CanonicalState
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS
from test_panel_session_actions import PanelStand


def buffered_stand(tmp_path, *, identity=False):
    # PanelStand captures complete synthetic PCM, without a browser stream.
    h = PanelStand(tmp_path, identity=identity)
    h.app.audio._private_stream_play = None
    return h


async def silent_entry(h, *, identity=False, use_start=False):
    if identity:
        await h.ready()
    if use_start:
        await h.control("start")
    else:
        assert (await h.edge(6))["reason"] == "silent_hold_started"
        await h.harness.advance(5.2)
        await h.app.flush_silent_hold_timers()
        await h.edge(6, "release")
    assert h.state.mode == "menu_ready" and h.state.handset == "down"
    assert h.state.silent_mode and not h.app._active_audio


def actual_lit(h):
    return {int(element) for element, state in h.app.led.output.snapshot().items() if state}


def chooser_lights(buttons):
    # Exit-only 7 stays enabled; its numeric answer digit is dark in a chooser.
    return {element for button in buttons if button != 7 for element in BUTTON_ELEMENTS[button]}


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
@pytest.mark.parametrize("root_button,mode,up_buttons,section", [
    (1, "game_menu", [1, 2, 3, 4, 5, 7], "MENU_GAME"),
    (2, "fixed_story_menu", [1, 2, 3, 4, 5, 7], "MENU_FIXED_STORY"),
    (3, "personal_story_theme", [1, 2, 3, 4, 5, 7], "MENU_STORY_THEMES"),
    (7, "schedule_weather", [1, 2, 3, 7], "MENU_DAY"),
])
async def test_pickup_without_selection_relights_the_current_chooser_and_hangup_clears_it(
        tmp_path, identity, root_button, mode, up_buttons, section):
    h = buffered_stand(tmp_path, identity=identity)
    try:
        await silent_entry(h, identity=identity)
        visit = (h.state.session_id, h.state.identity_request_id, h.state.profile_status)
        await h.key(root_button)
        assert h.state.mode == mode and h.state.pending_mode is None
        assert not h.app._active_audio
        before = [(item["slot"], item["id"]) for item in h.state.scene_menu_descriptor["items"]]
        scene_generation, game_seed = h.state.scene_menu_generation, h.state.game_entry_seed
        if root_button == 1:
            assert h.state.scene_menu_descriptor["buttons"] == [1, 2, 3, 4, 5, 7]
        else:
            assert h.app.led.exhibition_effects.breathing_phase == "handset_required"
        # Reproduce pickup while the down-handset invitation digits are faded.
        await h.harness.advance(.8)
        assert actual_lit(h) == (chooser_lights([1, 2, 3, 4, 5, 7]) if root_button == 1 else set())
        assert 7 in h.stand.panel_snapshot()["session"]["enabled_buttons"]
        batches_before = len(h.app.led.output.batches)
        result = await h.simulator.action({"action": "handset", "state": "up"})
        assert h.state.mode == mode and h.state.audio_open and not h.state.silent_mode
        assert (h.state.session_id, h.state.identity_request_id, h.state.profile_status) == visit
        after = [(item["slot"], item["id"]) for item in h.state.scene_menu_descriptor["items"]]
        if root_button == 1:
            assert [item[1] for item in before] == ['free_lights','catch_light','repeat_pattern','find_pair','press_together']
            assert [item[1] for item in after] == ['free_lights','quiz','repeat_pattern','odd_one_out','word_game']
        else:
            assert after == before
        assert h.state.scene_menu_descriptor["buttons"] == up_buttons
        assert (h.state.scene_menu_generation, h.state.game_entry_seed) == (scene_generation, game_seed)
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == up_buttons
        assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
        assert actual_lit(h) == {13, 14}
        await h.harness.advance(.38)
        assert actual_lit(h) == chooser_lights(up_buttons), {
            "reason": result.get("reason"), "actual_lit": sorted(actual_lit(h)),
            "expected_lit": sorted(chooser_lights(up_buttons)),
            "effect": h.app.led.exhibition_effects.effect,
            "phase": h.app.led.exhibition_effects.breathing_phase,
        }
        frames = h.app.led.output.batches[batches_before:]
        frame = next(batch for batch in reversed(frames) if len(batch) == 18
                     and {command.element_id for command in batch if command.state} == chooser_lights(up_buttons))
        # Actual binary targets fade in; the exit-only numeric digit stays dark.
        assert all(command.state in {0, 1} for command in frame)
        assert all(command.transition_ms == (0 if command.element_id == BUTTON_DIGIT_ELEMENTS[7][1] else 180)
                   for command in frame)
        assert h.app.led.exhibition_effects.effect == "idle"
        assert h.stand.panel_snapshot()["physical_lighting"] == h.app.led.output.snapshot()
        await h.done()
        assert h.app._active_audio["stand"]["content_id"] == section
        assert actual_lit(h) == chooser_lights(up_buttons)
        old = dict(h.app._active_audio["stand"])
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.app._active_audio["stand"] == old
        await h.harness.advance(3.)
        assert actual_lit(h) == chooser_lights(up_buttons)
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is None and not h.app._active_audio
        assert not actual_lit(h)
        await h.done(old)
        await h.harness.advance(3.)
        assert h.state is None and not h.app._active_audio and not actual_lit(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("root_button", [2, 3, 7])
async def test_start_button_and_fast_back_during_pickup_section_do_not_revive_old_menu_lights(tmp_path, root_button):
    h = buffered_stand(tmp_path)
    try:
        await silent_entry(h, use_start=True)
        await h.key(root_button)
        mode = h.state.mode
        await h.harness.advance(.8)
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
        await h.done()
        old = dict(h.app._active_audio["stand"])
        await h.key(7)  # Child changes their mind during the first full menu narration.
        assert h.state.mode == "root_menu"
        current = dict(h.app._active_audio["stand"])
        assert current["content_id"] == "SECTION_ROOT"
        # The root title owns no numbered cues. Its measured listing starts next.
        assert h.state.root_listing_pending and not actual_lit(h)
        await h.done(old)
        assert h.app._active_audio["stand"] == current and not actual_lit(h)
        await h.done(current)
        assert h.state.active_audio_id == "PHRASE_008"
        await h.done()
        root_frame = h.app.led.output.snapshot()
        assert all(root_frame[str(element)] for element in BUTTON_FILL_ELEMENTS.values())
        await h.done(old)
        assert h.app.led.output.snapshot() == root_frame
        if root_button == 7:
            # Preserve the existing back7 bounce guard; it is outside this fix.
            assert (await h.key(7))["reason"] == "submenu_back_bounce_ignored"
            assert h.state.mode == "root_menu" and h.app.led.output.snapshot() == root_frame
            await h.harness.advance(.7)
        await h.key(root_button)
        assert h.state.mode == mode and h.state.audio_open
        assert actual_lit(h) == chooser_lights(h.state.scene_menu_descriptor["buttons"])
        assert h.app.led.exhibition_effects.effect == "idle"
        await h.harness.advance(3.)
        assert actual_lit(h) == chooser_lights(h.state.scene_menu_descriptor["buttons"])
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is None and not h.app._active_audio and not actual_lit(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
@pytest.mark.parametrize("root_button,mode", [(None, "menu_ready"), (5, "wellbeing_check")])
async def test_pickup_in_root_or_local_help_keeps_its_controls_and_hangup_clears_them(
        tmp_path, identity, root_button, mode):
    h = buffered_stand(tmp_path, identity=identity)
    try:
        await silent_entry(h, identity=identity)
        if root_button is not None:
            await h.key(root_button)
        assert h.state.mode == mode
        identity_before = (h.state.profile_ref, h.state.identity_request_id)
        enabled = h.stand.panel_snapshot()["session"]["enabled_buttons"]
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.state.mode == mode and h.state.audio_open
        assert (h.state.profile_ref, h.state.identity_request_id) == identity_before
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == (
            enabled if root_button is None else [7])
        assert h.app.led.exhibition_effects.breathing_phase != "handset_required"
        if root_button is None:
            assert actual_lit(h) == {13, 14}
            await h.harness.advance(.38)
            assert all(h.app.led.output.snapshot()[str(element)] for element in BUTTON_FILL_ELEMENTS.values())
        assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
        await h.done()
        if root_button is None:
            assert h.app._active_audio["stand"]["content_id"] == "SECTION_ROOT"
        assert h.app._active_audio
        old = dict(h.app._active_audio["stand"])
        await h.simulator.action({"action": "handset", "state": "down"})
        await h.done(old)
        assert h.state is None and not h.app._active_audio and not actual_lit(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
@pytest.mark.parametrize("root_button,mode", [(4, "support_menu"), (6, "bear_dialogue")])
async def test_pickup_for_ask_or_talk_keeps_its_invitation_and_hangup_revokes_old_audio(
        tmp_path, identity, root_button, mode):
    h = buffered_stand(tmp_path, identity=identity)
    try:
        await silent_entry(h, identity=identity)
        await h.key(root_button)
        assert h.state.mode == "awaiting_handset" and h.state.pending_mode == mode
        ring = dict(h.app._active_audio["stand"])
        assert ring["content_id"] == "RINGTONE"
        await h.harness.advance(.8)
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.state.mode == "awaiting_handset" and h.state.pending_mode == mode
        welcome = dict(h.app._active_audio["stand"])
        assert welcome == ring
        await h.done(dict(ring, playback_id="superseded"))
        assert h.app._active_audio["stand"] == welcome and h.state.mode == "awaiting_handset"
        await h.done(welcome)
        assert h.state.mode == mode and h.state.audio_open and h.state.pending_mode is None
        assert h.app.led.exhibition_effects.breathing_phase != "handset_required"
        current = dict(h.app._active_audio["stand"])
        assert current["content_id"] != "RINGTONE" and current["content_id"] != "WELCOME_RING"
        assert h.app._active_audio["stand"] == current and h.state.mode == mode
        await h.simulator.action({"action": "handset", "state": "down"})
        await h.done(current)
        await h.harness.advance(3.)
        assert h.state is None and not h.app._active_audio and not actual_lit(h)
    finally:
        await h.close()


@pytest.mark.parametrize("reason", ["panel_handset_lifted", "voice_open_activity", "typed_menu_after_handset"])
def test_same_descriptor_pickup_reasons_request_one_fresh_page_without_reentering_the_scene(reason):
    """Pure state contract for legacy/non-panel branches, not a physical UI claim."""
    runtime = CanonicalRuntime(exhibition_mode=True)
    runtime.menu_voice_capable = True
    runtime.day_menu_items = lambda _sid: (("schedule", "Расписание"), ("date", "Дата"), ("weather", "Погода"))
    state = CanonicalState("pickup-unit", mode="schedule_weather", handset="down", silent_mode=True)
    runtime._prepare_scene_menu(state, [], "button_mode")
    page, generation = dict(state.scene_menu_descriptor), state.scene_menu_generation
    state.handset, state.silent_mode = "up", False
    effects = runtime._prepare_scene_menu(state, [{"type": "capture_open"}], reason)
    assert [effect["descriptor"] for effect in effects if effect["type"] == "scene_menu_page"] == [page]
    assert [effect["transition_ms"] for effect in effects if effect["type"] == "scene_menu_page"] == [180]
    assert state.scene_menu_descriptor == page and state.scene_menu_generation == generation
    assert [effect["content_id"] for effect in effects if effect["type"] == "dialogue_prompt"] == ["SECTION_DAY"]
