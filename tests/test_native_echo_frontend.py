"""Actual SpeexDSP probes; synthetic PCM is never acoustic phone acceptance."""

import math

import numpy as np
import pytest

from app.foundation import native_echo
from app.foundation.native_echo import NativeEchoFrontend


@pytest.fixture
def frontend():
    value = NativeEchoFrontend()
    if not value.available:
        pytest.skip("installed libspeexdsp required for the native DSP probe")
    try:
        yield value
    finally:
        value.close()


def _rms(values):
    return math.sqrt(float(np.mean(np.asarray(values, dtype=np.float64) ** 2)))


def _run(frontend, far, rec, rate=16_000, chunks=(2000,), dac_lead=0):
    """Independent same-clock blocking-playback/callback simulation."""
    rendered = 0
    chunk_index = 0
    output = []
    for position in range(0, len(rec), 512):
        while rendered / rate < (position + 512) / 16_000 and rendered < len(far):
            count = chunks[chunk_index % len(chunks)]
            values = far[rendered:rendered + count]
            assert frontend.render(values, rate, 100 + dac_lead + rendered / rate)
            rendered += len(values)
            chunk_index += 1
        frame = rec[position:position + 512]
        clean = frontend.capture(frame, 100 + position / 16_000, 100 + (position + 512) / 16_000)
        assert clean.shape == frame.shape and clean.dtype == np.float32
        assert np.isfinite(clean).all() and np.max(np.abs(clean)) <= 1
        output.append(clean)
    return np.concatenate(output)


def _signals(frames=250):
    rng = np.random.default_rng(42)
    far = rng.normal(0, .1, frames * 512).astype(np.float32)
    echo = np.zeros_like(far)
    echo[1600:] = .5 * far[:-1600]
    echo[2300:] += .12 * far[:-2300]
    near = rng.normal(0, .04, len(far)).astype(np.float32)
    near[:150 * 512] = 0
    return far, echo, near


def test_real_echo_reduction_and_double_talk_survives(frontend):
    far, echo, near = _signals()
    result = _run(frontend, far, echo + near)
    steady = slice(100 * 512, 140 * 512)
    assert 20 * math.log10(_rms(echo[steady]) / _rms(result[steady])) > 15
    speech = slice(200 * 512, 245 * 512)
    assert np.corrcoef(near[speech], result[speech])[0, 1] > .85
    assert .6 < _rms(result[speech]) / _rms(near[speech]) < 1.3
    assert frontend.ready
    diag = frontend.diagnostics()
    assert diag["reason"] == "synchronized" and diag["capture_frames"] == 250
    assert diag["buffered_samples"] <= 32_000
    assert all(not isinstance(value, (np.ndarray, bytes)) for value in diag.values())


def test_quiet_near_end_speech_without_echo_is_not_an_energy_gate(frontend):
    t = np.arange(512 * 150) / 16_000
    envelope = np.maximum(0, np.sin(2 * np.pi * 2.7 * t))
    near = (.012 * envelope * (np.sin(2 * np.pi * 213 * t)
                              + .3 * np.sin(2 * np.pi * 426 * t))).astype(np.float32)
    clean = _run(frontend, np.zeros_like(near), near)
    original, current = near[512 * 30:], clean[512 * 30:]
    assert np.corrcoef(original, current)[0, 1] > .9
    assert _rms(current) > .6 * _rms(original)
    assert frontend.ready


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_stateful_reference_resampling_is_rechunk_invariant(rate):
    # Analytic band-limited signal gives an independent 16k microphone reference.
    duration = 512 * 180 / 16_000
    def signal(t):
        return (.075 * np.sin(2 * np.pi * 349 * t) + .05 * np.sin(2 * np.pi * 691 * t)
                + .045 * np.sin(2 * np.pi * 1237 * t)).astype(np.float32)
    far = signal(np.arange(math.ceil(rate * duration)) / rate)
    # Backdated resampler output needs the actual device's DAC lookahead.
    # A 100 ms DAC lead plus 100 ms acoustic delay keeps the physical timeline.
    echo = .5 * signal(np.arange(512 * 180) / 16_000 - .20)
    echo[:3200] = 0
    results = []
    for chunks in ((int(rate / 8),), (137, 719, 1024, 37, 1871)):
        frontend = NativeEchoFrontend()
        if not frontend.available:
            pytest.skip("installed libspeexdsp required for the native DSP probe")
        try:
            results.append(_run(frontend, far, echo, rate, chunks, dac_lead=.1))
            assert frontend.ready
        finally:
            frontend.close()
    # Same reference after independently sized playback writes, including fractional phases.
    assert np.max(np.abs(results[0] - results[1])) < .001
    assert 20 * math.log10(_rms(echo[-512 * 40:]) / _rms(results[0][-512 * 40:])) > 20


