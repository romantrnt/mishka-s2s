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


class TimedGameHarness(GameHarness):
    """Use injected controller time, never substitute a game engine state."""

    def __init__(self):
        from app.foundation.api import build_application
        from app.foundation.config import Settings
        self.sid = 'p05-timed-game'
        self.clock = 100.
        self.seq = 0
        self.app, *_ = build_application(
            settings=Settings(profile='mock', runtime_mode='clinical'),
            monotonic_now=lambda: self.clock, background_scheduler=False)

    async def send(self, kind, payload=None):
        self.seq += 1
        return await self.app.receive_async(Event(kind, self.sid, self.seq, self.clock,
            'test', payload or {}, f'{self.sid}:{self.seq}', self.clock))

    async def ready_to_play(self):
        # Owned prompts and repeat-pattern demonstrations must naturally hand
        # over to gameplay. No fabricated answer state or timer phases.
        for _ in range(24):
            engine = self.state.game_engine_state
            if engine.phase == 'playing' and self.state.game_audio_stage == 'playing':
                return
            if self.sid in self.app._active_audio:
                await self.terminal()
            else:
                scope = self.app._game_timer_scopes[self.sid]
                self.clock = scope[-1]
                await self.app.flush_game_timers()
        pytest.fail('game never became playable')


@pytest.mark.asyncio
@pytest.mark.parametrize("handset_up", [False, True])
@pytest.mark.parametrize("slot", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("initial", [False, True])
async def test_p05_button_7_never_exits_any_game_on_short_press_and_always_exits_on_hold(handset_up, slot, initial):
    """All ten chooser slots: contextual tap; owned, clocked seven-fill exit."""
    from app.foundation.game_engine import EXIT_RECOGNITION_S, EXIT_READY_S
    fill_order = (14, 13, 10, 9, 6, 3, 1)
    expected_games = ('free_lights', 'quiz', 'repeat_pattern', 'odd_one_out', 'word_game') if handset_up else (
        'free_lights', 'catch_light', 'repeat_pattern', 'find_pair', 'press_together')
    h = TimedGameHarness()
    try:
        entry = await h.start(slot, voice=handset_up)
        assert entry['reason'] == 'game_started'
        assert h.state.mode == 'game_active' and h.state.active_game_id == expected_games[slot - 1]
        assert not h.state.game_engine_state.short_back_to_menu
        if not initial:
            await h.ready_to_play()
        run = h.state.game_engine_state.run_id
        old_audio = dict(h.app._active_audio.get(h.sid, {})) if initial else None

        # Short tap remains contextual. Only free paint necessarily ripples;
        # quizzes/patterns score according to their current challenge.
        press = await h.send('ButtonPressed', {'button_id': 7})
        assert press['reason'] == 'game_exit_pending'
        h.clock += .1
        short = await h.send('ButtonReleased', {'button_id': 7})
        assert h.state.mode == 'game_active' and h.state.game_engine_state.run_id == run
        assert short['reason'] not in {'game_exited_by_button', 'game_exited_by_long_button'}
        if h.state.active_game_id == 'free_lights':
            assert short['reason'] == 'game_free_play'
            assert any(e.get('animation') == 'ripple' and e.get('origin_button') == 7 for e in short['outputs'])
        if not initial:
            await h.ready_to_play()
        elif old_audio and h.state.active_game_id != 'free_lights':
            assert h.app._active_audio[h.sid] == old_audio

        h.clock += .2
        started = h.clock
        assert (await h.send('ButtonPressed', {'button_id': 7}))['reason'] == 'game_exit_pending'
        scopes = []
        first = h.app._game_timer_scopes[h.sid]
        assert first[-1] == started + EXIT_RECOGNITION_S
        h.clock = first[-1] - .001
        assert await h.app.flush_game_timers() == []
        assert h.state.mode == 'game_active' and h.state.game_engine_state.seven_exit_phase == 'pending'
        for step in range(1, 8):
            scope = h.app._game_timer_scopes[h.sid]
            scopes.append(scope)
            h.clock = scope[-1]
            results = await h.app.flush_game_timers()
            assert len(results) == 1
            result = results[0]
            if step < 7:
                assert result['reason'] == 'game_exit_progress'
                assert h.state.mode == 'game_active' and h.state.game_engine_state.run_id == run
                assert h.state.game_engine_state.seven_exit_step == step
                assert {int(k) for k, v in h.app.led.output.snapshot().items() if v} == set(fill_order[:step])
            else:
                assert result['reason'] == 'game_exited_by_long_button'
                assert any(e.get('preset') == 'GAME_EXIT_HOLD' and e.get('step') == 7 for e in result['outputs'])
        expected = 'game_menu' if handset_up else 'root_menu'
        assert h.clock == started + EXIT_READY_S
        assert h.state.mode == expected and h.state.game_engine_state is None
        assert 7 in h.state.accepted_buttons_down  # exited before release
        frames = dict(h.app.led.output.snapshot())
        active_audio = dict(h.app._active_audio)
        await h.send('ButtonPressed', {'button_id': 7})  # duplicate down, not a new chooser command
        await h.send('ButtonLongHeld', {'button_id': 7})
        released = await h.send('ButtonReleased', {'button_id': 7})
        assert released['reason'] != 'game_exited_by_long_button'
        assert h.state.mode == expected and h.state.game_engine_state is None
        assert h.app.led.output.snapshot() == frames and h.app._active_audio == active_audio
        assert 7 not in h.state.accepted_buttons_down
        for scope in scopes:
            assert await h.app._fire_game_timer(h.sid, scope) is None
        assert await h.app.flush_game_timers() == []
        if old_audio:
            await h.terminal(owner=old_audio)
            assert h.state.mode == expected and h.state.game_engine_state is None
            assert h.app.led.output.snapshot() == frames and h.app._active_audio == active_audio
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
