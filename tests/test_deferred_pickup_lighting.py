"""Deterministic fake-time tests for deferred pickup lighting and smooth ring handoff.

Covers quiet Home button 6 -> RINGTONE -> HandsetLifted (including the observed
06:41 1.97 s mid-strike pickup and early/gap/late pickups), adjacent deferred
modes, hangup mid-transition, re-entry, and ordinary non-deferred menu pickup.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.domain import Event
from app.foundation.handset_ring import PICKUP_FADE_MS, RATE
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
async def test_quiet_button_6_enters_talk_immediately_without_white_bear_or_ring_wait(
    tmp_path, delay_before_lift_s
):
    """Early, mid-strike (06:41 1.97 s), and late pickups immediately exit silent
    mode into bear_dialogue, run the 360 ms pickup wave, land directly on Talk
    breathing (never returning white bear {2,3,4,5} or old menu), and never start
    a second ring.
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
        assert events[-1] == "voice_open_pending_activity"
        assert h.state.mode == "bear_dialogue"
        assert h.state.handset == "up" and not h.state.silent_mode
        assert h.state.pending_mode is None and not h.state.pickup_ring_pending
        assert h.state.handset_invitation is None
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        assert not any(e.get("type") == "play_asset" for e in h.app.last_canonical_effects)
        assert any(e.get("type") == "welcome_ring_stop" for e in h.app.last_canonical_effects)

        # Immediate 3-stage visible sweep: 0, 120, 240 ms.
        assert wire.snapshot() == {14, 13}
        await advance(0.12)
        assert wire.snapshot() == {10, 9}
        await advance(0.12)
        assert wire.snapshot() == {6, 3, 4, 5}

        # At 360 ms, sweep lands directly on BEAR_DIALOGUE breathing ({3, 4}),
        # never restoring white bear {2, 3, 4, 5} or old quiet menu lighting.
        await advance(0.12)
        assert not h.app.led.exhibition_effects.pickup_active
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}

        # Stale completion/failure callbacks from the ended RINGTONE are ignored.
        intro = lease(h)
        for bad in (ring, dict(ring, playback_lease="stale"), dict(ring, content_id="WELCOME_RING")):
            assert (await h.done(bad))["reason"] == "stale_exhibition_audio_completion"
            assert (await audio_failed(h, bad))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == intro and h.state.mode == "bear_dialogue"


@pytest.mark.parametrize("cancel_at_s", [0.10, 0.25, 0.60])
async def test_handset_down_mid_transition_clears_all_lights_and_allows_clean_reentry(
    tmp_path, cancel_at_s
):
    """Hanging up mid-wave or right after entering clears all 18 channels dark,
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
        assert h.state.mode == "awaiting_handset" and lease(h)["content_id"] == "RINGTONE"
        await edge(0, False)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
        await advance(0.37)
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}


@pytest.mark.parametrize("cancel_at_s", [0.10, 0.45])
async def test_back_button_7_during_or_after_pickup_wave_returns_cleanly(
    tmp_path, cancel_at_s
):
    """Pressing Back (7) during or right after pickup wave cancels wave and returns cleanly."""
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(6)
        ring = lease(h)
        await edge(0, False)
        assert h.state.mode == "bear_dialogue"
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode == "root_menu" and not h.state.pickup_ring_pending
        assert not h.app.led.exhibition_effects.pickup_active
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] != "wave_hold" and fx["phase"] != "handset_join"
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert h.state.mode == "root_menu"

    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(2)
        await advance(0.32)
        await tap(1)
        ring = lease(h)
        await edge(0, False)
        assert h.state.mode == "fixed_story_playing"
        await advance(cancel_at_s)
        assert wire.snapshot()

        await tap(7)
        assert h.state.mode in {"fixed_story_menu", "fixed_story_choice_wave"}
        assert not h.state.pickup_ring_pending
        assert lease(h).get("content_id") != "RINGTONE"
        assert not h.app.led.exhibition_effects.pickup_active
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"


@pytest.mark.parametrize("stop_at,expect_fade", [
    (4411, True),          # Early pickup right after strike 1 attack
    (86877, True),         # Exact 06:41:16.929 middle pickup (~1.97 s into strike 1)
    (176000, True),        # Late pickup near end of strike 1 (< 40 ms remaining)
    (178000, False),       # Pickup in silence gap after strike 1 (zero fade frames)
])
async def test_real_ring_pcm_fades_smoothly_without_holding_transition_or_overlapping(
    tmp_path, monkeypatch, stop_at, expect_fade
):
    """End-to-end HID + real ringtone.wav RingOutput + SoundDevicePlaybackController + UART:
    picking up enters Talk immediately, smoothly fades active ringtone over <=40 ms without
    blocking the mode transition, never starts WELCOME_RING, and lands on Talk breathing.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, stop_at)
        try:
            await tap(6)
            ring = lease(h)
            assert ring["content_id"] == "RINGTONE"
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            cursor = speaker.total
            await edge(0, False)
            # Immediate mode entry — no waiting for RINGTONE completion!
            assert h.state.mode == "bear_dialogue" and not h.state.pickup_ring_pending
            assert h.state.active_audio_id == "DIALOGUE_INTRO"
            assert wire.snapshot() == {14, 13}
            await advance(0.12)
            assert wire.snapshot() == {10, 9}
            await advance(0.12)
            assert wire.snapshot() == {6, 3, 4, 5}
            await advance(0.12)
            assert not h.app.led.exhibition_effects.pickup_active
            # Lands directly on Talk breathing ({3, 4}), never white bear {2,3,4,5}.
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["effect"] == "breathing" and fx["phase"] in {"preparing", "output"}
        finally:
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        assert len(speaker.starts) == 1 and speaker.drained == 1 and not speaker.aborted
        max_fade = round(RATE * PICKUP_FADE_MS / 1000.0)
        stats = h.stand.panel_snapshot()["ring_output"]
        if expect_fade:
            assert 0 < stats["fade_frames"] <= max_fade
            assert speaker.total == cursor + stats["fade_frames"]
            # Must NOT have continued playing the full 4-second strike!
            assert speaker.total < cursor + max_fade + 1
        else:
            assert stats["fade_frames"] == 0
            assert speaker.total == cursor


