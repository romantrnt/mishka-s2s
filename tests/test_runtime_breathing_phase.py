"""Runtime lighting timings at binary output boundaries; fake monotonic clock only."""
import pytest

from app.foundation.lighting import (
    LIGHTING_ELEMENT_IDS, ExhibitionLightingEngine, FakeLightingOutput, LightingCommand,
)


def engine():
    return ExhibitionLightingEngine(FakeLightingOutput(), background_scheduler=False)


def all_elements(state, duration=0):
    return tuple(LightingCommand(element, state, duration) for element in LIGHTING_ELEMENT_IDS)


def test_default_breathing_matches_explicit_default_bytes_and_timings():
    original, configured = engine(), engine()
    original.start_breathing(now=0.)
    configured.start_breathing(now=0., phase_duration_ms=1000)
    # Emit one complete rise. A preparatory clear would cause a visible flash.
    assert configured.output.batches == [all_elements(1, 1000)]
    for now in (.999, 1., 1.999, 2., 5.):
        assert original.advance(now) == configured.advance(now)
    assert original.output.batches == configured.output.batches
    assert [command.to_wire() for command in original.output.commands] == [
        command.to_wire() for command in configured.output.commands]
    assert configured.output.batches[1] == all_elements(0, 1000)


@pytest.mark.parametrize('duration', [500, 1800, 3000])
def test_custom_breathing_uses_selected_phase_and_binary_fades(duration):
    led = engine()
    snapshot = led.start_breathing(now=0., phase_duration_ms=duration)
    assert snapshot['breathing_phase_ms'] == duration
    assert led.output.batches[-1] == all_elements(1, duration)
    assert led.advance(duration / 1000 - .001) is None
    led.advance(duration / 1000 + .000001)
    assert led.output.batches[-1] == all_elements(0, duration)
    led.advance(duration * 2 / 1000 + .000001)
    assert led.output.batches[-1] == all_elements(1, duration)
    assert all(command.state in (0, 1) for command in led.output.commands)


def test_new_breathing_duration_owns_new_cycle_and_cancel_revokes_it():
    led = engine()
    led.start_breathing(now=0., phase_duration_ms=1800)
    generation = led.generation
    led.start_breathing(now=.4, phase_duration_ms=1800)
    assert led.generation == generation and led.started_at_monotonic == 0.
    led.start_breathing(now=.5, phase_duration_ms=500)
    assert led.generation == generation + 1 and led.started_at_monotonic == .5
    assert led.advance(.999) is None
    led.advance(1.)
    assert led.output.batches[-1] == all_elements(0, 500)
    led.cancel_effects()
    commands = list(led.output.commands)
    assert led.advance(100.) is None and led.output.commands == commands
    led.start_breathing(now=100.)
    assert led.output.batches[-1] == all_elements(1, 1000)


def test_element_retarget_preserves_custom_breathing_cycle():
    led = engine()
    led.start_breathing(now=0., elements=(1,), phase_duration_ms=1800)
    led.start_breathing(now=.7, elements=(2,), phase_duration_ms=1800)
    assert led.started_at_monotonic == 0.
    led.advance(1.800001)
    assert led.output.batches[-1][2] == LightingCommand(2, 0, 1800)


def test_handset_required_keeps_invitation_cycle_and_special_transitions():
    original, configured = engine(), engine()
    original.start_breathing(now=0., elements=(1,), phase='handset_required')
    configured.start_breathing(now=0., elements=(1,), phase='handset_required', phase_duration_ms=3000)
    generation = configured.generation
    configured.start_breathing(now=.2, elements=(1,), phase='handset_required', phase_duration_ms=500)
    assert configured.generation == generation
    for now in (.649, .65, 1.899, 2.099, 2.1, 2.75):
        assert original.advance(now) == configured.advance(now)
    assert original.output.batches == configured.output.batches
    assert [batch[1] for batch in configured.output.batches] == [
        LightingCommand(1, 1, 5000), LightingCommand(1, 0, 1250),
        LightingCommand(1, 1, 5000), LightingCommand(1, 0, 1250),
    ]


def test_profile_ready_after_custom_breathing_keeps_fixed_wave_and_phase():
    original, configured = engine(), engine()
    original.start_breathing(now=0.)
    configured.start_breathing(now=0., phase_duration_ms=3000)
    original.start_profile_ready(now=1.)
    previous = len(configured.output.batches)
    configured.start_profile_ready(now=1.)
    for stage in range(1, 8):
        now = 1. + stage * .120001
        assert original.advance(now) == configured.advance(now)
    assert configured.output.batches[previous:] == original.output.batches[previous:]
    assert configured.output.batches[-1] == all_elements(1, 1000)
    assert configured.breathing_phase == 'profile_ready'


@pytest.mark.parametrize('duration', [None, True, False, '1000', 1000., 499, 3001,
                                    float('nan'), float('inf'), 10**400])
def test_invalid_breathing_duration_does_not_replace_owner(duration):
    led = engine()
    led.start_breathing(now=0.)
    snapshot, batches = led.snapshot(), list(led.output.batches)
    with pytest.raises(ValueError):
        led.start_breathing(now=.5, phase_duration_ms=duration)
    assert led.snapshot() == snapshot and led.output.batches == batches


