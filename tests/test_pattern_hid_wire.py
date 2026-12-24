"""Production HID dispatch and UART encoder, synthetic keyboard and wire only."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.game_engine import EXIT_READY_S
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.stand import UARTLEDController
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire
from test_panel_session_actions import PanelStand

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def sequence(tmp_path, up, *, seed=1):
    h = PanelStand(tmp_path)
    stand, clock = h.stand, h.harness.clock
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire)
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    stand.lighting_output = out
    h.app.led = UARTLEDController(None, output=out, monotonic_now=clock.now, background_scheduler=False)
    h.app.audio.play_owned = lambda *a, **k: None
    h.app.audio.play_pcm_stream_owned = lambda *a, **k: None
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
        await h.harness.advance(seconds)
        await h.app.flush_silent_hold_timers()
        await h.app.flush_game_timers()
        out.flush()

    async def tap(key, duration=.08):
        await edge(key, True)
        await advance(duration)
        await edge(key, False)

    async def enter():
        if h.state.mode != "game_menu":
            await tap(1)
        # Control the target without patching the game or its timer.
        h.state.game_entry_seed = seed
        await tap(3)
        for _ in range(5):
            if h.state.game_audio_stage == "playing" or "stand" not in h.app._active_audio:
                break
            await h.done()
        out.flush()
        engine = h.state.game_engine_state
        assert engine.game_id == "repeat_pattern" and engine.phase == "demonstrate"
        assert not engine.demonstration_on and not wire.snapshot()
        return engine

    try:
        await tap(6, 5.2)
        assert h.state.mode == "menu_ready"
        if up:
            await edge(0, False)
            await h.done()
        await enter()
        yield h, wire, out, advance, tap, enter
    finally:
        await h.close()
        out.close()
        adapter.close()


@pytest.mark.parametrize("up", [False, True])
@pytest.mark.parametrize("phase", ["lead", "cue", "gap"])
async def test_no_phantom_sequence_fill(tmp_path, up, phase, monkeypatch):
    async with sequence(tmp_path, up) as (h, wire, out, advance, tap, _):
        # A fast writer can have delivered the optimistic command before a
        # subsequent authoritative batch cancels it. Exercise that ordering.
        single = h.app.led.set_element

        def delivered(*a, **kw):
            single(*a, **kw)
            out.flush()

        monkeypatch.setattr(h.app.led, "set_element", delivered)

        for _ in range({"lead": 0, "cue": 1, "gap": 2}[phase]):
            deadline = h.app._game_timer_scopes["stand"][-1]
            await advance(deadline - h.harness.clock.now() + .001)
        engine = h.state.game_engine_state
        assert engine.phase == "demonstrate"
        before = wire.snapshot()
        assert bool(before) == (phase == "cue")
        for key in (7, 5):
            start = len(wire.lines)
            await tap(key)
            assert h.state.game_engine_state.answer_index == 0
            assert h.state.game_engine_state.run_id == engine.run_id
            assert h.state.mode == "game_active"
            assert not h.stand.operator.snapshot()["alert"]
            for line in wire.lines[start:]:
                channel, state, _ = map(int, line.strip().split(b","))
                assert not state or channel in before, (phase, key, line)
            assert wire.snapshot() == before


@pytest.mark.parametrize("up", [False, True])
@pytest.mark.parametrize(("seed", "first"), [(1, 2), (0, 7)])
async def test_answer_long_exit_and_new_round_own_their_frames(tmp_path, up, seed, first, monkeypatch):
    async with sequence(tmp_path, up, seed=seed) as (h, wire, out, advance, tap, enter):
        game = h.state.game_engine_state
        old = h.app._game_timer_scopes["stand"]
        for _ in range(2 * len(game.pattern) + 1):
            deadline = h.app._game_timer_scopes["stand"][-1]
            await advance(deadline - h.harness.clock.now() + .001)
        assert h.state.game_engine_state.phase == "playing"
        if "stand" in h.app._active_audio:
            await h.done()
        assert game.pattern[0] == first
        direct = []
        single = h.app.led.set_element

        def observe(channel, state, transition_ms=0):
            direct.append((channel, state, transition_ms))
            single(channel, state, transition_ms)

        monkeypatch.setattr(h.app.led, "set_element", observe)
        await tap(first)
        assert not direct
        assert h.state.game_engine_state.answer_index == 1
        # A partial pattern answer is acknowledged by the canonical collected
        # frame, not by an unowned single-element UART flash.
        assert BUTTON_FILL_ELEMENTS[first] in wire.snapshot()
        assert BUTTON_DIGIT_ELEMENTS[first][1] in wire.snapshot()
        await advance(.08)
        await tap(7, EXIT_READY_S + .1)
        assert h.state.mode == "game_menu" and h.state.game_engine_state is None
        await advance(.08)
        new = await enter()
        assert new.run_id != game.run_id
        assert await h.app._fire_game_timer("stand", old) is None
        out.flush()
        assert not wire.snapshot()
        deadline = h.app._game_timer_scopes["stand"][-1]
        await advance(deadline - h.harness.clock.now() + .001)
        assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[new.pattern[0]]}
        assert not h.stand.operator.snapshot()["alert"]


@pytest.mark.parametrize("kind", ["wrong_answer", "exit_pending", "stale_sequence", "prompt_waiting"])
async def test_handset_up_playing_edges_have_no_pre_admission_fill(tmp_path, kind, monkeypatch):
    async with sequence(tmp_path, True) as (h, wire, out, advance, tap, _):
        game = h.state.game_engine_state
        for _ in range(2 * len(game.pattern) + 1):
            deadline = h.app._game_timer_scopes["stand"][-1]
            await advance(deadline - h.harness.clock.now() + .001)
        if "stand" in h.app._active_audio:
            await h.done()
        assert h.state.game_engine_state.phase == "playing"
        assert "button" in h.state.expected_inputs
        first = game.pattern[0]
        direct = []
        single = h.app.led.set_element

        def delivered(*a, **kw):
            direct.append((a, kw))
            single(*a, **kw)
            out.flush()

        monkeypatch.setattr(h.app.led, "set_element", delivered)
        stand = h.stand
        # The direct stand ingress shares HID admission with feed_key. Reuse an
        # old sequence only for the staleness case; actual HID assigns new ones.
        payload = {"type": "ButtonPressed", "_source": "physical_hid",
                   "_hid_generation": 1, "button_id": first}
        if kind == "wrong_answer":
            payload["button_id"] = next(i for i in range(1, 5) if i != first)
        elif kind == "exit_pending":
            payload["button_id"] = 7
        elif kind == "stale_sequence":
            payload["_sequence"] = h.state.last_sequence_by_source["physical_hid"] - 1
        else:
            # Inject the transient stage mismatch explicitly: a prompt owns
            # answers even if the game engine itself is already playing.
            h.state.game_audio_stage = "prompt"
        before = len(wire.lines)
        result = await stand.inject_physical(payload)
        out.flush()
        assert result["reason"] == {
            "wrong_answer": "game_sequence_retry",
            "exit_pending": "game_exit_pending",
            "stale_sequence": "stale_sequence",
            "prompt_waiting": "game_prompt_waiting",
        }[kind]
        assert h.state.game_engine_state.answer_index == 0
        assert not direct
        if kind != "wrong_answer":
            assert wire.lines[before:] == []


async def test_direct_voice_help_still_preempts_the_lead_in(tmp_path):
    from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE

    async with sequence(tmp_path, True) as (h, wire, out, advance, _, _enter):
        prior = h.app._game_timer_scopes["stand"]
        speech = DelayedRecognizer("Позови взрослого")
        speech.release.set()
        h.app.s2s_audio.recognizer = speech
        result = await h.app.receive_audio_async("stand", SPEECH + SILENCE, 101)
        assert result["reason"] == "help_requested"
        assert h.state.mode == "safety_stop"
        assert h.state.support_alert_kind == "help_requested"
        await advance(.6)
        assert await h.app._fire_game_timer("stand", prior) is None
        assert h.state.mode == "safety_stop" and h.state.support_alert_kind == "help_requested"
