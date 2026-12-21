"""Deterministic fake-time tests for deferred pickup lighting and ring completion.

Covers quiet Home button 6 -> RINGTONE -> HandsetLifted (including the observed
2.870 s wait between lift and matching RINGTONE AudioCompleted) plus adjacent
deferred modes and ordinary non-deferred menu pickup.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.domain import Event
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
    BUTTON_WAVE_ELEMENTS,
    PICTOGRAM_ELEMENTS,
    PhysicalLightingOutput,
    SerialLightingAdapter,
)
from app.foundation.stand import UARTLEDController
from test_handset_ring_output import connect, install_story_fixture
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire
from test_panel_session_actions import PanelStand
from test_pickup_owner_page_two import lease, phone


pytestmark = pytest.mark.asyncio


async def audio_failed(h, ring_lease):
    payload = {**ring_lease, "response_id": ring_lease["content_id"]}
    seq = h.stand._audio_event_sequence + 1
    h.stand._audio_event_sequence = seq
    now = h.harness.clock.now()
    result = await h.app.receive_async(
        Event("AudioFailed", "stand", seq, now, "simulator_audio", payload, f"simulator-audio:{seq}", now)
    )
    h.stand._collect_events()
    return result


@asynccontextmanager
async def fill_color_phone(tmp_path):
    """Quiet-entry physical-adapter stand with fill_color wire projection."""
    h = PanelStand(tmp_path, identity=False)
    stand, clock = h.stand, h.harness.clock
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire, digit_mode="fill_color")
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    stand.lighting_output = out
    h.app.led = UARTLEDController(None, output=out, monotonic_now=clock.now, background_scheduler=False)
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter("/synthetic-only", lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)

    async def edge(key, down):
        hid.feed_key(key + 1 if key else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)
        out.flush()

    async def advance(seconds):
        end = clock.now() + seconds
        while clock.now() < end - 1e-8:
            clock.advance(min(0.05, end - clock.now()))
            h.app.led.advance_effects(clock.now())
            await h.app.flush_welcome_timers()
            await h.app.flush_silent_hold_timers()
            await h.app.flush_game_timers()
        out.flush()

    async def tap(key, duration=0.08):
        await edge(key, True)
        await advance(duration)
        await edge(key, False)

    try:
        await tap(6, 5.2)
        assert h.state.mode == "menu_ready"
        await advance(0.82)
        yield h, tap, edge, advance, wire
    finally:
        await h.close()
        out.close()
        adapter.close()


@pytest.mark.parametrize("remaining_s", [3.88, 2.870, 0.90])
async def test_quiet_button_6_sustains_acknowledgement_past_360ms_until_ring_completes(
    tmp_path, remaining_s
):
    """Early and middle pickups (including the 2.870 s log window) keep durable
    lit acknowledgement past 360 ms, never start a second ring, and enter Talk
    immediately on matching completion.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        assert h.state.mode == "awaiting_handset"
        assert h.state.pending_mode == "bear_dialogue"
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE"

        # Physical lift while RINGTONE is already running.
        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert lease(h) == ring
        assert h.state.pickup_ring_pending and h.state.handset == "up"
        assert not any(e.get("type") == "play_asset" for e in h.app.last_canonical_effects)

        # Immediate 3-stage visible sweep: 0, 120, 240 ms.
        assert wire.snapshot() == {14, 13}
        await advance(0.12)
        assert wire.snapshot() == {10, 9}
        await advance(0.12)
        assert wire.snapshot() == {6, 3, 4, 5}

        # Past 360 ms and all the way until ringtone completion: durable lit fill + indicators,
        # never vanishing to a bare gray digit or idle dark state.
        expected_hold = set(BUTTON_WAVE_ELEMENTS[6])  # {2, 3, 4, 5}
        await advance(0.12)
        assert not h.app.led.exhibition_effects.pickup_active
        assert wire.snapshot() == expected_hold
        assert BUTTON_FILL_ELEMENTS[6] in wire.snapshot()
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["active"] is True and fx["effect"] == "wave_hold" and fx["phase"] == "handset_join"

        # Hold stays stable through the rest of the observed wait window.
        elapsed = 0.36
        for probe in (0.60, 1.50, remaining_s - 0.02):
            if probe > elapsed:
                await advance(probe - elapsed)
                elapsed = probe
                assert wire.snapshot() == expected_hold
                assert h.state.mode == "awaiting_handset" and h.state.pickup_ring_pending
                assert lease(h) == ring

        # Advance to exact completion time and deliver the matching RINGTONE completion.
        await advance(max(0.0, remaining_s - elapsed))
        done = await h.done(ring)
        h.stand.lighting_output.flush()
        assert done["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue"
        assert h.state.pending_mode is None and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        assert any(e.get("type") == "capture_open" for e in done["outputs"])
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["effect"] == "breathing" and fx_after["phase"] in {"preparing", "output"}

        # Duplicate / stale completion cannot re-enter Talk or restart DIALOGUE_INTRO.
        intro = lease(h)
        dup = await h.done(ring)
        assert dup["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == intro and h.state.mode == "bear_dialogue"


async def test_late_pickup_completing_before_360ms_enters_talk_immediately_and_hands_off_cleanly(
    tmp_path,
):
    """Late pickup where the current RINGTONE iteration finishes at 100 ms enters
    Talk immediately (no extra hold) and hands off to Talk breathing at 360 ms.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert wire.snapshot() == {14, 13}

        await advance(0.10)
        done = await h.done(ring)
        h.stand.lighting_output.flush()
        assert done["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"

        # Sweep finishes its remaining frames and lands on BEAR_DIALOGUE breathing, not wave_hold.
        await advance(0.30)
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}


async def test_matching_ring_failure_vs_stale_callbacks_preserves_durable_light_then_enters_once(
    tmp_path,
):
    """Stale callbacks (wrong lease, playback_id, or WELCOME_RING) leave durable
    light and waiting state intact; matching AudioFailed enters Talk exactly once.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        await advance(0.50)

        expected_hold = set(BUTTON_WAVE_ELEMENTS[6])
        assert wire.snapshot() == expected_hold

        # Stale AudioCompleted and AudioFailed callbacks must not consume the wait or break light.
        for bad in (
            dict(ring, playback_lease="stale-lease"),
            dict(ring, playback_id="stale-playback-id"),
            dict(ring, content_id="WELCOME_RING"),
        ):
            r_done = await h.done(bad)
            assert r_done["reason"] == "stale_exhibition_audio_completion"
            assert h.state.mode == "awaiting_handset" and h.state.pickup_ring_pending
            assert lease(h) == ring
            assert wire.snapshot() == expected_hold

            r_fail = await audio_failed(h, bad)
            assert r_fail["reason"] == "stale_exhibition_audio_completion"
            assert h.state.mode == "awaiting_handset" and h.state.pickup_ring_pending
            assert lease(h) == ring
            assert wire.snapshot() == expected_hold

        # Matching AudioFailed enters Talk exactly once and hands off lighting.
        failed = await audio_failed(h, ring)
        h.stand.lighting_output.flush()
        assert failed["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}

        # A late AudioCompleted with the original ring lease cannot re-enter.
        intro = lease(h)
        late = await h.done(ring)
        assert late["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == intro and h.state.mode == "bear_dialogue"


@pytest.mark.parametrize("cancel_at_s", [0.10, 1.50])
async def test_handset_down_cancellation_during_sweep_or_sustained_hold_clears_all_lights(
    tmp_path, cancel_at_s
):
    """Hanging up either mid-sweep (100 ms) or during sustained hold (1.5 s)
    cancels the ring, clears all 18 channels dark, and rejects late callbacks.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        await advance(cancel_at_s)
        assert wire.snapshot()  # lit before hangup (either sweep or sustained hold)

        await edge(0, True)
        assert h.state is None
        assert not lease(h)
        assert wire.snapshot() == set()
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["active"] is False and fx["effect"] == "idle"

        # Late completion/failure after hangup cannot enter Talk or relight LEDs.
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert (await audio_failed(h, ring))["reason"] == "stale_exhibition_audio_completion"
        await advance(0.50)
        assert h.state is None and wire.snapshot() == set()


@pytest.mark.parametrize("cancel_at_s", [0.10, 1.20])
async def test_back_button_7_during_sweep_or_sustained_hold_cancels_cleanly(
    tmp_path, cancel_at_s
):
    """Pressing Back (7) during deferred pickup wait cancels cleanly (both Home and submenu)."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode == "menu_ready" and not h.state.pickup_ring_pending
        assert lease(h).get("content_id") == "SECTION_ROOT"
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] != "wave_hold" and fx["phase"] != "handset_join"
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.mode == "menu_ready"

    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode == "fixed_story_menu" and not h.state.pickup_ring_pending
        assert lease(h).get("content_id") != "RINGTONE"
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] != "wave_hold" and fx["phase"] != "handset_join"
        assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.mode == "fixed_story_menu"


@pytest.mark.parametrize("stop_at,expected_frames", [
    (4411, 176400),        # Early pickup right after first strike attack (~3.90 s left)
    (49833, 176400),       # Observed middle pickup (~2.870 s left, 19:41:11.282 -> 19:41:14.152)
    (176399, 176400),      # Late pickup at very end of strike 1
    (178000, None),        # Late pickup in silence gap after strike 1 (stops immediately)
])
async def test_real_ring_pcm_boundaries_keep_single_ring_and_durable_light(
    tmp_path, monkeypatch, stop_at, expected_frames
):
    """End-to-end HID + real ringtone.wav RingOutput + UART wire for early/middle/late pickup."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, stop_at)
        try:
            await tap(6)
            ring = lease(h)
            assert ring["content_id"] == "RINGTONE"
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            cursor = speaker.total
            await edge(0, False)
            assert lease(h) == ring and h.state.pickup_ring_pending
            assert wire.snapshot() == {14, 13}
            await advance(0.12)
            assert wire.snapshot() == {10, 9}
            await advance(0.12)
            assert wire.snapshot() == {6, 3, 4, 5}
            await advance(0.12)
            assert not h.app.led.exhibition_effects.pickup_active
            assert wire.snapshot() == set(BUTTON_WAVE_ELEMENTS[6])
            await advance(1.00)
            assert wire.snapshot() == set(BUTTON_WAVE_ELEMENTS[6])
        finally:
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(tasks) == len(speaker.starts) == speaker.drained == 1 and not speaker.aborted
        assert speaker.total == (cursor if expected_frames is None else expected_frames)
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}


@pytest.mark.parametrize("terminal", ["done", "fail"])
async def test_previously_finished_ring_enters_talk_immediately_without_second_ring_or_hold(
    tmp_path, terminal
):
    """When RINGTONE already finished or failed while on-hook, lifting enters Talk
    immediately with zero new ring, runs the 360 ms sweep, and lands on Talk breathing.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        result = await (h.done(ring) if terminal == "done" else audio_failed(h, ring))
        assert result["reason"] == ("handset_ring_finished" if terminal == "done" else "handset_ring_failed")
        assert h.state.mode == "awaiting_handset" and not lease(h)

        await edge(0, False)
        assert events[-1] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert not any(e.get("type") == "play_asset" for e in h.app.last_canonical_effects)
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        assert wire.snapshot() == {14, 13}

        await advance(0.37)
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}


@pytest.mark.parametrize("route,expected_audio", [((), "SECTION_ROOT"), ((2,), "MENU_FIXED_STORY")])
async def test_normal_menu_pickup_without_deferred_action_starts_ring_and_wave_together(
    tmp_path, monkeypatch, route, expected_audio
):
    """Normal pickup from quiet menu without a deferred selection starts WELCOME_RING
    and the visible sweep together, then restores lit menu lights (not gray, not wave_hold).
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, 20000)
        for key in route:
            await tap(key)
            await advance(0.25)
        try:
            await edge(0, False)
            assert events[-1] == "panel_handset_lifted"
            assert wire.snapshot() == {14, 13}
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            assert lease(h)["content_id"] == "WELCOME_RING" and h.state.pickup_ring_pending
            await advance(0.37)
            assert not h.app.led.exhibition_effects.pickup_active
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["effect"] != "wave_hold"
            assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()
        finally:
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(speaker.starts) == 1 and h.state.active_audio_id == expected_audio


@pytest.mark.parametrize("route,button,expected_mode,expected_hold", [
    ((2, 1), 1, "fixed_story_playing", {BUTTON_FILL_ELEMENTS[1], BUTTON_DIGIT_ELEMENTS[1][1], PICTOGRAM_ELEMENTS[6]}),
    ((3, 6), 6, "personal_story_theme", set(BUTTON_WAVE_ELEMENTS[6])),
    ((4,), 4, "support_menu", {BUTTON_FILL_ELEMENTS[4], BUTTON_DIGIT_ELEMENTS[4][1], PICTOGRAM_ELEMENTS[6]}),
])
async def test_adjacent_deferred_modes_sustain_durable_light_past_360ms_then_enter_cleanly(
    tmp_path, route, button, expected_mode, expected_hold
):
    """Recorded story (2->1), own story (3->6), and clinic support (4) all keep
    durable lit fills past 360 ms during RINGTONE and transition cleanly on completion.
    """
    async with phone(tmp_path, card=(route[0] == 3), stream=False) as (h, tap, edge, advance, events):
        if route[0] == 3:
            install_story_fixture(h)
        wire = h.stand.lighting_output.adapter.transport
        for key in route:
            await tap(key)
            await advance(0.32)
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE"

        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert lease(h) == ring and h.state.pickup_ring_pending
        assert wire.snapshot() == {14, 13}

        await advance(0.36)
        assert not h.app.led.exhibition_effects.pickup_active
        assert wire.snapshot() == expected_hold
        assert BUTTON_FILL_ELEMENTS[button] in wire.snapshot()
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["active"] is True and fx["effect"] == "wave_hold" and fx["phase"] == "handset_join"

        await advance(2.50)
        assert wire.snapshot() == expected_hold and lease(h) == ring

        await h.done(ring)
        h.stand.lighting_output.flush()
        assert h.state.mode == expected_mode and not h.state.pickup_ring_pending
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["phase"] != "handset_join"
        if expected_mode == "personal_story_theme":
            assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
            assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()
        elif expected_mode == "fixed_story_playing":
            assert fx_after["effect"] == "wave"
        elif expected_mode == "support_menu":
            assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()


async def test_day_deferred_mode_hands_off_to_day_answer_breathing_after_360ms(tmp_path):
    """Adjacent Day selection (7->2) hands off after 360 ms to active day_answer breathing."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await advance(0.32)
        await tap(2)
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE" and h.state.pending_tool == "date"

        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert wire.snapshot() == {14, 13}
        await advance(0.36)
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] == "day_answer"
        assert BUTTON_FILL_ELEMENTS[2] in wire.snapshot()

        await advance(1.20)
        await h.done(ring)
        assert h.state.mode == "schedule_weather" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "TYPED_DATE"