def test_available_does_not_grant_ready_without_valid_clocks(frontend):
    frame = np.full((512, 1), .01, np.float32)
    assert frontend.available and not frontend.ready
    assert np.array_equal(frontend.capture(frame, 100, 100.032), frame)
    assert not frontend.ready
    assert frontend.render(np.zeros(2000, np.float32), 16_000, 100.032)
    for n in range(1, 4):
        frontend.capture(frame, 100 + n * .032, 100 + (n + 1) * .032)
        assert frontend.ready is (n >= 3)


@pytest.mark.parametrize("bad_clock", [(0, 100), (100, float("nan")),
                                       (100, 99.9), (100, 100.6), (99, 99.032)])
def test_invalid_or_nonmonotonic_capture_revokes_ready(frontend, bad_clock):
    far, echo, _ = _signals(8)
    _run(frontend, far, echo)
    assert frontend.ready
    frame = np.linspace(-.1, .1, 512, dtype=np.float32)
    assert np.array_equal(frontend.capture(frame, *bad_clock), frame)
    assert not frontend.ready
    assert frontend.diagnostics()["buffered_samples"] == 0


def test_overflow_status_and_cancel_never_leave_ready(frontend):
    far, echo, _ = _signals(8)
    _run(frontend, far, echo)
    assert frontend.ready
    frame = echo[:512]
    assert np.array_equal(frontend.capture(frame, 100.256, 100.288, status="input_overflow"), frame)
    assert not frontend.ready
    # Repeated error reports do not extend the original quarantine indefinitely.
    for _ in range(10):
        frontend.capture(frame, 100.256, 100.288, status="input_overflow")
    for n in range(10, 30):
        t = 100 + n * .032
        assert frontend.render(np.zeros(512, np.float32), 16_000, t)
        frontend.capture(frame, t, t + .032)
    assert frontend.ready
    frontend.reset("cancelled")
    assert not frontend.ready
    assert frontend.diagnostics()["buffered_samples"] == 0
    frontend.close()
    frontend.close()
    assert not frontend.available and not frontend.ready


def test_unconsumed_render_is_bounded_and_backwards_render_rejected(frontend):
    block = np.zeros(2000, np.float32)
    assert frontend.render(block, 16_000, 100)
    assert not frontend.render(block, 16_000, 99)
    assert not frontend.ready
    accepted = [frontend.render(block, 16_000, 101 + n * .125) for n in range(24)]
    assert not all(accepted)
    assert frontend.diagnostics()["buffered_samples"] <= 32_000
    assert not frontend.ready


def test_different_clock_epochs_cannot_establish_synchronization(frontend):
    assert frontend.render(np.zeros(2000, np.float32), 16_000, 100)
    frame = np.ones(512, np.float32) * .01
    assert np.array_equal(frontend.capture(frame, 200, 200.032), frame)
    assert not frontend.ready
    assert frontend.diagnostics()["rejected_capture"] == 1


def test_missing_library_preserves_capture_and_never_grants_ready(monkeypatch):
    def missing():
        raise OSError("missing")
    monkeypatch.setattr(native_echo, "_library", missing)
    frontend = NativeEchoFrontend()
    frame = np.ones(512, np.float32) * .01
    try:
        assert not frontend.available and not frontend.ready
        assert not frontend.render(frame, 16_000, 100)
        assert np.array_equal(frontend.capture(frame, 100, 100.032), frame)
        assert frontend.diagnostics()["reason"] == "library_unavailable"
    finally:
        frontend.close()


def test_alsa_timestamp_jitter_does_not_move_continuous_reference(frontend):
    frame = np.zeros(512, np.float32)
    for index in range(100):
        expected = 100 + index * .032
        assert frontend.render(frame, 16000, expected)
        jitter = .003 if index % 2 else -.003
        frontend.capture(frame, expected + jitter, expected + .04)
    assert frontend.ready and frontend.diagnostics()['resets'] == 0
    # A missing callback is a discontinuity even if no overflow flag arrived.
    frontend.capture(frame, expected + .064, expected + .1)
    assert not frontend.ready


def test_first_render_after_running_capture_keeps_pre_render_silence(frontend):
    frame = np.zeros(512, np.float32)
    for index in range(10):
        now = 100 + index * .032
        frontend.capture(frame, now - .048, now)
    for index in range(10, 30):
        now = 100 + index * .032
        assert frontend.render(frame, 16000, now)
        frontend.capture(frame, now - .048, now)
    assert frontend.ready and frontend.diagnostics()['resets'] == 0


