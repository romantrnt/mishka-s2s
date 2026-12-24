"""Physical-shaped key edges into canonical app and real serial encoder; no devices."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.config import Settings
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.simulator import SimulatorAcceptanceHarness
from app.foundation.stand import UARTLEDController
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def phone(protocol='legacy', *, runtime_mode='clinical', release_silent_entry=True):
    h = SimulatorAcceptanceHarness(Settings(profile='mock', runtime_mode=runtime_mode,
                                            hardware_mode='simulator', content_root='content'))
    stand, clock = h.stand, h.clock
    app = stand.application
    light_wire = Wire()
    transport = SerialLightingAdapter('/synthetic-only', transport=light_wire, digit_mode=protocol)
    transport.open()
    output = PhysicalLightingOutput(transport)
    stand.lighting_output = output
    app.led = UARTLEDController(None, output=output, monotonic_now=clock.now,
                               background_scheduler=False)
    app.audio.play_owned = lambda *args, **kwargs: None
    app.audio.play_pcm_stream_owned = lambda *args, **kwargs: None
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter('/synthetic-only', lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)
    events = []
    original = stand.inject_physical

    async def observe(payload):
        result = await original(payload)
        events.append((payload['_source'], payload['type'], result))
        return result

    stand.inject_physical = observe

    async def edge(button, down):
        hid.feed_key(button + 1 if button else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)
        output.flush()
        assert events and events[-1][0] == 'physical_hid'
        return events[-1][2]

    async def advance(seconds):
        await h.advance(seconds)
        await app.flush_silent_hold_timers()
        await app.flush_game_timers()
        output.flush()

    async def tap(button, held=.07):
        press = await edge(button, True)
        await advance(held)
        release = await edge(button, False)
        await advance(.04)
        return press, release

    def state():
        return app.canonical_runtime.sessions['stand']

    async def silence():
        assert state().handset == 'down'
        assert not app._active_audio.get('stand')
        assert stand.operator.snapshot()['alert'] is None

    try:
        if release_silent_entry:
            await tap(6, 5.2)
        else:
            await edge(6, True)
            await advance(5.2)
        assert state().mode == ('menu_ready' if runtime_mode == 'exhibition' else 'root_menu')
        assert state().handset == 'down'
        yield h, light_wire, state, edge, advance, tap, silence
    finally:
        await stand.aclose()
        output.close()
        transport.close()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('unassigned', [5, 6])
@pytest.mark.parametrize('feedback', ['game_success', 'game_retry'])
async def test_unused_physical_button_cannot_cut_quiet_catch_light_feedback(unassigned, feedback, protocol):
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        # These cases exercise the four-key game for the youngest children.
        # Older age bands can deliberately play 5, 6 and 7.
        state().age_band = '1-3'
        led = h.stand.application.led.exhibition_effects
        await tap(1)
        assert (await tap(2))[0]['reason'] == 'game_started'
        assert state().active_game_id == 'catch_light'
        assert state().game_engine_state.target == 1
        r, _ = await tap(1 if feedback == 'game_success' else 2)
        assert r['reason'] == ('game_progress' if feedback == 'game_success' else 'game_retry')
        assert led.wave_phase == feedback
        owner = led.effect
        cursor = len(wire.lines)
        r = await edge(unassigned, True)
        await silence()
        assert r['reason'] == 'game_ignored'
        assert (led.effect, led.wave_phase, wire.lines[cursor:]) == (owner, feedback, [])
        await advance(.07)
        await edge(unassigned, False)
        await advance(.04)
        await advance(.45)
        assert led.effect == 'idle'
        assert wire.snapshot() == ({13} if feedback == 'game_success' else {14})
        await silence()


async def test_reported_quiet_game_fast_series_and_back_not_help():
    async with phone() as (h, _, state, edge, advance, tap, silence):
        # These cases exercise the four-key game for the youngest children.
        # Older age bands can deliberately play 5, 6 and 7.
        state().age_band = '1-3'
        await tap(1)
        assert (await tap(2))[0]['reason'] == 'game_started'
        for slot in range(1, 5):
            assert (await tap(slot))[0]['reason'] == 'game_progress'
            assert state().game_engine_state.round == slot
            await silence()
        assert (await tap(5))[0]['reason'] == 'game_ignored'
        assert state().game_engine_state.round == 4
        await silence()
        r, s = await tap(7)
        assert r['reason'] == 'game_exit_pending'
        assert s['reason'] == 'game_exit_aborted'
        assert state().mode == 'game_active'
        await tap(7, 1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        await tap(7)
        assert state().mode == 'root_menu'
        await silence()
        assert (await tap(5))[0]['reason'] == 'help_priority'
        assert state().mode == 'wellbeing_check'
        assert h.stand.operator.snapshot()['alert']['kind'] == 'help_button'
        await tap(7)
        assert state().mode == 'root_menu'
        await silence()


async def test_unassigned_does_not_mask_real_seven_in_free_lights():
    async with phone() as (_, _, state, edge, advance, tap, silence):
        await tap(1)
        await advance(.09)
        assert (await tap(1))[0]['reason'] == 'game_started'
        assert state().active_game_id == 'free_lights'
        for cursor in (5, 6, 7):
            r, s = await tap(cursor)
            assert (s if cursor == 7 else r)['reason'] == 'game_free_play'
        assert state().mode == 'game_active'
        await silence()
        await tap(7, 1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        await silence()


@pytest.mark.parametrize('button', [5, 6])
async def test_short_back_owns_frame_even_while_confirmed_light_wave_is_live(button):
    async with phone() as (h, wire, state, edge, advance, tap, silence):
        # These cases exercise the four-key game for the youngest children.
        # Older age bands can deliberately play 5, 6 and 7.
        state().age_band = '1-3'
        led = h.stand.application.led.exhibition_effects
        await tap(1)
        await tap(2)
        await tap(1)
        assert led.wave_phase == 'game_success'
        await tap(button)
        assert (await tap(7))[1]['reason'] == 'game_exit_aborted'
        assert state().mode == 'game_active'
        await tap(7, 1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        assert led.wave_phase != 'game_success'
        await advance(.55)
        assert led.wave_phase != 'game_success'
        assert state().mode == 'game_menu'
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
@pytest.mark.parametrize('seven_first', [False, True])
async def test_unassigned_five_also_invalidates_the_entire_overlapping_seven_hold(protocol, runtime, seven_first):
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        # These cases exercise the four-key game for the youngest children.
        # Older age bands can deliberately play 5, 6 and 7.
        state().age_band = '1-3'
        await tap(1)
        await tap(2)
        run = state().game_engine_state.run_id
        a, b = (7, 5) if seven_first else (5, 7)
        await edge(a, True)
        if seven_first:
            await advance(.65)
            assert state().game_engine_state.seven_exit_phase == 'progress'
        await edge(b, True)
        assert state().game_engine_state.held == (5, 7)
        assert state().game_engine_state.seven_exit_phase == 'idle'
        assert state().game_engine_state.round == 0
        await edge(5, False)
        await advance(2.)
        assert state().mode == 'game_active' and state().game_engine_state.run_id == run
        await edge(7, False)
        assert state().game_engine_state.held == ()
        await advance(.16)  # Distinct next HID down after release/debounce.
        assert (await edge(7, True))['reason'] == 'game_exit_pending'
        await advance(1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        await edge(7, False)
        assert state().mode == 'game_menu'
        await silence()


@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_silent_activation_key_released_after_game_entry_does_not_block_fresh_solo_exit(runtime):
    async with phone(runtime_mode=runtime, release_silent_entry=False) as (h, wire, state, edge, advance, tap, silence):
        assert state().silent_entry_completed and 6 in state().accepted_buttons_down
        await tap(1)
        await tap(5)
        assert state().active_game_id == 'press_together'
        assert state().game_engine_state.held == (6,)
        await edge(6, False)
        assert 6 not in state().accepted_buttons_down
        assert state().game_engine_state.held == ()
        assert (await edge(7, True))['reason'] == 'game_exit_pending'
        await advance(1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        await edge(7, False)
        await silence()
