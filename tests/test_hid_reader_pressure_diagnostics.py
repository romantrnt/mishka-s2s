"""Closed HID pressure observations, independent of edge/fault authority."""
from types import SimpleNamespace

import pytest

from app.foundation import input_adapters as module
from app.foundation.input_adapters import KeyboardHIDInputAdapter as Adapter
from app.foundation.stand import HardwareIntegrationStand

COUNTS = ('raw_presses', 'raw_releases', 'raw_repeats', 'suppressed_duplicates',
          'read_attempts', 'read_batches', 'full_read_batches')
TIMES = ('read_attempt_gap_max_ms', 'sleep_overshoot_max_ms')
KEYS = COUNTS + TIMES


def event(kind, code, value=0):
    return Adapter.EVENT_STRUCT.pack(10, 0, kind, code, value)


REPORT = event(0, 0)
DROPPED = event(0, 3)


def adapter():
    emitted, errors = [], []
    value = Adapter('/synthetic-not-opened', emitted.append, on_error=errors.append, debounce_ms=0)
    value._fd = 123
    value._ready = True
    value._status = 'active'
    value._pressed.add(value.KEY_SPACE)
    value._known_levels = set(value.SUPPORTED_KEY_CODES)
    return value, emitted, errors


def observed(value):
    result = value.diagnostics()
    return {key: result[key] for key in KEYS}


def test_supported_press_release_repeat_and_same_level_suppression_remain_distinct():
    value, emitted, errors = adapter()
    for code, edge in ((57, 1), (57, 2), (57, 0), (57, 0), (57, 1), (2, 1), (2, 0), (30, 1), (57, 9)):
        value.feed_key(code, edge, timestamp=20.)
    result = observed(value)
    assert [result[key] for key in COUNTS[:4]] == [3, 3, 1, 2]
    assert [item.type for item in emitted] == ['SpaceReleased', 'SpacePressed', 'ButtonPressed', 'ButtonReleased']
    assert not errors
    assert all(type(result[key]) is int for key in COUNTS)
    assert all(type(result[key]) is float for key in TIMES)


@pytest.mark.parametrize('sleep_elapsed,gap,overshoot', [(.05, 50., 0.), (.25, 250., 200.)])
def test_synthetic_burst_and_reader_stall_differ_without_changing_loss_policy(
        monkeypatch, sleep_elapsed, gap, overshoot):
    value, emitted, errors = adapter()
    clock, sleeps, reads = [100.], [], []
    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += sleep_elapsed
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock[0],
                                                      time=lambda: 0., sleep=sleep))
    chunks = iter((BlockingIOError(), event(1, 57, 2) * 32, DROPPED + event(1, 57, 0)))
    def read(fd, count):
        reads.append(count)
        next_chunk = next(chunks)
        if isinstance(next_chunk, Exception):
            raise next_chunk
        return next_chunk
    monkeypatch.setattr(module.os, 'read', read)
    value._run()
    result = observed(value)
    assert result['read_attempts'] == 3 and result['read_batches'] == 2 and result['full_read_batches'] == 1
    assert result['raw_repeats'] == 32 and result['read_attempt_gap_max_ms'] == pytest.approx(gap)
    assert result['sleep_overshoot_max_ms'] == pytest.approx(overshoot)
    assert sleeps == [.05] and reads == [Adapter.EVENT_STRUCT.size * 32] * 3
    assert not emitted and errors == [{'kind': 'input_desynchronized'}]
    assert not value.is_ready() and value._stop.is_set() and value._desynchronized
    assert not value._pressed and not value._known_levels
    before = observed(value)
    value.feed_key(57, 0, timestamp=200.)
    assert observed(value) == before and not emitted