@pytest.mark.parametrize('ppm', [-1500, 1500])
def test_slow_usb_clock_phase_drift_remains_synchronized(frontend, ppm):
    frame = np.zeros(512, np.float32)
    for index in range(2000):
        adc = 100 + index * .032 * (1 + ppm / 1e6)
        jitter = .0002 if index % 2 else -.0002
        assert frontend.render(frame, 16000, adc + .048)
        frontend.capture(frame, adc + jitter, adc + .048)
    assert frontend.ready and frontend.diagnostics()['resets'] == 0


def test_clock_drift_outside_tracker_capacity_falls_back(frontend):
    frame = np.zeros(512, np.float32)
    for index in range(400):
        adc = 100 + index * .032 * 1.005
        assert frontend.render(frame, 16000, adc + .048)
        frontend.capture(frame, adc, adc + .048)
        if frontend.diagnostics()['resets']:
            assert not frontend.ready
            break
    else:
        pytest.fail('untrackable clock did not revoke synchronization')


@pytest.mark.parametrize('delay_ms', [5, 20, 50])
def test_abort_discards_future_dac_reference_and_preserves_quiet_child_tail(frontend, delay_ms):
    rate, lead, start, warm_frames = 48_000, .1, 100., 180
    frames = warm_frames + 24
    duration = frames * 512 / 16_000
    rng = np.random.default_rng(77)
    kernel = np.sinc(.16 * np.arange(-32, 33)) * np.hanning(65)
    kernel /= kernel.sum()
    far = np.convolve(rng.normal(0, .15, math.ceil((duration + .5) * rate)), kernel, mode='same').astype(np.float32)
    stop = start + warm_frames * 512 / 16_000
    t = np.arange(frames * 512) / 16_000
    near = (.008 * (np.sin(2 * np.pi * 213 * t) + .3 * np.sin(2 * np.pi * 426 * t))).astype(np.float32)
    near[:(warm_frames - 2) * 512] = 0
    source_t = t - lead - delay_ms / 1000
    echo = .5 * np.interp(source_t * rate, np.arange(len(far)), far, left=0, right=0)
    echo[(source_t < 0) | (source_t >= stop - start - lead)] = 0
    rec = (echo + near).astype(np.float32)
    rendered = 0
    results = []
    for frame_index in range(frames):
        adc = start + frame_index * 512 / 16_000
        now = adc + 512 / 16_000
        if frame_index < warm_frames:
            while start + lead + rendered / rate < now + lead:
                values = far[rendered:rendered + 6000]
                assert frontend.render(values, rate, start + lead + rendered / rate)
                assert frontend._resampler_delay == 24
                assert frontend._origin == pytest.approx(start + lead - 24 / 16_000)
                rendered += len(values)
        elif frame_index == warm_frames:
            assert frontend.ready
            previous_end, origin, capture_end, echo_state = frontend._end, frontend._origin, frontend._capture_end, frontend._echo
            assert origin + previous_end / 16_000 > stop
            assert frontend.stop_render(stop)
            assert not frontend.ready and frontend.continuation_ready
            assert frontend._echo == echo_state and frontend._capture_end == capture_end and frontend._origin == origin
            assert frontend._resampler is None
            assert frontend._end <= math.floor((stop - origin) * 16_000)
            assert np.count_nonzero(frontend._ring[np.arange(frontend._end, previous_end) % frontend._ring.size]) == 0
        position = frame_index * 512
        results.append(frontend.capture(rec[position:position + 512], adc, now))
        if warm_frames <= frame_index < warm_frames + 15:
            assert not frontend.ready and frontend.continuation_ready
    result = np.concatenate(results)
    tail = slice(warm_frames * 512, (warm_frames + 16) * 512)
    assert np.corrcoef(near[tail], result[tail])[0, 1] > .85
    assert .6 < _rms(result[tail]) / _rms(near[tail]) < 1.4
    assert frontend.ready and not frontend.continuation_ready
    assert frontend.diagnostics()['buffered_samples'] <= 32_000


def test_stop_render_requires_previous_synchronization_and_faults_revoke_it(frontend):
    frame = np.full(512, .008, np.float32)
    assert frontend.stop_render(100)
    assert not frontend.ready and not frontend.continuation_ready
    for index in range(24):
        when = 100 + index * .032
        assert frontend.render(np.zeros(512, np.float32), 16_000, when + .1)
        frontend.capture(frame, when, when + .032)
    assert frontend.ready
    assert frontend.stop_render(100.768)
    assert frontend.continuation_ready and not frontend.ready
    assert not frontend.stop_render(float('nan'))
    assert not frontend.ready and not frontend.continuation_ready
    assert frontend.diagnostics()['buffered_samples'] == 0


