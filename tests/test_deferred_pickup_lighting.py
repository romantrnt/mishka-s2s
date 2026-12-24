"""Deterministic fake-time tests for unified organic deferred pickup ritual.

Verifies that lifting the handset after any silent selection runs the EXACT same
7-stage welcoming pickup wave (1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7, 840 ms) and warm
full-panel hold (all 18 channels lit) as an ordinary handset lift from idle —
never dropping back into silent breathing digit 6, never flashing a too-fast
360 ms blip, never starting a second ring, and transitioning smoothly into the
chosen mode once the current ring strike (min 1200 ms post-lift) finishes.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.domain import Event
from app.foundation.handset_ring import (
    ATTACK,
    MIN_POST_LIFT_FRAMES,
    RATE,
    STRIDE,
    STRIKE_END,
    STRIKE_FADE_MS,
)
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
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


@pytest.mark.parametrize("delay_before_lift_s", [0.05, 1.97, 3.80])
async def test_quiet_button_6_matches_normal_pickup_wave_and_never_reenters_silent_six(
    tmp_path, delay_before_lift_s
):
    """Lifting during active RINGTONE immediately recognizes pickup, keeps the
    existing RINGTONE (no second ring), runs the EXACT same 7-stage button wave
    (1..7, 840 ms) into full-panel warm wave_hold as normal pickup, NEVER shows
    breathing digit 6 ({2, 4}) or a dark drop between lift and Talk, and opens
    Talk seamlessly on the exact matching RINGTONE completion.
    """
    from app.foundation.lighting import READINESS_WAVE_GROUPS
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        assert h.state.mode == "awaiting_handset"
        assert h.state.pending_mode == "bear_dialogue"
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE"

        await advance(delay_before_lift_s)
        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert h.state.handset == "up" and not h.state.silent_mode
        assert h.state.pickup_ring_pending is True
        assert lease(h) == ring
        assert not any(e.get("type") == "play_asset" for e in h.app.last_canonical_effects)
        assert h.stand.panel_snapshot()["canonical_state"]["ring_phase"] == "finishing"

        # Exact 7-stage welcoming wave (1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7, 120 ms each = 840 ms),
        # identical to normal handset lift from idle.
        for idx, group in enumerate(READINESS_WAVE_GROUPS):
            assert wire.snapshot() == set(group), f"stage {idx} mismatch: {wire.snapshot()}"
            assert h.stand.panel_snapshot()["lighting_effects"]["phase"] != "handset_required"
            await advance(0.12)

        # At 840 ms, wave lands on warm full-panel wave_hold (all 18 elements lit)
        # and stays warmly lit throughout the remaining ring — NEVER dropping back
        # to silent breathing digit 6 ({2, 4}), {2}, {3, 4} alone, or dark {}.
        for step in range(12):
            snap = wire.snapshot()
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert snap == set(range(18)), f"unexpected hold frame at step {step}: {snap}"
            assert fx["effect"] == "wave_hold" and fx["phase"] != "handset_required"
            assert h.state.pickup_ring_pending is True
            await advance(0.10)

        # Foreign / stale callbacks cannot prematurely enter Talk.
        for bad in (dict(ring, playback_lease="stale"), dict(ring, content_id="WELCOME_RING")):
            assert (await h.done(bad))["reason"] == "stale_exhibition_audio_completion"
            assert (await audio_failed(h, bad))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.pickup_ring_pending is True and lease(h) == ring

        # Exact matching RINGTONE completion opens Talk smoothly from warm hold.
        done = await h.done(ring)
        assert done["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        fx_talk = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_talk["effect"] == "steady" and fx_talk["phase"] in {"preparing", "output"}
        assert set(fx_talk["breathing_elements"]) == set(BUTTON_FILL_ELEMENTS.values())
        assert fx_talk["breathing_base_elements"] == [PICTOGRAM_ELEMENTS[6]]

        # Duplicate completion of the ended ring cannot disturb Talk.
        intro = lease(h)
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == intro and h.state.mode == "bear_dialogue"


@pytest.mark.parametrize("cancel_at_s", [0.10, 0.25, 0.60])
async def test_handset_down_mid_transition_clears_all_lights_and_allows_clean_reentry(
    tmp_path, cancel_at_s
):
    """Hanging up mid-wave or during the finishing bridge clears all 18 channels dark,
    rejects late callbacks, and lets a fresh silent-entry + pickup succeed.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        await advance(cancel_at_s)
        assert wire.snapshot()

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

        # Re-entry works cleanly without leaked white bear or stale state.
        await tap(6, 5.2)
        await advance(0.82)
        assert h.state.mode == "menu_ready" and h.state.silent_mode
        await tap(6)
        ring2 = lease(h)
        assert h.state.mode == "awaiting_handset" and ring2["content_id"] == "RINGTONE"
        await edge(0, False)
        assert h.state.pickup_ring_pending and lease(h) == ring2
        await advance(0.86)
        assert wire.snapshot() == set(range(18))
        await h.done(ring2)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"


