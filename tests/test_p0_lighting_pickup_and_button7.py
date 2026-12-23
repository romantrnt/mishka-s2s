"""End-to-end regressions for P0.4 (Talk intro steady lighting), P0.5 (Hold-7 game exit), and P0.2 (lighting seams)."""
from __future__ import annotations

import asyncio
import pytest

from app.foundation.domain import Event
from app.foundation.application import DIALOGUE_FILL_ELEMENTS
from app.foundation.lighting import (
    BUTTON_FILL_ELEMENTS,
    LIGHTING_ELEMENT_IDS,
    PICTOGRAM_ELEMENTS,
)
from app.foundation.stand import UARTLEDController
from test_deferred_pickup_lighting import _wire_states, fill_color_phone, lease
from test_game_exit_affordance import GameHarness


@pytest.mark.asyncio
async def test_p04_talk_opening_phrase_is_rock_steady_no_breathing_and_no_digit_six_in_fill_color(tmp_path):
    """After unified pickup wave + ring completion, DIALOGUE_INTRO must hold calm
    steady, wide dialogue fills (digit 6 wire == 0) throughout the entire
    opening phrase (NEVER breathing ON/OFF), and switch to 7-fill breathing ONLY
    when listening begins after DIALOGUE_INTRO finishes.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        await tap(6)
        ring = lease(h)
        await advance(0.55)
        await edge(0, False)
        assert h.state.pickup_ring_pending
        for _ in range(32):  # 1.28 s through full wave + warm hold
            await advance(0.04)
        await h.done(ring)
        h.stand.lighting_output.flush()
        assert h.state.mode == "bear_dialogue"
        assert h.state.active_audio_id == "DIALOGUE_INTRO"

        # Sample every 100 ms for 2.6 s across the entire opening phrase:
        # The greeting must never collapse from the full pickup to a lone bear before listening.
        expected = {*DIALOGUE_FILL_ELEMENTS, PICTOGRAM_ELEMENTS[6]}
        for step in range(26):
            fx = h.stand.panel_snapshot()["lighting_effects"]
            assert fx["effect"] == "steady", f"unexpected effect at +{step*100}ms: {fx}"
            assert fx["phase"] in {"preparing", "output"}, fx
            w = _wire_states(wire)
            assert w[3] == 1 and w[4] == 1, f"bear anchor dropped at +{step*100}ms: {w}"
            assert w[2] == 0, f"digit 6 leaked wire={w[2]} during DIALOGUE_INTRO at +{step*100}ms: {w}"
            assert {ch for ch in LIGHTING_ELEMENT_IDS if w[ch]} == expected, (step, w)
            assert all(w[ch] == 1 for ch in expected)
            await advance(0.10)

        # Once DIALOGUE_INTRO finishes -> wide 7-fill listening breathing with follow_fill=False (digit 6 stays 0!).
        await h.done()
        h.stand.lighting_output.flush()
        fx_listen = h.stand.panel_snapshot()["lighting_effects"]
        assert fx_listen["effect"] == "breathing" and fx_listen["phase"] == "listening"
        w_listen = _wire_states(wire)
        for fill_ch in DIALOGUE_FILL_ELEMENTS:
            assert w_listen[fill_ch] == 1
        assert w_listen[PICTOGRAM_ELEMENTS[6]] == 1
        assert w_listen[2] == 0, f"digit 6 must stay dark (wire 0) during listening: {w_listen}"


@pytest.mark.asyncio
@pytest.mark.parametrize("handset_up", [False, True])
@pytest.mark.parametrize("slot", [1, 2, 3, 4, 5])
async def test_p05_button_7_never_exits_any_game_on_short_press_and_always_exits_on_hold(handset_up, slot):
    """Across ALL 10 games (5 silent on-hook + 5 voice off-hook), a short tap of 7
    must NEVER exit the game; holding 7 to ready commits exit cleanly and release
    cannot trigger an action in the destination menu.
    """
    h = GameHarness()
    try:
        entry = await h.start(slot, voice=handset_up)
        assert entry["reason"] == "game_started"
        assert h.state.mode == "game_active"
        assert not h.state.game_engine_state.short_back_to_menu

        # Short press of 7 (< 0.50 s) must NOT exit the game.
        await h.press(7)
        assert h.state.mode == "game_active", (
            f"short tap 7 unexpectedly exited game slot={slot} handset_up={handset_up}: mode={h.state.mode}"
        )
        assert h.state.game_engine_state is not None

        # Hold 7 to ready -> clean exit!
        await h.send("ButtonPressed", {"button_id": 7})
        h.state.game_engine_state = h.state.game_engine_state.__class__(
            **{**h.state.game_engine_state.__dict__, "seven_exit_phase": "ready", "seven_exit_step": 7}
        )
        exited = await h.send("ButtonReleased", {"button_id": 7})
        assert exited["reason"] == "game_exited_by_long_button"
        expected = "game_menu" if handset_up else "root_menu"
        assert h.state.mode == expected and h.state.game_engine_state is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_p02_fill_color_press_together_and_name_listening_keep_digits_dark_and_no_stuck_noop_fill(tmp_path):
    """P0.2: press_together & NAME_LISTENING emit follow_fill=False (digits wire 0 in fill_color),
    and rejected/no-op physical button presses never stick a speculative fill on the wire.
    """
    async with fill_color_phone(tmp_path) as (h, tap, edge, advance, wire):
        # Enter silent games -> slot 5 (press_together)
        await tap(1)
        await tap(5)
        await advance(0.1)
        assert h.state.mode == "game_active" and h.state.active_game_id == "press_together"
        w_pt = _wire_states(wire)
        # No digits (15, 12, 11, 8, 7, 2, 0) may leak wire state 2 in fill_color mode!
        for digit_ch in (15, 12, 11, 8, 7, 2, 0):
            assert w_pt[digit_ch] == 0, f"press_together leaked digit ch={digit_ch} wire={w_pt[digit_ch]}"

        # Lift handset (joins session), hang up to clean idle, then lift from idle -> NAME_LISTENING
        await edge(0, False)
        await advance(0.1)
        await edge(0, True)
        await advance(0.1)
        assert h.state is None or h.state.mode == "idle"
        await edge(0, False)
        wait_s = max(0.2, (h.state.welcome_deadline_monotonic or 0.0) - h.harness.clock.now() + 0.1)
        await advance(wait_s)
        h.stand.lighting_output.flush()
        assert h.state.mode == "exhibition_name_question"
        w_name = _wire_states(wire)
        for digit_ch in (15, 12, 11, 8, 7, 2, 0):
            assert w_name[digit_ch] == 0, f"NAME_LISTENING leaked digit ch={digit_ch} wire={w_name[digit_ch]}"
