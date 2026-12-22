"""Deterministic fake-time tests for organic deferred pickup ritual.

Verifies quiet selection -> RINGTONE -> HandsetLifted across early/mid/late/tail/gap
and post-ring pickups, coordinated handset_join wave -> destination-aligned breathing
bridge (zero white bear, zero dark drop), Back-7 cancellation keeping handset up,
hangup abort, adjacent deferred modes, fill_color wire encoding, and non-overlapping
physical OutputStream handoff.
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
async def test_quiet_button_6_finishes_current_ring_organically_with_breathing_bridge(
    tmp_path, delay_before_lift_s
):
    """Lifting during active RINGTONE immediately recognizes pickup, keeps the
    existing RINGTONE (no second ring), runs the 360 ms sweep straight into warm
    BEAR_DIALOGUE breathing ({3, 4} without white digit 6 or dark gap), and opens
    Talk seamlessly on the exact matching RINGTONE completion.
    """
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

        # Immediate 3-stage visible sweep: 0, 120, 240 ms.
        assert wire.snapshot() == {14, 13}
        await advance(0.12)
        assert wire.snapshot() == {10, 9}
        await advance(0.12)
        assert wire.snapshot() == {6, 3, 4, 5}

        # At 360 ms, sweep lands directly on warm BEAR_DIALOGUE preparing breathing
        # ({3, 4}), never white bear {2,3,4,5}, never dark/gray, never wave_hold.
        await advance(0.12)
        assert not h.app.led.exhibition_effects.pickup_active
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] == "preparing"
        bridge_gen = fx["generation"]

        # While finishing the ring, breathing visibly pulses (not frozen).
        await advance(0.70)
        assert wire.snapshot() == {PICTOGRAM_ELEMENTS[6]}
        assert h.state.pickup_ring_pending is True

        # Foreign / stale callbacks cannot prematurely enter Talk.
        for bad in (dict(ring, playback_lease="stale"), dict(ring, content_id="WELCOME_RING")):
            assert (await h.done(bad))["reason"] == "stale_exhibition_audio_completion"
            assert (await audio_failed(h, bad))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.pickup_ring_pending is True and lease(h) == ring

        # Exact matching RINGTONE completion opens Talk seamlessly without white bear or dark drop.
        done = await h.done(ring)
        assert done["reason"] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        fx_talk = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_talk["effect"] == "breathing" and fx_talk["phase"] in {"preparing", "output"}
        assert fx_talk["breathing_elements"] == [BUTTON_FILL_ELEMENTS[6]]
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
        await advance(0.37)
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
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
    # Exact 06:41:16.929 pickup (~1.97 s): finishes natural decay (~0.63 s remaining)
    (86877, STRIKE_END, 0),
    # Very late decay (~2.38 s): glides MIN_POST_LIFT_FRAMES (0.48 s) so light wave settles
    (105000, None, 0),
    # Silent inter-strike gap (~3.17 s): glides 0.48 s, NEVER admits Strike 1
    (140000, None, 0),
    # Right before Strike 1 (~4.25 s): stops strictly before Strike 1 attack + pads settle
    (STRIDE + 1000, STRIDE + ATTACK, None),
])
async def test_real_ring_pcm_finishes_natural_strike_without_dead_tail_or_second_strike(
    tmp_path, monkeypatch, stop_at, expect_total, expect_settle
):
    """End-to-end HID + real ringtone.wav RingOutput + SoundDevicePlaybackController + UART."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, stop_at)
        try:
            await tap(6)
            ring = lease(h)
            assert ring["content_id"] == "RINGTONE"
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            cursor = speaker.total
            await edge(0, False)
            assert h.state.handset == "up" and h.state.pickup_ring_pending
            assert lease(h) == ring
            assert wire.snapshot() == {14, 13}
            await advance(0.12)
            assert wire.snapshot() == {10, 9}
            await advance(0.12)
            assert wire.snapshot() == {6, 3, 4, 5}
            await advance(0.12)
            assert not h.app.led.exhibition_effects.pickup_active
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["effect"] == "breathing" and fx["phase"] == "preparing"
        finally:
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