@pytest.mark.parametrize("cancel_at_s", [0.10, 0.45])
async def test_back_button_7_during_pickup_ring_stays_handset_up_and_cancels_cleanly(
    tmp_path, cancel_at_s
):
    """Pressing Back (7) during or after the pickup wave while finishing the ring
    cancels cleanly into the active UP-handset source menu (never back to silent mode).
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        assert h.state.pickup_ring_pending and h.state.handset == "up"
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode in {"root_menu", "menu_ready"} and h.state.handset == "up"
        assert not h.state.silent_mode and not h.state.pickup_ring_pending
        assert "speech" in h.state.expected_inputs
        assert not h.app.led.exhibition_effects.pickup_active
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.mode in {"root_menu", "menu_ready"}

    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        assert h.state.pickup_ring_pending and h.state.handset == "up"
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode == "fixed_story_menu" and h.state.handset == "up"
        assert not h.state.silent_mode and not h.state.pickup_ring_pending
        assert lease(h).get("content_id") != "RINGTONE"
        assert not h.app.led.exhibition_effects.pickup_active
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"


@pytest.mark.parametrize("stop_at,expect_total,expect_settle", [
    # Pre-attack (<100 ms): finishes Strike 0 cleanly through STRIKE_END (2.60 s)
    (1, STRIKE_END, 0),
    # Early mid-strike (~0.10 s): finishes Strike 0 through STRIKE_END (2.60 s), NOT 4.0 s
    (ATTACK + 1, STRIKE_END, 0),
    # Mid-strike (~1.20 s): finishes Strike 0 naturally at STRIKE_END (1.40 s remaining >= 1.20 s)
    (52920, STRIKE_END, 0),
    # Late decay (~1.97 s): glides MIN_POST_LIFT_FRAMES (1.20 s) so full 840 ms wave + 360 ms bloom complete
    (86877, None, 0),
    # Very late decay (~2.38 s): glides MIN_POST_LIFT_FRAMES (1.20 s), still before Strike 1
    (105000, None, 0),
    # Silent inter-strike gap (~3.17 s): stops strictly before Strike 1 attack + pads settle to 1.20 s
    (140000, STRIDE + ATTACK, None),
    # Right before Strike 1 (~4.25 s): stops strictly before Strike 1 attack + pads settle to 1.20 s
    (STRIDE + 1000, STRIDE + ATTACK, None),
])
async def test_real_ring_pcm_finishes_natural_strike_without_dead_tail_or_second_strike(
    tmp_path, monkeypatch, stop_at, expect_total, expect_settle
):
    """End-to-end HID + real ringtone.wav RingOutput + SoundDevicePlaybackController + UART."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        # Exercise the actual queued-to-playing transition deterministically;
        # ring identity remains immutable while the producer begins PCM.
        admit_pcm=asyncio.Event()
        if stop_at==1:
            play_asset=h.stand._play_asset_audio
            async def delayed_asset(*args,**kwargs):
                await admit_pcm.wait()
                return await play_asset(*args,**kwargs)
            monkeypatch.setattr(h.stand,"_play_asset_audio",delayed_asset)
        else:
            admit_pcm.set()
        speaker, tasks, wire = connect(h, monkeypatch, stop_at)
        fields=("content_id","token","playback_id","playback_lease","generation","timeout_s")
        def owner(value):
            return tuple(value[key] for key in fields)
        try:
            await tap(6)
            ring = lease(h)
            assert ring["content_id"] == "RINGTONE"
            assert ring["status"] in {"queued","playing"}
            if stop_at==1:
                assert ring["status"]=="queued"
            admit_pcm.set()
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            cursor = speaker.total
            await edge(0, False)
            assert h.state.handset == "up" and h.state.pickup_ring_pending
            assert owner(lease(h))==owner(ring) and lease(h)["status"]=="playing"
            assert wire.snapshot() == {14, 15}
            await advance(0.12)
            assert wire.snapshot() == {12, 13}
            await advance(0.74)
            assert wire.snapshot() == set(range(18))
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["effect"] == "wave_hold" and fx["phase"] != "handset_required"
            assert owner(lease(h))==owner(ring) and lease(h)["status"]=="playing"
            assert speaker.total==cursor and len(speaker.starts)==1
            assert not speaker.aborted and not speaker.drained
        finally:
            admit_pcm.set()
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(speaker.starts) == 1 and speaker.drained == 1 and not speaker.aborted
        stats = h.stand.panel_snapshot()["ring_output"]
        assert stats["kind"] == "invitation" and stats["index"] == 1
        assert stats["lift_frame"] == cursor
        if expect_total is None:
            want_audio = cursor + MIN_POST_LIFT_FRAMES
            assert stats["frames"] == want_audio
            assert speaker.total == want_audio
        elif expect_settle is None:
            # Stopped strictly before Strike 1 attack; zero-padded settle covers shortfall.
            assert stats["frames"] == expect_total
            assert stats["settle_frames"] == MIN_POST_LIFT_FRAMES - (expect_total - cursor)
            assert stats["settle_frames"] > 0
            assert speaker.total == expect_total + stats["settle_frames"]
        else:
            assert stats["frames"] == expect_total
            assert speaker.total == expect_total
            assert stats["settle_frames"] == 0
        # Smooth tail taper applied when finishing audio frames.
        max_fade = round(RATE * STRIKE_FADE_MS / 1000.0)
        assert 0 < stats["fade_frames"] <= max_fade
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        successor=lease(h)
        assert successor["content_id"]=="DIALOGUE_INTRO"
        assert successor["playback_id"]!=ring["playback_id"]
        assert successor["playback_lease"]!=ring["playback_lease"]


