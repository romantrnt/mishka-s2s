"""Regression tests for canonical timer loops, lighting engine fidelity, and boot.py error allowlist."""
from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
    ExhibitionLightingEngine,
    FakeLightingOutput,
    PhysicalLightingOutput,
    SerialLightingAdapter,
)
from app.foundation.stand import UARTLEDController


class _Wire:
    def __init__(self):
        self.lines: list[bytes] = []

    def open(self):
        pass

    def close(self):
        pass

    def write(self, payload: bytes) -> int:
        self.lines.append(bytes(payload))
        return len(payload)

    def levels(self) -> dict[int, int]:
        state = {ch: 0 for ch in range(18)}
        for raw in self.lines:
            ch, val, _ = map(int, raw.strip().split(b","))
            state[ch] = val
        return state


def test_wave_hold_on_complete_propagates_follow_fill_false():
    wire = _Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire, digit_mode="fill_color")
    adapter.open()
    output = PhysicalLightingOutput(adapter)
    clock = [1.0]
    engine = ExhibitionLightingEngine(output, monotonic_now=lambda: clock[0], background_scheduler=False)
    engine.start_wave(
        now=clock[0],
        groups=((BUTTON_FILL_ELEMENTS[7],),),
        hold_on_complete=True,
        stage_duration_ms=100,
        follow_fill=False,
    )
    clock[0] = 1.25
    engine.advance(clock[0])
    output.flush()
    lv = wire.levels()
    # Button 7 fill is lit, but digit 0 and weather emblem 17 must NOT be forced to wire state 2.
    assert lv[BUTTON_FILL_ELEMENTS[7]] == 1
    assert lv[BUTTON_DIGIT_ELEMENTS[7][1]] == 0
    assert lv[17] == 0


def test_start_pickup_keep_controls_restores_active_breathing():
    clock = [5.0]
    output = FakeLightingOutput()
    engine = ExhibitionLightingEngine(output, monotonic_now=lambda: clock[0], background_scheduler=False)
    engine.start_breathing(
        now=clock[0],
        elements=(BUTTON_FILL_ELEMENTS[1], BUTTON_FILL_ELEMENTS[2]),
        phase="press_together",
        phase_duration_ms=1000,
    )
    assert engine.effect == "breathing" and engine.breathing_phase == "press_together"
    # Even if lifted at the dark trough of breathing, keep_controls restores breathing after 360ms pickup.
    clock[0] = 6.2
    engine.advance(clock[0])
    engine.start_pickup(now=clock[0], keep_controls=True)
    assert engine.pickup_active
    clock[0] = 6.7
    engine.advance(clock[0])
    assert not engine.pickup_active
    assert engine.effect == "breathing" and engine.breathing_phase == "press_together"


@pytest.mark.asyncio
async def test_story_pause_flash_uses_follow_fill_false_for_back_seven():
    wire = _Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire, digit_mode="fill_color")
    adapter.open()
    output = PhysicalLightingOutput(adapter)
    clock = [10.0]
    led = UARTLEDController(None, output=output, monotonic_now=lambda: clock[0], background_scheduler=False)
    app, *_ = build_application(
        settings=Settings(profile="mock", runtime_mode="clinical"),
        led_controller=led,
        monotonic_now=lambda: clock[0],
        background_scheduler=False,
    )
    app.audio.pause = lambda: {"story_id": "story_1", "offset_ms": 1000}
    try:
        await app.receive_async(Event("HandsetLifted", "p1", 1, clock[0], "test", {}, "c1", clock[0]))
        st = app.canonical_runtime.sessions["p1"]
        st.mode = "fixed_story_playing"
        st.active_story_id = "story_1"
        st.active_audio_id = "story_1"
        st.playback_lease = "lease-1"
        st.audio_status = "playing"
        await app.receive_async(Event("ButtonPressed", "p1", 2, clock[0], "test", {"button_id": 6}, "c2", clock[0]))
        output.flush()
        lv = wire.levels()
        assert lv[BUTTON_FILL_ELEMENTS[7]] == 1
        assert lv[BUTTON_DIGIT_ELEMENTS[7][1]] == 0
        assert lv[17] == 0
    finally:
        await app._cleanup_session_resources("p1")


def test_boot_error_codes_include_clinical_checkout_mismatch():
    text = Path("deploy/clinical/boot.py").read_text(encoding="utf-8")
    assert '"clinical_checkout_mismatch"' in text
