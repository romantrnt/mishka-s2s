"""Native-shaped HID edges and synthetic UART. No device or operator I/O."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.stand import UARTLEDController
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire
from test_panel_session_actions import PanelStand

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def native_home(tmp_path, *, lifted=False):
    h = PanelStand(tmp_path)
    stand, clock = h.stand, h.harness.clock
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire)
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    stand.lighting_output = out
    h.app.led = UARTLEDController(None, output=out, monotonic_now=clock.now, background_scheduler=False)
    h.app.audio.play_owned = lambda *args, **kwargs: None
    h.app.audio.play_pcm_stream_owned = lambda *args, **kwargs: None
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter("/synthetic-only", lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)
    presses = []
    inject = stand.inject_physical

    async def observe(payload):
        answer = await inject(payload)
        if payload["type"] == "ButtonPressed":
            presses.append((payload["_source"], answer["reason"]))
        return answer

    stand.inject_physical = observe

    async def edge(button, down):
        hid.feed_key(button + 1 if button else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)
        out.flush()

    async def advance(seconds):
        await h.harness.advance(seconds)
        await h.app.flush_silent_hold_timers()
        out.flush()

    async def tap(button, down_s=.07):
        await edge(button, True)
        await advance(down_s)
        await edge(button, False)
        await advance(.04)  # Both edges survive the HID adapter's 35 ms debounce.
        assert presses[-1][0] == "physical_hid"
        return presses[-1][1]

    try:
        await tap(6, 5.2)
        assert h.state.mode == "menu_ready"
        if lifted:
            await edge(0, False)
            if "stand" in h.app._active_audio:
                await h.done()
            assert h.state.handset == "up"
        else:
            assert h.state.handset == "down"
        yield h, wire, advance, tap
    finally:
        await h.close()
        out.close()
        adapter.close()


@pytest.mark.parametrize("lifted", [False, True])
async def test_physical_rapid_same_key_across_menu_boundary_is_not_second_selection(tmp_path, lifted):
    async with native_home(tmp_path, lifted=lifted) as (h, _, _, tap):
        await tap(1)
        assert h.state.mode == "game_menu"
        before = h.harness.clock.now()
        decision = await tap(1)
        elapsed = h.harness.clock.now() - before
        assert 0.105 < elapsed < 0.125
        assert (decision, h.state.mode) == ("button_transition_debounced", "game_menu")
        assert h.state.active_game_id is None and h.stand.operator.snapshot()["alert"] is None


async def test_open_story_menu_second_rapid_two_neither_rings_nor_flashes_fill(tmp_path):
    async with native_home(tmp_path) as (h, wire, _, tap):
        await tap(2)
        assert h.state.mode == "fixed_story_menu"
        start = len(wire.lines)
        assert await tap(2) == "button_transition_debounced"
        assert not h.state.handset_invitation and h.state.active_audio_id is None
        assert h.state.mode == "fixed_story_menu"
        # Channel 13 is button 2 fill; merely reading chooser digits can still breathe.
        assert all(tuple(map(int, row.strip().split(b",")))[:2] != (13, 1) for row in wire.lines[start:])


@pytest.mark.parametrize(("key", "wait", "game"), [
    (2, 0, "catch_light"), (1, .08, "free_lights"),
])
async def test_distinct_fast_choice_or_deliberate_later_repeat_starts_game(tmp_path, key, wait, game):
    async with native_home(tmp_path) as (h, _, advance, tap):
        await tap(1)
        await advance(wait)
        assert await tap(key) == "game_started"
        assert h.state.active_game_id == game
        assert h.stand.operator.snapshot()["alert"] is None


async def test_fast_same_physical_key_in_active_free_lights_is_not_debounced(tmp_path):
    async with native_home(tmp_path) as (h, _, advance, tap):
        await tap(1)
        await advance(.08)
        await tap(1)
        game = h.state.game_engine_state.run_id
        assert [await tap(1), await tap(1)] == ["game_free_play", "game_free_play"]
        assert h.state.game_engine_state.run_id == game
        assert h.stand.operator.snapshot()["alert"] is None


async def test_fast_seven_can_open_day_then_use_contextual_back(tmp_path):
    async with native_home(tmp_path) as (h, wire, _, tap):
        await tap(7)
        assert h.state.mode == "schedule_weather"
        assert 0 not in wire.snapshot() and 1 not in wire.snapshot()  # Back digit and its fill.
        decision = await tap(7)
        assert decision != "button_transition_debounced" and h.state.mode == "root_menu"
        assert h.stand.operator.snapshot()["alert"] is None


async def test_simulator_gesture_is_not_the_previous_native_key_bounce(tmp_path):
    async with native_home(tmp_path) as (h, _, _, tap):
        await tap(1)
        assert h.state.mode == "game_menu"
        # The simulator gesture is separately authorized, not a reader's
        # duplicate even when the previous physical edge used the same digit.
        assert (await h.key(1))["reason"] == "game_started"
        assert h.state.active_game_id == "free_lights"


async def test_a_source_label_without_reader_ownership_is_not_a_reader_key(tmp_path):
    from app.foundation.domain import Event
    async with native_home(tmp_path) as (h, _, _, tap):
        await tap(1)
        assert h.state.mode == "game_menu"
        sequence = max(h.state.last_sequence_by_source.values()) + 1
        now = h.harness.clock.now()
        result = await h.app.receive_async(Event("ButtonPressed", "stand",
            sequence, now, "physical_hid", {"button_id": 1}, "unowned-test-fixture", now))
        assert result["reason"] == "game_started" and h.state.active_game_id == "free_lights"

async def test_physical_repeat_only_follows_same_input_authority(tmp_path):
    async with native_home(tmp_path) as (h, _, advance, tap):
        assert (await h.key(1))["reason"] == "button_mode"
        await advance(.11)
        assert await tap(1) == "game_started"
        assert h.state.active_game_id == "free_lights"


async def test_new_hid_reader_can_select_immediately_after_previous_reader(tmp_path):
    async with native_home(tmp_path) as (h, _, advance, tap):
        await tap(1)
        stand = h.stand
        old = stand._hid_generation
        stand._hid_generation += 1
        new = stand._hid_generation
        await tap_old_without_replaying(stand, h, old)
        adapter = KeyboardHIDInputAdapter("/synthetic-new-reader", lambda e: stand._on_physical_input(e, new))
        try:
            adapter.feed_key(2, 1, timestamp=h.harness.clock.now())
            await settle_physical_inputs(stand)
            await advance(.07)
            adapter.feed_key(2, 0, timestamp=h.harness.clock.now())
            await settle_physical_inputs(stand)
            assert h.state.mode == "game_active" and h.state.active_game_id == "free_lights"
        finally:
            adapter.close()


async def tap_old_without_replaying(stand, h, old):
    old_adapter = KeyboardHIDInputAdapter("/synthetic-old-reader", lambda e: stand._on_physical_input(e, old))
    try:
        old_adapter.feed_key(2, 1, timestamp=h.harness.clock.now())
        await settle_physical_inputs(stand)
        assert h.state.mode == "game_menu"
    finally:
        old_adapter.close()


@pytest.mark.parametrize("boundary", ["profile_epoch", "visit_epoch"])
async def test_old_menu_repeat_provenance_does_not_cross_epoch(tmp_path, boundary):
    async with native_home(tmp_path) as (h, _, _, tap):
        await tap(1)
        epochs = (h.app._profile_context_generations if boundary == "profile_epoch"
                  else h.app._session_epochs)
        epochs["stand"] = epochs.get("stand", 0) + 1
        assert await tap(1) == "game_started"
        assert h.state.active_game_id == "free_lights"


async def test_audio_capture_only_generation_does_not_turn_physical_bounce_into_selection(tmp_path):
    async with native_home(tmp_path) as (h, _, _, tap):
        await tap(1)
        # Bump only the audio collector's generation, not HID/visit/profile.
        stand = h.stand
        stand._capture_generation = getattr(stand, "_capture_generation", 0) + 1
        assert await tap(1) == "button_transition_debounced"
        assert h.state.mode == "game_menu"


@pytest.mark.parametrize("start", [8.0, 32.0, 1000.0, 65536.0, 1e6, 1e7, 1e9])
@pytest.mark.parametrize("key, failed", [(1, False), (2, True), (3, True)])
@pytest.mark.parametrize("side", [-1, 0, 1])
async def test_native_repeat_deadline(tmp_path, start, key, failed, side):
    """Test the two nearest floats and the exact deadline, without accumulated steps."""
    import math
    from app.foundation.domain import Event

    async with native_home(tmp_path, lifted=True) as (h, wire, _, tap):
        clock = h.harness.clock
        clock.value = start
        await tap(key)
        state = h.state
        menu = {1: 'game_menu', 2: 'fixed_story_menu', 3: 'personal_story_theme'}[key]
        assert state.mode == menu and state._last_button_transition_monotonic == start
        if failed:
            lease = dict(h.app._active_audio['stand'])
            h.stand._audio_event_sequence += 1
            result = await h.app.receive_async(Event(
                'AudioFailed', 'stand', h.stand._audio_event_sequence, clock.now(), 'physical_audio',
                {**lease, 'response_id': lease['content_id'], 'error_code': 'private_pcm_failed'},
                'private-pcm:' + lease['playback_id']))
            assert result['reason'] in {'scene_menu_audio_failed', 'scene_menu_orientation_failed'}
        deadline = start + .160
        clock.value = (math.nextafter(deadline, -math.inf if side < 0 else math.inf)
                       if side else deadline)
        # The failed audio can redraw the entire chooser on the output thread.
        # Drain it before attributing any wire commands to the second press.
        h.stand.lighting_output.flush()
        cursor = len(wire.lines)
        reason = await tap(key)
        assert not h.stand.operator.snapshot()['alert']
        if side < 0:
            assert (reason, h.state.mode) == ('button_transition_debounced', menu)
            fill = {1: 14, 2: 13, 3: 10}[key]
            assert not any(line.startswith(f'{fill},1,'.encode()) for line in wire.lines[cursor:])
        else:
            assert (reason, h.state.mode) == {
                1: ('game_started', 'game_active'),
                2: ('fixed_story_started', 'fixed_story_playing'),
                3: ('personal_story_ready', 'personal_story_playing'),
            }[key]