@pytest.mark.parametrize('method,default,custom', [
    ('start_game_ripple', 140, 300), ('start_game_success_wave', 80, 200),
    ('start_game_retry_blink', 90, 240),
])
def test_game_timing_preserves_default_geometry_and_snapshots_next_effect(method, default, custom):
    original, configured = engine(), engine()
    getattr(original, method)(4, now=0.)
    getattr(configured, method)(4, now=0., stage_duration_ms=default)
    assert original.output.batches == configured.output.batches
    assert original._wave_groups == configured._wave_groups
    old_generation = configured.generation
    groups = configured._wave_groups
    getattr(configured, method)(4, now=1., stage_duration_ms=custom)
    assert configured.generation == old_generation + 1
    assert configured._wave_groups == groups and configured.snapshot()['wave_stage_ms'] == custom
    assert configured.advance(1. + custom / 1000 - .001) is None
    configured.advance(1. + custom / 1000 + .000001)
    assert configured.wave_stage == 1
    assert all(command.transition_ms == custom for command in configured.output.batches[-1])
    configured.cancel_effects()
    count = len(configured.output.commands)
    assert configured.advance(100.) is None and len(configured.output.commands) == count


@pytest.mark.parametrize('method,low,high', [
    ('start_game_ripple', 80, 400), ('start_game_success_wave', 40, 240),
    ('start_game_retry_blink', 40, 270),
])
def test_game_timing_bounds_validate_before_replacing_owner(method, low, high):
    led = engine()
    led.start_breathing(now=0.)
    snapshot = led.snapshot()
    for value in (True, 140., None, low - 1, high + 1):
        with pytest.raises(ValueError):
            getattr(led, method)(4, now=.5, stage_duration_ms=value)
        assert led.snapshot() == snapshot
    getattr(led, method)(4, now=1., stage_duration_ms=low)
    assert led.snapshot()['wave_stage_ms'] == low
    getattr(led, method)(4, now=2., stage_duration_ms=high)
    assert led.snapshot()['wave_stage_ms'] == high


@pytest.mark.parametrize('method', ['start_game_success_wave', 'start_game_retry_blink'])
@pytest.mark.parametrize('duration', [500, 2500, 3000])
def test_game_handoff_freezes_breathing_phase_for_the_owned_wave(method, duration):
    led = engine()
    desired = {'phase_ms': duration}
    getattr(led, method)(4, now=0., stage_duration_ms=120,
        final_breathing_elements=(1, 2), final_breathing_phase='press_together',
        final_breathing_phase_duration_ms=desired['phase_ms'])
    generation = led.generation
    desired['phase_ms'] = 1000
    for stage in range(1, 5):
        led.advance(stage * .120001)
    assert led.effect == 'breathing' and led.generation == generation
    assert led.snapshot()['breathing_phase_ms'] == duration
    assert led.output.batches[-1] == tuple(
        LightingCommand(element, int(element in (1, 2)), duration)
        for element in LIGHTING_ELEMENT_IDS)
    started = led.started_at_monotonic
    assert led.advance(started + duration / 1000 - .001) is None
    led.advance(started + duration / 1000 + .000001)
    assert led.output.batches[-1] == all_elements(0, duration)


@pytest.mark.parametrize('method', ['start_game_success_wave', 'start_game_retry_blink'])
@pytest.mark.parametrize('phase', ['profile_ready', 'handset_required'])
def test_game_handoff_keeps_special_breathing_phases_fixed(method, phase):
    led = engine()
    getattr(led, method)(4, now=0., final_breathing_elements=(1,),
        final_breathing_phase=phase, final_breathing_phase_duration_ms=2500)
    stage_ms = led.snapshot()['wave_stage_ms']
    for stage in range(1, 5):
        led.advance(stage * (stage_ms / 1000 + .000001))
    assert led.snapshot()['breathing_phase_ms'] == 1000
    assert led.output.batches[-1][1].transition_ms == (5000 if phase == 'handset_required' else 1000)


@pytest.mark.parametrize('method', ['start_game_success_wave', 'start_game_retry_blink'])
def test_invalid_final_breathing_duration_cannot_replace_game_owner(method):
    led = engine()
    led.start_breathing(now=0.)
    snapshot = led.snapshot()
    for value in (None, True, 500., 499, 3001):
        with pytest.raises(ValueError):
            getattr(led, method)(4, now=.1, final_breathing_elements=(1,),
                final_breathing_phase_duration_ms=value)
        assert led.snapshot() == snapshot


def test_optional_element_error_cannot_stop_the_breathing_owner_or_leak_to_another_effect():
    led = engine()
    led.start_breathing(now=0., elements=(2, 7), phase='handset_required')
    calls = []

    def unavailable():
        calls.append(True)
        raise RuntimeError('synthetic')

    led.watch_breathing_element(2, unavailable)
    led.advance(.2, force=True)
    assert not calls
    led.advance(2.2)
    assert len(calls) == 1 and led.last_error['detail'] == 'breathing_gate'
    assert led.output.batches[-1][2] == LightingCommand(2, 0, 0)
    assert led.output.batches[-1][7] == LightingCommand(7, 1, 5000)
    led.cancel_effects()
    led.start_breathing(now=3., elements=(2,), phase='handset_required')
    led.advance(5.2)
    assert len(calls) == 1
    assert led.output.batches[-1][2] == LightingCommand(2, 1, 5000)
