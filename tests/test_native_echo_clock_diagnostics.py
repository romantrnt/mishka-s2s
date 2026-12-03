"""Synthetic clock metadata only; no devices, providers or acoustic acceptance."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation import native_echo


FAULTS = {'adc_future', 'adc_age', 'current_backwards', 'adc_step',
          'unpaired_render_epoch', 'render_ahead'}
DELTAS = {'adc_age', 'current_step', 'adc_step', 'render_lead'}


@pytest.fixture
def frontend(monkeypatch):
    library = SimpleNamespace(speex_echo_state_init=lambda *args: 1,
        speex_echo_ctl=lambda *args: 0, speex_echo_state_reset=lambda *args: None,
        speex_echo_state_destroy=lambda *args: None)
    monkeypatch.setattr(native_echo, '_library', lambda: library)
    value = native_echo.NativeEchoFrontend()
    yield value
    value.close()


def reject(frontend, fault):
    adc, now = 100., 100.032
    if fault == 'adc_future': adc = now + .01
    elif fault == 'adc_age': adc = now - .6
    elif fault == 'current_backwards': frontend._current = now + .02
    elif fault == 'adc_step': frontend._capture_end = adc - .01
    elif fault == 'unpaired_render_epoch': frontend._render_when = now - .6
    elif fault == 'render_ahead':
        frontend._render_when, frontend._clock_paired = now + .6, True
    frame = np.linspace(-.01, .01, 512, dtype=np.float32)
    result = frontend.capture(frame, adc, now)
    return frame, result


@pytest.mark.parametrize('fault', sorted(FAULTS))
def test_each_existing_clock_predicate_has_its_own_causal_counter(frontend, fault):
    frame, result = reject(frontend, fault)
    diag = frontend.diagnostics()
    assert diag['capture_clock_faults'] == {key: int(key == fault) for key in FAULTS}
    assert diag['rejected_capture'] == diag['resets'] == 1
    assert diag['last_rejection'] == 'capture_clock' and diag['reason'] == 'invalid_timeline'
    assert not diag['ready'] and not diag['continuation_ready']
    assert np.array_equal(frame, result) and diag['buffered_samples'] == 0


def test_overlapping_predicates_count_all_without_multiple_rejections(frontend):
    frontend._current, frontend._capture_end, frontend._render_when = 101., 99., 102.
    frame = np.zeros(512, np.float32)
    assert np.array_equal(frontend.capture(frame, 100.1, 100.), frame)
    diag = frontend.diagnostics()
    assert diag['capture_clock_faults'] == {key: int(key != 'adc_age') for key in FAULTS}
    assert diag['rejected_capture'] == diag['resets'] == 1
    assert diag['capture_clock_deltas_ms']['current_step']['last'] == -1000.
    assert diag['capture_clock_deltas_ms']['adc_step']['last'] == 1100.
    assert diag['capture_clock_deltas_ms']['render_lead']['last'] == 2000.


def test_counter_and_relative_delta_bounds_privacy_and_defensive_snapshot(frontend):
    frontend._capture_clock_faults['adc_future'] = 2**63 - 1
    frontend._current = 4_000_000_000.
    frontend._capture_end = 3_000_000_000.
    frontend._render_when = 2_000_000_000.
    frontend.capture(np.zeros(512, np.float32), 1_000_000_000., 1.)
    diag = frontend.diagnostics()
    assert set(diag['capture_clock_faults']) == FAULTS
    assert set(diag['capture_clock_deltas_ms']) == DELTAS
    assert diag['capture_clock_faults']['adc_future'] == 2**63 - 1
    for stats in diag['capture_clock_deltas_ms'].values():
        assert set(stats) == {'last', 'min', 'max'}
        assert all(type(value) is float and np.isfinite(value) and abs(value) <= 60_000 for value in stats.values())
    # Neither samples nor absolute clocks, identifiers, or mutable internals escape.
    encoded = json.dumps({key: diag[key] for key in ('capture_clock_faults', 'capture_clock_deltas_ms')}, allow_nan=False)
    assert all(value not in encoded for value in ('4000000000', '3000000000', '2000000000', '1000000000', 'samples', 'device', 'session', 'text'))
    diag['capture_clock_faults']['adc_future'] = -1
    diag['capture_clock_deltas_ms']['adc_age']['last'] = float('nan')
    fresh = frontend.diagnostics()
    assert fresh['capture_clock_faults']['adc_future'] == 2**63 - 1
    assert fresh['capture_clock_deltas_ms']['adc_age']['last'] == -60_000.


def test_fixed_empty_schema_and_observation_retention_across_resets(frontend):
    initial = frontend.diagnostics()
    assert initial['capture_clock_faults'] == {key: 0 for key in FAULTS}
    assert initial['capture_clock_deltas_ms'] == {key: {'last': None, 'min': None, 'max': None} for key in DELTAS}
    reject(frontend, 'adc_step')
    observed = frontend.diagnostics()
    frontend.reset('device_changed')
    assert frontend.diagnostics()['capture_clock_faults'] == observed['capture_clock_faults']
    assert frontend.diagnostics()['capture_clock_deltas_ms'] == observed['capture_clock_deltas_ms']
    # The next rejection has no previous capture boundary: last is unavailable,
    # while its earlier extrema remain evidence of that earlier observation.
    reject(frontend, 'adc_age')
    stats = frontend.diagnostics()['capture_clock_deltas_ms']['adc_step']
    assert stats['last'] is None and stats['min'] == stats['max'] == 10.
    age = frontend.diagnostics()['capture_clock_deltas_ms']['adc_age']
    assert age == {'last': 600., 'min': 32., 'max': 600.}


def test_diagnostic_observer_error_cannot_change_rejection_or_capture_pcm(frontend, monkeypatch):
    def unavailable(*args):
        raise RuntimeError('synthetic diagnostic failure')
    monkeypatch.setattr(frontend, '_observe_capture_clock_fault', unavailable)
    frontend._ready = frontend._continuation_ready = True
    frame, result = reject(frontend, 'adc_future')
    assert np.array_equal(frame, result)
    diag = frontend.diagnostics()
    assert diag['rejected_capture'] == diag['resets'] == 1
    assert diag['last_rejection'] == 'capture_clock' and not diag['ready']
    assert not diag['continuation_ready'] and not any(diag['capture_clock_faults'].values())


@pytest.mark.parametrize(('adc', 'now', 'status'), [
    (float('nan'), 100., None), (100., float('inf'), None),
    (True, 100., None), (0., 100., None), (100., 100.032, 'input_overflow'),
])
def test_invalid_metadata_or_status_keeps_original_format_path(frontend, adc, now, status):
    frame = np.zeros(512, np.float32)
    assert np.array_equal(frontend.capture(frame, adc, now, status), frame)
    diag = frontend.diagnostics()
    assert diag['last_rejection'] == 'capture_format'
    assert not any(diag['capture_clock_faults'].values())
    assert all(stats == {'last': None, 'min': None, 'max': None}
               for stats in diag['capture_clock_deltas_ms'].values())
    json.dumps(diag, allow_nan=False)


@pytest.mark.parametrize(('adc_offset', 'age', 'backwards'), [
    (0., 0., False), (.007999, .032, False), (-.007999, .5, False),
    (.008001, .032, False), (-.008001, .032, False), (0., .500001, False),
    (0., -.000001, False), (0., .032, True),
])
def test_original_guard_thresholds_and_pass_fail_pcm_semantics_are_unchanged(
        frontend, adc_offset, age, backwards):
    adc, expected = 100. + adc_offset, 100.
    now = adc + age
    previous = now + .000001 if backwards else now
    frontend._current, frontend._capture_end = previous, expected
    original_rejects = (not 0 <= now - adc <= frontend.MAX_CLOCK_AGE
        or now < previous or abs(adc - expected) > frontend.MAX_ADC_DRIFT)
    frame = np.full(512, .01, np.float32)
    assert np.array_equal(frontend.capture(frame, adc, now), frame)
    diag = frontend.diagnostics()
    assert bool(diag['rejected_capture']) is original_rejects
    assert diag['capture_frames'] == int(not original_rejects)
    assert not diag['ready']  # Same idle/no-render behavior, not a resync fix.
    if not original_rejects:
        assert not any(diag['capture_clock_faults'].values())