@pytest.mark.parametrize("terminal", ["done", "fail"])
async def test_previously_finished_ring_plays_one_crisp_welcome_strike_and_enters_talk(
    tmp_path, monkeypatch, terminal
):
    """When RINGTONE already finished or failed while on-hook, lifting plays ONE
    crisp WELCOME_RING strike (STRIKE_END = 2.60 s) with the exact same 7-stage
    pickup wave -> warm full-panel hold as normal pickup, then enters Talk.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        result = await (h.done(ring) if terminal == "done" else audio_failed(h, ring))
        assert result["reason"] == ("handset_ring_finished" if terminal == "done" else "handset_ring_failed")
        assert h.state.mode == "awaiting_handset" and not lease(h)

        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert h.state.handset == "up" and h.state.pickup_ring_pending
        welcome = lease(h)
        assert welcome["content_id"] == "WELCOME_RING"
        assert h.stand.panel_snapshot()["canonical_state"]["ring_phase"] == "joining"
        assert wire.snapshot() == {14, 15}

        await advance(0.86)
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "wave_hold"
        assert wire.snapshot() == set(range(18))

        done = await h.done(welcome)
        assert done["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"


@pytest.mark.parametrize("route,expected_audio", [((), "SECTION_ROOT"), ((2,), "MENU_FIXED_STORY")])
async def test_normal_menu_pickup_without_deferred_action_starts_ring_and_wave_together(
    tmp_path, monkeypatch, route, expected_audio
):
    """Normal pickup from quiet menu without a deferred selection starts one crisp
    WELCOME_RING strike (STRIKE_END = 2.60 s) and the visible sweep together.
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
        assert len(speaker.starts) == 1 and speaker.total == STRIKE_END
        assert h.state.active_audio_id == expected_audio


