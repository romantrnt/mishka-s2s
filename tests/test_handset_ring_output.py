"""Measure real ring WAV writes and UART bytes at the same HID edge.
Only the physical transports and clock are synthetic. No speaker or USB.
"""
from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace

import pytest

from app.foundation.handset_ring import (
    ATTACK,
    MIN_POST_LIFT_FRAMES,
    RATE,
    RingOutput,
    STRIDE,
    STRIKE_END,
    WINDOWS,
)
from app.foundation.stand import HeadlessAudioOutput, _HeadlessTurnTakingPlaybackController
from test_pickup_owner_page_two import lease, phone


@pytest.mark.parametrize("i", range(4))
def test_no_admission_after_pickup_between_strikes(i):
    start = STRIDE * i + ATTACK
    end = STRIDE * i + STRIKE_END
    next_attack = STRIDE * (i + 1) + ATTACK if i + 1 < 4 else 776160
    # Pre-attack of Strike 0 plays Strike 0 cleanly; mid-strike finishes STRIKE_END;
    # late decay and inter-strike gaps settle MIN_POST_LIFT_FRAMES capped before next_attack.
    cases = (
        [(start - 1, end), (start, end)] if i == 0
        else [(start - 1, start), (start, start)]
    ) + [
        (start + 1, end),
        (end - 1, min(end - 1 + MIN_POST_LIFT_FRAMES, next_attack)),
        (end, min(end + MIN_POST_LIFT_FRAMES, next_attack)),
        (end + 1, min(end + 1 + MIN_POST_LIFT_FRAMES, next_attack)),
    ]
    for cursor, through in cases:
        output = RingOutput(index=1, lifted=lambda: True, windows=WINDOWS)
        # Drain in 25 ms I/O chunks up to limit.
        pos = cursor
        while True:
            step = output.next_size(pos, 500000)
            if step == 0:
                break
            pos += step
        assert pos == through
        assert output.next_size(through, 500000) == 0
    waiting = RingOutput(index=2, lifted=lambda: False, windows=WINDOWS)
    for boundary in (start, end):
        assert waiting.next_size(boundary - 1, 5512) == 1


@pytest.mark.asyncio
async def test_status_survives_input_only_edges_and_expires_with_the_audio_owner(tmp_path, monkeypatch):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, 30000)
        try:
            await tap(6)
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            assert lease(h)["status"] == "playing"
            await edge(0, False)
            assert h.state.handset == "up" and h.state.pickup_ring_pending
            assert not any("audio_status" in effect for effect in h.app.last_canonical_effects)
            assert h.stand.panel_snapshot()["audio_status"] == "playing"
            assert h.stand.snapshot()["audio_status"] == "playing"
            # A snapshot arriving during cancellation cannot borrow an old
            # lease or a successor's new execution with the same asset name.
            with monkeypatch.context() as mp:
                mp.setitem(h.app._active_audio["stand"], "generation", lease(h)["generation"] - 1)
                assert h.stand.panel_snapshot()["audio_status"] != "playing"
            with monkeypatch.context() as mp:
                mp.setitem(h.app._active_audio["stand"], "playback_lease", "old")
                assert h.stand.panel_snapshot()["audio_status"] != "playing"
            assert h.stand.panel_snapshot()["audio_status"] == "playing"
            await edge(0, True)
            assert h.stand.panel_snapshot()["audio_status"] not in {"queued", "playing"}
        finally:
            speaker.release.set()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        await advance(.75)
        assert not wire.snapshot() and not lease(h)
        await tap(6, 5.1)
        await advance(.7)
        assert h.stand.panel_snapshot()["audio_status"] == "idle"
        assert "ring_output" not in h.stand.panel_snapshot()


class Speaker:
    def __init__(self, stop_at):
        self.stop_at = stop_at
        self.reached = threading.Event()
        self.release = threading.Event()
        self.starts = []
        self.total = 0
        self.drained = self.aborted = 0

    def open(self, *, samplerate, channels, **kw):
        assert samplerate == 44100 and channels == 1
        self.starts.append(samplerate)
        return self

    def start(self):
        pass

    def write(self, pcm):
        self.total += len(pcm)
        if self.total >= self.stop_at and not self.reached.is_set():
            self.reached.set()
            assert self.release.wait(5)

    def close(self):
        pass

    def abort(self):
        self.aborted += 1

    def stop(self):
        self.drained += 1