@pytest.mark.parametrize("terminal", ["done", "fail"])
async def test_previously_finished_ring_enters_talk_immediately_without_second_ring(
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
    and the visible sweep together, then restores lit menu lights.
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


@pytest.mark.parametrize("route,expected_mode", [
    ((2, 1), "fixed_story_playing"),
    ((3, 1), "personal_story_playing"),
    ((3, 6), "personal_story_theme"),
    ((4,), "support_menu"),
])
async def test_adjacent_deferred_modes_enter_immediately_and_hand_off_lighting_cleanly(
    tmp_path, route, expected_mode
):
    """Recorded story (2->1), authored story (3->1), own story (3->6), and clinic
    support (4) all enter immediately on lift, run the 360 ms wave, never show
    wave_hold or white bear, and hand off directly to target mode lighting.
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
        assert h.state.mode == expected_mode and not h.state.pickup_ring_pending
        assert h.state.active_audio_id not in ("RINGTONE", "WELCOME_RING")
        assert wire.snapshot() == {14, 13}

        await advance(0.37)
        assert not h.app.led.exhibition_effects.pickup_active
        fx_after = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_after["effect"] != "wave_hold" and fx_after["phase"] != "handset_join"
        if expected_mode == "personal_story_theme":
            assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
            assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()
        elif expected_mode == "fixed_story_playing":
            assert fx_after["effect"] == "wave"
        elif expected_mode == "support_menu":
            assert BUTTON_FILL_ELEMENTS[1] in wire.snapshot()

        # Late RINGTONE completion is ignored.
        current = lease(h)
        assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
        assert lease(h) == current and h.state.mode == expected_mode


async def test_day_deferred_mode_enters_immediately_and_hands_off_to_day_answer_breathing(tmp_path):
    """Adjacent Day selection (7->2) enters schedule_weather immediately on lift
    and hands off after 360 ms to active day_answer breathing.
    """
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await advance(0.32)
        await tap(2)
        ring = lease(h)
        assert ring["content_id"] == "RINGTONE" and h.state.pending_tool == "date"

        await edge(0, False)
        assert events[-1] == "typed_info_after_handset"
        assert h.state.mode == "schedule_weather" and not h.state.pickup_ring_pending
        assert h.state.active_audio_id == "TYPED_DATE"
        assert wire.snapshot() == {14, 13}
        await advance(0.37)
        fx = h.stand.panel_snapshot()["lighting_effects"]
        assert fx["effect"] == "breathing" and fx["phase"] == "day_answer"
        assert BUTTON_FILL_ELEMENTS[2] in wire.snapshot()

        # Stale ringtone callback cannot disrupt the live answer.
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


async def test_fill_color_wire_encoding_for_immediate_deferred_pickup(tmp_path):
    """Deferred pickup in fill_color mode lands directly on target lighting with
    zero white-bear {2:1, 5:1} leakage and clean wire states.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(6)
        await edge(0, False)
        assert h.state.mode == "bear_dialogue"
        await advance(0.37)
        # Logical state is BEAR_DIALOGUE breathing: fill 3 + bear emblem 4 only.
        assert {k for k, v in h.app.led.output.snapshot().items() if v} == {"3", "4"}
        states = _wire_states(wire)
        # Fill 3=1, bear emblem 4=1, digit 2 follows fill (2), comp 5=0 (NO white bear!).
        assert states[3] == 1 and states[4] == 1 and states[5] == 0 and states[2] != 1
        assert all(states[e] == 0 for e in range(18) if e not in {2, 3, 4})

    # Adjacent button 1 (2 -> 1) in fill_color mode enters story_playback_wave directly.
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(2)
        await advance(0.32)
        await tap(1)
        await edge(0, False)
        assert h.state.mode == "fixed_story_playing"
        await advance(0.37)
        states = _wire_states(wire)
        assert states[2] != 1 and states[5] == 0


async def test_ringtone_fade_never_overlaps_first_reply_stream_on_physical_speaker(
    tmp_path, monkeypatch
):
    """On physical speaker (SoundDevicePlaybackController), RINGTONE's <=40 ms fade
    drains and closes its OutputStream strictly before the target mode's first reply
    opens its OutputStream — zero overlap and zero second ring.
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
            # Lift handset right at the 06:41 (~1.97 s) mark while ringtone is live.
            await edge(0, False)
            tasks.update(stand._response_audio_tasks)
            assert h.state.mode == "bear_dialogue"
            assert h.state.active_audio_id == "DIALOGUE_INTRO"
            # DIALOGUE_INTRO must NOT open stream #2 while RINGTONE still holds stream #1.
            assert open_streams == 1 and len(streams) == 1
        finally:
            release_first.set()
        assert await asyncio.to_thread(second_done.wait, 5)
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)

        assert max_open == 1, f"streams overlapped: {timeline}"
        assert len(streams) == 2, f"expected RINGTONE + DIALOGUE_INTRO only: {timeline}"
        assert streams[0].drained and not streams[0].aborted
        assert streams[1].drained and not streams[1].aborted
        assert timeline.index(("close", 1)) < timeline.index(("open", 2)), timeline