@pytest.mark.parametrize('bad_clock', [float('nan'), float('inf'), -float('inf'), True, 'PRIVATE_TIME', 10**400])
def test_unusable_observer_clock_cannot_change_reader_fault_or_emit_unbounded_values(monkeypatch, bad_clock):
    value, emitted, errors = adapter()
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: bad_clock))
    chunks = iter((REPORT, REPORT, DROPPED))
    monkeypatch.setattr(module.os, 'read', lambda *args: next(chunks))
    value._run()
    result = observed(value)
    assert result['read_attempts'] == result['read_batches'] == 3
    assert [result[key] for key in TIMES] == [0., 0.]
    assert not emitted and errors == [{'kind': 'input_desynchronized'}]


def test_relative_clock_backwards_and_extreme_forward_are_clamped(monkeypatch):
    value, _, errors = adapter()
    times = iter((10., 9., 1e308))
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: next(times)))
    chunks = iter((REPORT, REPORT, DROPPED))
    monkeypatch.setattr(module.os, 'read', lambda *args: next(chunks))
    value._run()
    assert observed(value)['read_attempt_gap_max_ms'] == 60000.
    assert errors == [{'kind': 'input_desynchronized'}]


def test_observer_clock_exception_does_not_invent_reader_exception(monkeypatch):
    value, _, errors = adapter()
    def unavailable():
        raise RuntimeError('PRIVATE_CLOCK_DETAIL')
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=unavailable))
    chunks = iter((REPORT, DROPPED))
    monkeypatch.setattr(module.os, 'read', lambda *args: next(chunks))
    value._run()
    assert errors == [{'kind': 'input_desynchronized'}]
    assert observed(value)['read_attempt_gap_max_ms'] == 0.


def test_new_reader_generation_resets_only_new_observations_and_returns_detached_snapshot(monkeypatch):
    value, _, _ = adapter()
    value.feed_key(57, 2, timestamp=10.)
    legacy_raw = value.diagnostics()['raw_key_events']
    value._ready = False
    monkeypatch.setattr(module.os, 'open', lambda *args: 123)
    monkeypatch.setattr(module.fcntl, 'ioctl', lambda *args: None)
    monkeypatch.setattr(module.threading, 'Thread', lambda **kwargs: SimpleNamespace(
        start=lambda: None, is_alive=lambda: False))
    value.open()
    result = observed(value)
    assert all(result[key] == 0 for key in KEYS)
    assert value.diagnostics()['raw_key_events'] == legacy_raw
    result['raw_repeats'] = 999
    assert observed(value)['raw_repeats'] == 0


def test_counter_saturation_and_projection_accept_only_closed_bounded_numbers():
    value, _, _ = adapter()
    for key in COUNTS:
        value._reader_stats[key] = 2**63 - 1
    value.feed_key(57, 1, timestamp=10.)
    value.feed_key(57, 2, timestamp=10.)
    assert all(observed(value)[key] == 2**63 - 1 for key in COUNTS)
    result = HardwareIntegrationStand._safe_input_diagnostics({
        **observed(value), 'device_path': 'PRIVATE_PATH', 'text': 'PRIVATE_TEXT',
        'unknown_count': 123, 'unknown_ms': 100.})
    assert all(result[key] == 2**63 - 1 for key in COUNTS)
    assert all(result[key] == 0. for key in TIMES)
    assert not any(key in result for key in ('device_path', 'text', 'unknown_count', 'unknown_ms'))


@pytest.mark.parametrize('bad', [True, -1, 2**63, 10**400, float('nan'), float('inf'), 'PRIVATE_NUMBER', None])
def test_public_projection_rejects_invalid_count_and_duration_types(bad):
    result = HardwareIntegrationStand._safe_input_diagnostics({key: bad for key in KEYS})
    assert not any(key in result for key in KEYS)


def test_public_projection_duration_bounds_and_types():
    result = HardwareIntegrationStand._safe_input_diagnostics({
        'read_attempt_gap_max_ms': 60000., 'sleep_overshoot_max_ms': 60000.001,
        'raw_repeats': 3., 'raw_presses': 3})
    assert result['read_attempt_gap_max_ms'] == 60000.
    assert 'sleep_overshoot_max_ms' not in result and 'raw_repeats' not in result
    assert result['raw_presses'] == 3