def _synchronize_then_stop(frontend):
    far, echo, _ = _signals(8)
    _run(frontend, far, echo)
    assert frontend.ready
    assert frontend.stop_render(100.256)
    assert not frontend.ready and frontend.continuation_ready


@pytest.mark.parametrize('bad_clock', [None, True, float('nan'), float('inf'),
                                       0, -1, 100.255, 101, 2**32])
def test_invalid_stop_clock_revokes_retained_capture(frontend, bad_clock):
    _synchronize_then_stop(frontend)
    assert not frontend.stop_render(bad_clock)
    assert not frontend.ready and not frontend.continuation_ready
    assert frontend.diagnostics()['buffered_samples'] == 0
    assert frontend.stop_render(100.256)
    assert not frontend.continuation_ready


@pytest.mark.parametrize('fault', ['overflow', 'capture_clock', 'capture_shape',
                                  'capture_nan', 'capture_conversion', 'render_clock',
                                  'render_conversion', 'reset', 'close'])
def test_tail_continuation_is_revoked_by_every_fault_boundary(frontend, fault):
    _synchronize_then_stop(frontend)
    frame = np.zeros(512, np.float32)
    if fault == 'overflow':
        frontend.capture(frame, 100.256, 100.288, status='input_overflow')
    elif fault == 'capture_clock':
        frontend.capture(frame, 100.256, 99)
    elif fault == 'capture_shape':
        frontend.capture(frame[:-1], 100.256, 100.288)
    elif fault == 'capture_nan':
        frontend.capture(np.full(512, np.nan), 100.256, 100.288)
    elif fault == 'capture_conversion':
        with pytest.raises(ValueError):
            frontend.capture(['invalid'], 100.256, 100.288)
    elif fault == 'render_clock':
        assert not frontend.render(frame, 16_000, 99)
    elif fault == 'render_conversion':
        assert not frontend.render(['invalid'], 16_000, 100.288)
    elif fault == 'reset':
        frontend.reset('device_changed')
    else:
        frontend.close()
    assert not frontend.ready and not frontend.continuation_ready
    assert frontend.diagnostics()['buffered_samples'] == 0
    assert frontend.stop_render(100.256) is frontend.available
    assert not frontend.continuation_ready


def test_repeated_abort_preserves_capture_clock_then_recovers_normal_ready(frontend):
    _synchronize_then_stop(frontend)
    echo_state, capture_end = frontend._echo, frontend._capture_end
    assert frontend.stop_render(100.256)
    assert frontend._echo == echo_state and frontend._capture_end == capture_end
    frame = np.zeros(512, np.float32)
    frontend.capture(frame, 100.256, 100.288)
    assert frontend.stop_render(100.288)
    for index in range(1, 25):
        adc = 100.256 + index * .032
        frontend.capture(frame, adc, adc + .032)
        if adc + .032 < 100.288 + frontend.TAIL_SECONDS:
            assert not frontend.ready and frontend.continuation_ready
    assert frontend.ready and not frontend.continuation_ready
    # Playback after the tail reuses the filter with a fresh resampler and ring gap.
    now = frontend._current
    assert frontend.render(np.zeros(6000, np.float32), 48_000, now + .1)
    frontend.capture(frame, frontend._capture_end, now + .032)
    assert frontend.ready and not frontend.continuation_ready
    assert frontend.stop_render(now + .032)
    assert not frontend.ready and frontend.continuation_ready
    assert frontend._echo == echo_state
    assert frontend.diagnostics()['buffered_samples'] <= 32_000


def test_abort_clock_snapshot_can_precede_callback_current_time(frontend):
    far, echo, _ = _signals(8)
    _run(frontend, far, echo)
    # This callback acquires the lock after the abort clock was sampled. Its
    # currentTime is newer, but its entire ADC frame still precedes that abort.
    frontend.capture(np.zeros(512, np.float32), 100.256, 100.289)
    assert frontend.ready and frontend._capture_end == pytest.approx(100.288)
    assert frontend.stop_render(100.288)
    assert not frontend.ready and frontend.continuation_ready
    # A callback that already used PCM beyond the abort cannot retain its state.
    assert not frontend.stop_render(100.287)
    assert not frontend.ready and not frontend.continuation_ready