def _wire_states(wire):
    states = {element: 0 for element in range(18)}
    for line in wire.lines:
        assert line.endswith(b"\n") and b"\r" not in line
        element, state, duration = map(int, line[:-1].split(b","))
        assert element in states and state in (0, 1, 2) and duration >= 0
        states[element] = state
    return states


async def test_fill_color_wire_encoding_for_sustained_pickup_hold(tmp_path):
    """Sustained hold preserves binary logical contract and clean fill_color wire states."""
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        await advance(0.36)
        # Logical state has fill 3, digit 2, emblem 4, comp 5 all 1; all others 0.
        assert {k for k, v in h.app.led.output.snapshot().items() if v} == {"2", "3", "4", "5"}
        # Wire state in fill_color mode must have no leaked state-2 on unlit buttons.
        states = _wire_states(wire)
        assert {e: states[e] for e in (2, 3, 4, 5)} == {2: 1, 3: 1, 4: 1, 5: 1}
        assert all(states[e] == 0 for e in range(18) if e not in {2, 3, 4, 5})
        await h.done(ring)
        assert h.state.mode == "bear_dialogue"

    # Adjacent button 1 (2 -> 1) in fill_color mode: fill 14 + digit 15 + emblem 4 = 1, all else 0.
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        await advance(0.36)
        assert {k for k, v in h.app.led.output.snapshot().items() if v} == {"4", "14", "15"}
        states = _wire_states(wire)
        assert {e: states[e] for e in (4, 14, 15)} == {4: 1, 14: 1, 15: 1}
        assert all(states[e] == 0 for e in range(18) if e not in {4, 14, 15})
        await h.done(ring)
        assert h.state.mode == "fixed_story_playing"