@pytest.mark.parametrize("route,expected_mode", [
    ((2, 1), "fixed_story_playing"),
    ((3, 1), "personal_story_playing"),
    ((3, 6), "personal_story_theme"),
    ((4,), "support_menu"),
])
async def test_adjacent_deferred_modes_use_unified_pickup_wave_and_enter_on_ring_completion(
    tmp_path, route, expected_mode
):
    """Recorded story (2->1), authored story (3->1), own story (3->6), and clinic
    support (4) all keep the active RINGTONE, run the same 7-stage pickup wave
    into warm full-panel wave_hold as normal lift, and enter the target mode
    cleanly on matching RINGTONE completion.
    """
    async with phone(tmp_path, card=(route[0] == 3), stream=False) as (h, tap, edge, advance, events):
        if route[0] == 3:
            install_story_fixture(h)
            if route == (3, 1):
                h.app.audio._private_stream_play = None
        wire = h.stand.lighting_output.adapter.transport
        for key in route:
            await tap(key)
            await advance(0.32)
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE"

        await edge(0, False)
        assert h.state.handset == "up" and h.state.pickup_ring_pending
        assert lease(h) == ring
        assert wire.snapshot() == {14, 15}

        await advance(0.86)
        fx_hold = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_hold["effect"] == "wave_hold"
        assert wire.snapshot() == set(range(18))

        await h.done(ring)
        assert h.state.mode == expected_mode and not h.state.pickup_ring_pending
        assert h.state.active_audio_id not in ("RINGTONE", "WELCOME_RING")
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["effect"] != "wave_hold" and fx_after["phase"] != "handset_required"
        if expected_mode == "personal_story_theme":
            assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
        elif expected_mode == "fixed_story_playing":
            assert fx_after["effect"] == "wave"

        current = lease(h)
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == current and h.state.mode == expected_mode