def connect(h, monkeypatch, stop_at):
    speaker = Speaker(stop_at)
    sd = SimpleNamespace(__spec__="synthetic", OutputStream=speaker.open, query_devices=lambda *_: dict(max_output_channels=1))
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    stand = h.stand
    stand.hardware_mode = "physical"
    stand.playback = _HeadlessTurnTakingPlaybackController(
        "synthetic", stand._headless_output_started, stand._headless_output_finished)
    tasks = []
    transport = HeadlessAudioOutput()
    transport.on_cancel = lambda _: stand._cancel_response_audio()
    transport.on_pcm_play = h.app.audio.play_pcm_owned

    def play(response_id, asset, token, offset_ms, handle):
        if response_id in ("RINGTONE", "WELCOME_RING"):
            stand._headless_asset_play(response_id, asset, token, offset_ms, handle)
            tasks.extend(t for t in stand._response_audio_tasks if t not in tasks)

    transport.on_asset_play = play
    monkeypatch.setattr(h.app, "audio", transport)
    monkeypatch.setattr(stand, "audio_output", transport)
    return speaker, tasks, stand.lighting_output.adapter.transport


@pytest.mark.asyncio
@pytest.mark.parametrize("route,stop_at,expected,mode", [
    ((6,), 1, STRIKE_END, "bear_dialogue"),
    ((6,), ATTACK, STRIKE_END, "bear_dialogue"),
    ((6,), ATTACK + 1, STRIKE_END, "bear_dialogue"),
    ((2, 1), 48000, STRIKE_END, "fixed_story_playing"),
    ((4,), STRIKE_END, None, "support_menu"),
    ((3, 6), 12500, STRIKE_END, "personal_story_theme"),
    ((3, 1), 12500, STRIKE_END, "personal_story_playing"),
    ((6,), 140000, STRIDE + ATTACK, "bear_dialogue"),
    ((7, 2), STRIDE + ATTACK, STRIDE + ATTACK, "schedule_weather"),
    ((6,), STRIDE + ATTACK + 90, STRIDE + STRIKE_END, "bear_dialogue"),
    ((6,), 3 * STRIDE + 7000, 3 * STRIDE + STRIKE_END, "bear_dialogue"),
])
async def test_selected_action_finishes_only_inflight_pcm(tmp_path, monkeypatch, route, stop_at, expected, mode):
    async with phone(tmp_path, card=len(route) > 1, stream=False) as (h, tap, edge, advance, events):
        if route[0] == 3:
            install_story_fixture(h)
        # For the earliest strike, deliberately hold the producer before
        # opening PCM. This ensures queued -> playing happens *between*
        # the two snapshots rather than depending on executor scheduling.
        admit_pcm = asyncio.Event()
        if route == (6,) and stop_at == 1:
            play_asset = h.stand._play_asset_audio
            async def delayed_asset(*args, **kwargs):
                await admit_pcm.wait()
                return await play_asset(*args, **kwargs)
            monkeypatch.setattr(h.stand, "_play_asset_audio", delayed_asset)
        else:
            admit_pcm.set()
        speaker, tasks, wire = connect(h, monkeypatch, stop_at)
        owner_fields = ("content_id", "token", "playback_id", "playback_lease", "generation", "timeout_s")
        def owner(value):
            return tuple(value[key] for key in owner_fields)
        try:
            for button in route:
                await tap(button)
                await advance(.32)
            ring = lease(h)
            assert ring["content_id"] == "RINGTONE"
            assert ring["status"] in {"queued", "playing"}
            if route == (6,) and stop_at == 1:
                assert ring["status"] == "queued"
            admit_pcm.set()
            assert await asyncio.to_thread(speaker.reached.wait, 2), (h.state.mode, events, tasks)
            cursor = speaker.total
            await edge(0, False)
            current = lease(h)
            assert owner(current) == owner(ring) and h.state.pickup_ring_pending
            assert current["status"] == "playing"
            projected = h.stand.panel_snapshot()["canonical_state"]
            assert projected["ring_phase"] == "finishing" and "finishing_ring" not in projected
            # Unified 7-button handset_lift_wave -> warm full-panel wave_hold.
            assert wire.snapshot() == {14, 15}
            await advance(.12)
            assert wire.snapshot() == {12, 13}
            await advance(.74)
            assert wire.snapshot() == set(range(18))
            assert owner(lease(h)) == owner(ring)
            assert lease(h)["status"] == "playing"
            assert speaker.total == cursor and len(speaker.starts) == 1
            assert not speaker.aborted and not speaker.drained
        finally:
            admit_pcm.set()
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(tasks) == len(speaker.starts) == speaker.drained == 1 and not speaker.aborted
        stats = h.stand.panel_snapshot()["ring_output"]
        want_frames = cursor + MIN_POST_LIFT_FRAMES if expected is None else expected
        assert stats["frames"] == want_frames
        assert speaker.total == want_frames + stats["settle_frames"]
        assert h.state.mode == mode and not h.state.pickup_ring_pending
        assert h.state.active_audio_id not in ("RINGTONE", "WELCOME_RING")
        successor = lease(h)
        if successor:
            assert successor["content_id"] not in ("RINGTONE", "WELCOME_RING")
            assert successor["playback_id"] != ring["playback_id"]
            assert successor["playback_lease"] != ring["playback_lease"]
        if route == (3, 6):
            assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
        assert stats["kind"] == "invitation" and stats["index"] == 1
        assert stats["lift_frame"] == cursor
        assert stats["finished_ms"] >= stats["first_write_ms"]
        await edge(0, True)
        assert "ring_output" not in h.stand.panel_snapshot()