@pytest.mark.parametrize("terminal", ["done", "fail"])
async def test_previously_finished_ring_plays_one_crisp_welcome_strike_and_enters_talk(
    tmp_path, monkeypatch, terminal
):
    """When RINGTONE already finished or failed while on-hook, lifting plays ONE
    crisp WELCOME_RING strike (STRIKE_END = 2.60 s) with the same coordinated
    wave -> breathing bridge, then enters Talk seamlessly.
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
        assert wire.snapshot() == {14, 13}

        await advance(0.37)
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] == "preparing"
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}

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
async def test_adjacent_deferred_modes_keep_bridge_lighting_and_enter_on_ring_completion(
    tmp_path, route, expected_mode
):
    """Recorded story (2->1), authored story (3->1), own story (3->6), and clinic
    support (4) all keep the active RINGTONE, run the 360 ms wave into warm
    breathing bridge lighting (zero white bear, zero wave_hold), and enter the
    target mode cleanly on matching RINGTONE completion.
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
        assert wire.snapshot() == {14, 13}

        await advance(0.37)
        assert not h.app.led.exhibition_effects.pickup_active
        fx_bridge = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_bridge["effect"] == "breathing" and fx_bridge["phase"] == "pickup_bridge"
        chosen_btn = route[-1]
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[chosen_btn], PICTOGRAM_ELEMENTS[6]}

        await h.done(ring)
        assert h.state.mode == expected_mode and not h.state.pickup_ring_pending
        assert h.state.active_audio_id not in ("RINGTONE", "WELCOME_RING")
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["effect"] != "wave_hold" and fx_after["phase"] != "handset_join"
        if expected_mode == "personal_story_theme":
            assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
        elif expected_mode == "fixed_story_playing":
            assert fx_after["effect"] == "wave"

        current = lease(h)
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == current and h.state.mode == expected_mode


async def test_day_deferred_mode_bridges_with_day_answer_breathing_until_ring_completion(tmp_path):
    """Adjacent Day selection (7->2) keeps the active RINGTONE, runs the 360 ms wave
    straight into day_answer breathing, and fires TYPED_DATE seamlessly on completion.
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
        assert wire.snapshot() == {14, 13}

        await advance(0.37)
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] == "day_answer"
        assert BUTTON_FILL_ELEMENTS[2] in wire.snapshot()

        await h.done(ring)
        assert not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "TYPED_DATE"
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


async def test_fill_color_wire_encoding_for_organic_deferred_pickup(tmp_path):
    """Deferred pickup in fill_color mode bridges cleanly with zero white-bear
    {2: 1, 5: 1} leakage both during the finishing ring and after entering Talk.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        assert h.state.pickup_ring_pending
        await advance(0.37)
        assert {k for k, v in h.app.led.output.snapshot().items() if v} == {"3", "4"}
        states = _wire_states(wire)
        assert states[3] == 1 and states[4] == 1 and states[5] == 0 and states[2] != 1
        assert all(states[e] == 0 for e in range(18) if e not in {2, 3, 4})

        await h.done(ring)
        assert h.state.mode == "bear_dialogue"
        states_after = _wire_states(wire)
        assert states_after[3] == 1 and states_after[4] == 1 and states_after[5] == 0 and states_after[2] != 1

    # Adjacent button 1 (2 -> 1) in fill_color mode bridges on button 1 fill + bear emblem 4.
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        await advance(0.37)
        states = _wire_states(wire)
        assert states[BUTTON_FILL_ELEMENTS[1]] == 1 and states[4] == 1
        assert states[2] != 1 and states[5] == 0 and states[15] != 1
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
            if self.idx == 1 and self.total >= 86877 and not first_reached.is_set():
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