async def test_day_deferred_mode_uses_unified_pickup_wave_then_day_answer_on_completion(tmp_path):
    """Adjacent Day selection (7->2) keeps the active RINGTONE, runs the unified
    7-stage pickup wave into warm full-panel hold, and fires day_answer + TYPED_DATE
    seamlessly on completion.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await advance(0.32)
        await tap(2)
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE" and h.state.pending_tool == "date"

        await edge(0, False)
        assert events[-1] == "pickup_ring_before_deferred_action"
        assert h.state.mode == "schedule_weather" and h.state.pickup_ring_pending
        assert lease(h) == ring
        assert wire.snapshot() == {14, 15}

        await advance(0.86)
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "wave_hold"
        assert wire.snapshot() == set(range(18))

        await h.done(ring)
        assert not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "TYPED_DATE"
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["effect"] == "breathing" and fx_after["phase"] == "day_answer"
        assert BUTTON_FILL_ELEMENTS[2] in wire.snapshot()
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.active_audio_id == "TYPED_DATE"


def _wire_states(wire):
    states = {element: 0 for element in range(18)}
    for line in wire.lines:
        assert line.endswith(b"\n") and b"\r" not in line
        element, state, duration = map(int, line[:-1].split(b","))
        assert element in states and state in (0, 1, 2) and duration >= 0
        states[element] = state
    return states


def _wire_states_with_duration(wire):
    states = {element: (0, 0) for element in range(18)}
    for line in wire.lines:
        assert line.endswith(b"\n") and b"\r" not in line
        element, state, duration = map(int, line[:-1].split(b","))
        states[element] = (state, duration)
    return {e: st for e, st in states.items() if st[0] > 0}


async def test_deferred_pickup_matches_normal_pickup_frame_by_frame_and_never_reenters_silent_six(tmp_path):
    """Frame-by-frame wire parity check in fill_color mode:
    Deferred pickup on button 6 produces the EXACT same sequence of wire states
    and transition durations as normal handset lift from idle across every 40 ms
    tick from 0.00 s to 1.80 s — never flashing a fast 360 ms blip and never
    re-entering silent breathing digit 6 ({2, 4}) before Talk opens.
    """
    p_def = tmp_path / "def6"; p_def.mkdir()
    p_norm = tmp_path / "norm"; p_norm.mkdir()

    def_frames = []
    async with fill_color_phone(p_def) as (h, tap, edge, advance, wire):
        await tap(6)
        ring = lease(h)
        await advance(0.55)
        # Confirm silent invitation is breathing digit 6 + bear before lift.
        pre_lift = _wire_states(wire)
        assert pre_lift[2] == 1 and pre_lift[4] == 1 and pre_lift[3] == 0

        await edge(0, False)
        assert h.state.pickup_ring_pending
        def_frames.append(_wire_states_with_duration(wire))
        for _ in range(45):  # 45 * 40 ms = 1.80 s
            await advance(0.04)
            frame = _wire_states_with_duration(wire)
            def_frames.append(frame)
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["phase"] != "handset_required", f"silent invitation leaked back: {fx}"
            # Silent breathing digit 6 ({2, 4}) or lone button-6 fill ({2, 3, 4}) must never
            # appear during the pickup wave/hold (stage 5 is full button 6 {2, 3, 4, 5}).
            assert set(frame.keys()) not in ({2, 4}, {2}, {3, 4}, {2, 3, 4}, set()), (
                f"illegal intermediate frame during pickup ritual: {frame}"
            )

        await h.done(ring)
        h.stand.lighting_output.flush()
        assert h.state.mode == "bear_dialogue"
        states_after = _wire_states(wire)
        assert states_after[3] == 1 and states_after[4] == 1 and states_after[5] == 0 and states_after[2] == 0

    # Replay normal pickup from idle on identical fill_color hardware adapter.
    norm_frames = []
    h2 = PanelStand(p_norm, identity=False)
    wire2 = Wire()
    adapter2 = SerialLightingAdapter("/synthetic-only", transport=wire2, digit_mode="fill_color")
    adapter2.open()
    out2 = PhysicalLightingOutput(adapter2)
    h2.stand.lighting_output = out2
    h2.app.led = UARTLEDController(None, output=out2, monotonic_now=h2.harness.clock.now, background_scheduler=False)
    h2.stand._admits_physical_users = lambda: True
    h2.stand._physical_loop = asyncio.get_running_loop()
    h2.stand._hid_generation = 1
    hid2 = KeyboardHIDInputAdapter("/synthetic-only", lambda e: h2.stand._on_physical_input(e, 1))
    hid2._known_levels.add(57); hid2._pressed.add(57)
    try:
        hid2.feed_key(57, 0, timestamp=h2.harness.clock.now())
        await settle_physical_inputs(h2.stand)
        out2.flush()
        norm_frames.append(_wire_states_with_duration(wire2))
        for _ in range(45):
            h2.harness.clock.advance(0.04)
            h2.app.led.advance_effects(h2.harness.clock.now())
            await h2.app.flush_welcome_timers()
            out2.flush()
            norm_frames.append(_wire_states_with_duration(wire2))
    finally:
        await h2.close(); out2.close(); adapter2.close()

    assert def_frames == norm_frames, "Deferred pickup wire frames diverged from normal pickup"

    # Adjacent button 1 (2 -> 1) in fill_color mode also runs full warm hold then enters story.
    p_story = tmp_path / "story"; p_story.mkdir()
    async with fill_color_phone(p_story) as (h, tap, edge, advance, wire):
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        await advance(0.86)
        assert _wire_states(wire) == {e: 1 for e in range(18)}
        await h.done(ring)
        assert h.state.mode == "fixed_story_playing"


async def test_ringtone_finishes_cleanly_before_first_reply_stream_on_physical_speaker(
    tmp_path, monkeypatch
):
    """On physical speaker (SoundDevicePlaybackController), RINGTONE finishes its
    current strike and closes stream #1 strictly before DIALOGUE_INTRO opens
    stream #2 — zero overlap and zero second ring.
    """
    import sys
    import threading
    from types import SimpleNamespace
    from app.foundation.stand import HeadlessAudioOutput, _HeadlessTurnTakingPlaybackController

    timeline: list[tuple[str, int]] = []
    open_streams = 0
    max_open = 0
    stream_seq = 0
    first_reached = threading.Event()
    release_first = threading.Event()
    second_done = threading.Event()

    class TrackingStream:
        def __init__(self, idx: int):
            self.idx = idx
            self.total = 0
            self.drained = False
            self.aborted = False

        def start(self):
            timeline.append(("start", self.idx))

        def write(self, pcm):
            self.total += len(pcm)
            if self.idx == 1 and self.total >= 52920 and not first_reached.is_set():
                first_reached.set()
                assert release_first.wait(5)

        def stop(self):
            self.drained = True
            timeline.append(("drain", self.idx))

        def abort(self):
            self.aborted = True
            timeline.append(("abort", self.idx))

        def close(self):
            nonlocal open_streams
            open_streams -= 1
            timeline.append(("close", self.idx))
            if self.idx == 2:
                second_done.set()

    streams: list[TrackingStream] = []

    def open_stream(*, samplerate, channels, **kw):
        nonlocal open_streams, max_open, stream_seq
        stream_seq += 1
        open_streams += 1
        max_open = max(max_open, open_streams)
        s = TrackingStream(stream_seq)
        streams.append(s)
        timeline.append(("open", stream_seq))
        return s

    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        sd = SimpleNamespace(
            __spec__="synthetic",
            OutputStream=open_stream,
            query_devices=lambda *_: dict(max_output_channels=1),
        )
        monkeypatch.setitem(sys.modules, "sounddevice", sd)
        stand = h.stand
        stand.hardware_mode = "physical"
        stand.playback = _HeadlessTurnTakingPlaybackController(
            "synthetic", stand._headless_output_started, stand._headless_output_finished
        )
        transport = HeadlessAudioOutput()
        transport.on_cancel = lambda _: stand._cancel_response_audio()
        transport.on_asset_play = stand._headless_asset_play
        transport.on_pcm_play = stand._headless_pcm_play
        monkeypatch.setattr(h.app, "audio", transport)
        monkeypatch.setattr(stand, "audio_output", transport)

        tasks = set()
        try:
            await tap(6)
            tasks.update(stand._response_audio_tasks)
            assert await asyncio.to_thread(first_reached.wait, 2)
            await edge(0, False)
            tasks.update(stand._response_audio_tasks)
            assert h.state.handset == "up" and h.state.pickup_ring_pending
            assert h.state.active_audio_id == "RINGTONE"
            assert open_streams == 1 and len(streams) == 1
        finally:
            release_first.set()
        assert await asyncio.to_thread(second_done.wait, 5)
        tasks.update(stand._response_audio_tasks)
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)

        assert max_open == 1, f"streams overlapped: {timeline}"
        assert len(streams) == 2, f"expected RINGTONE + DIALOGUE_INTRO only: {timeline}"
        assert streams[0].total == STRIKE_END
        assert streams[0].drained and not streams[0].aborted
        assert streams[1].drained and not streams[1].aborted
        assert timeline.index(("close", 1)) < timeline.index(("open", 2)), timeline
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