def install_story_fixture(h):
    # Only the isolated doubles declare full-story support.
    from test_personal_story_service import engine
    backend = engine(h.state.age_band or "3-5")
    for name in ("llm", "tts", "voice", "response_validator"):
        setattr(h.app.bounded_s2s, name, getattr(backend, name))
    return backend


@pytest.mark.asyncio
@pytest.mark.parametrize("route,expected", [
    ((), "SECTION_ROOT"), ((1,), "MENU_GAME"), ((2,), "MENU_FIXED_STORY"),
    ((3,), "MENU_STORY_THEMES"), ((7,), "MENU_DAY"),
    ((1, 3), None), ((5,), "HELP_INTRO"),
])
async def test_unselected_menu_starts_wave_and_one_ring_together(tmp_path, monkeypatch, route, expected):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, 20000)
        for key in route:
            await tap(key)
            await advance(.21)
        if route == (1, 3):
            await advance(.22)
        before = wire.snapshot()
        assert before and not lease(h)
        mode = h.state.mode
        game = h.state.game_engine_state
        run = game and game.run_id
        guarded = mode in {"wellbeing_check", "game_active"}
        try:
            await edge(0, False)
            assert events[-1] == "panel_handset_lifted"
            first = before | {4} if guarded else {13, 14}
            assert wire.snapshot() == first
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            assert wire.snapshot() == first and lease(h)["content_id"] == "WELCOME_RING"
            assert len(tasks) == 1 and h.state.pickup_ring_pending
            assert h.stand.panel_snapshot()["canonical_state"]["ring_phase"] == "joining"
            await advance(.12)
            assert wire.snapshot() == (before if guarded else {10, 9})
            await advance(.12)
            if not guarded:
                assert wire.snapshot() == ({6, 3, 4, 5} | (set() if route else {1, 16}))
            await advance(.13)
            assert not h.app.led.exhibition_effects.pickup_active
            assert h.state.mode == mode and h.state.pickup_ring_pending
        finally:
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(speaker.starts) == speaker.drained == 1 and speaker.total == STRIKE_END
        assert h.state.mode == mode and not h.state.pickup_ring_pending
        assert lease(h).get("content_id") == expected
        if game:
            assert h.state.game_engine_state.run_id == run
        if mode == "wellbeing_check":
            alerts = h.stand.operator.snapshot()
            assert alerts["alert"]["kind"] == "help_button"
            assert len([e for e in alerts["items"] if e["kind"] == "alert_opened"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 6])
async def test_late_lift_plays_one_crisp_welcome_strike_then_enters_original_story(tmp_path, monkeypatch, slot):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        backend = install_story_fixture(h)
        speaker, tasks, wire = connect(h, monkeypatch, 999999)
        await tap(3)
        await advance(.32)
        await tap(slot)
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert speaker.total == 776160 and not lease(h) and not backend.llm.calls
        assert h.state.mode == "awaiting_handset" and not h.state.pickup_ring_pending
        tasks.clear()
        await edge(0, False)
        assert wire.snapshot() == {14, 15}
        assert h.state.pickup_ring_pending and lease(h)["content_id"] == "WELCOME_RING"
        assert len(tasks) == 1
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(speaker.starts) == 2 and speaker.drained == 2
        assert speaker.total == 776160 + STRIKE_END
        assert not h.state.pickup_ring_pending
        assert h.state.active_audio_id == ("PERSONAL_STORY_TOPIC" if slot == 6 else "PERSONAL_STORY")
        # Catalogue selection is local. "Own" starts listening; only
        # a subsequent accepted topic may ask the model for a story.
        assert not backend.llm.calls
        if slot == 6:
            assert h.state.substate == "individual_story_topic"
        else:
            assert h.state.mode == "personal_story_playing"
        await advance(.37)
        assert h.stand.panel_snapshot()["lighting_effects"]["effect"] != "wave_hold"
        await edge(0, True)
        assert not lease(h) and not wire.snapshot()


@pytest.mark.asyncio
async def test_fast_hangup_revokes_inflight_ring_light_and_selection(tmp_path, monkeypatch):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        speaker, tasks, wire = connect(h, monkeypatch, 55000)
        try:
            await tap(6)
            assert await asyncio.to_thread(speaker.reached.wait, 2)
            await edge(0, False)
            assert lease(h)["content_id"] == "RINGTONE" and wire.snapshot() == {14, 15}
            await edge(0, True)
            assert not lease(h) and not wire.snapshot()
        finally:
            speaker.release.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        assert len(tasks) == 1 and tasks[0].cancelled()
        assert not speaker.drained and speaker.aborted == 1
        tasks.clear()
        await advance(.9)
        assert not wire.snapshot() and "ring_output" not in h.stand.panel_snapshot()
        await tap(6, 5.2)
        await advance(.68)
        assert h.state.mode == "menu_ready" and "ring_output" not in h.stand.panel_snapshot()
        await tap(2)
        await advance(.38)
        await edge(0, False)
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert len(speaker.starts) == 2 and speaker.drained == 1
        assert h.state.mode == "fixed_story_menu" and h.state.active_audio_id == "MENU_FIXED_STORY"
        assert h.stand.panel_snapshot()["ring_output"]["kind"] == "pickup"


@pytest.mark.asyncio
async def test_simulator_transmits_measured_windows_and_exact_lease(tmp_path):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(6)
        panel = h.stand.panel_snapshot()
        payload, = [cmd["payload"] for cmd in panel["commands"] if cmd.get("type") == "audio_play"
                    and cmd.get("payload", {}).get("response_id") == "RINGTONE"]
        assert payload["asset_path"] == "RINGTONE"
        assert payload["ring_windows"] == [[(STRIDE*i+ATTACK)/RATE, (STRIDE*i+STRIKE_END)/RATE] for i in range(4)]
        assert "finishing_ring" not in panel["canonical_state"]
        await edge(0, False)
        state = h.stand.panel_snapshot()["canonical_state"]
        assert state["ring_phase"] == "finishing" and state["finishing_ring"] == payload["playback_lease"]
        await h.done()
        assert "finishing_ring" not in h.stand.panel_snapshot()["canonical_state"]
        await edge(0, True)
        assert "ring_phase" not in h.stand.panel_snapshot()["canonical_state"]
