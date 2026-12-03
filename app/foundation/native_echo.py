"""Bounded, same-clock SpeexDSP reference for the native mono audio path.

``render`` receives the *device* PCM immediately before a blocking write, with
its estimated DAC time (PortAudio stream.time plus validated output latency).
``capture`` receives inputBufferAdcTime and
currentTime from the input callback. Both devices must share a hardware clock.
``ready`` means those timelines are usable, not acoustic acceptance. Callers
must keep their playback capture guard when it is false. No PCM is exported.
"""

from __future__ import annotations

import ctypes as C
import ctypes.util
import math
import threading

import numpy as np


def _library():
    path = ctypes.util.find_library("speexdsp")
    if not path:
        raise OSError("SpeexDSP unavailable")
    lib = C.CDLL(path)
    short = C.POINTER(C.c_int16)
    floating = C.POINTER(C.c_float)
    uint = C.POINTER(C.c_uint)
    signatures = {
        "speex_echo_state_init": ([C.c_int, C.c_int], C.c_void_p),
        "speex_echo_state_destroy": ([C.c_void_p], None),
        "speex_echo_state_reset": ([C.c_void_p], None),
        "speex_echo_ctl": ([C.c_void_p, C.c_int, C.c_void_p], C.c_int),
        "speex_echo_cancellation": ([C.c_void_p, short, short, short], None),
        "speex_resampler_init": ([C.c_uint, C.c_uint, C.c_uint, C.c_int,
                                   C.POINTER(C.c_int)], C.c_void_p),
        "speex_resampler_destroy": ([C.c_void_p], None),
        "speex_resampler_get_output_latency": ([C.c_void_p], C.c_int),
        "speex_resampler_process_float": ([C.c_void_p, C.c_uint, floating, uint,
                                            floating, uint], C.c_int),
    }
    for name, (args, result) in signatures.items():
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
    return lib


class NativeEchoFrontend:
    """Synchronous AEC, with a 512 ms filter and a bounded two-second ring.

    No lookahead or hard energy gate is applied: quiet double-talk must survive.
    Existing downstream VAD handles noise. Faults reset the filter; an ordinary
    abort removes unplayed reference while retaining the learned echo path.
    """

    TAIL_SECONDS = .512
    MAX_CHUNK_SECONDS = .25
    MAX_CLOCK_AGE = .5
    # ALSA 48k→16k timestamps varied by up to 3.1 ms on the USB handset.
    MAX_ADC_DRIFT = .008

    def __init__(self, sample_rate=16_000, frame_size=512):
        if sample_rate != 16_000 or frame_size != 512:
            raise ValueError("native echo requires mono 16000 Hz / 512 samples")
        self.sample_rate, self.frame_size = sample_rate, frame_size
        self._lock = threading.RLock()
        self._lib = self._echo = self._resampler = None
        self._closed = False
        self._ring = np.zeros(sample_rate * 2, dtype=np.float32)
        self._origin = self._render_end = self._render_when = None
        self._output_end = self._input_rate = None
        self._resampler_delay = 0
        self._start = self._end = 0
        self._capture_end = self._current = None
        self._blocked_until = 0.0
        self._valid_frames = 0
        self._clock_paired = False
        self._ready = False
        self._continuation_ready = False
        self._reason = "awaiting_clocks"
        self._last_rejection = None
        self._counts = {"render_chunks": 0, "capture_frames": 0, "resets": 0,
                        "rejected_render": 0, "rejected_capture": 0}
        self._capture_clock_faults = dict.fromkeys(("adc_future", "adc_age", "current_backwards",
            "adc_step", "unpaired_render_epoch", "render_ahead"), 0)
        self._capture_clock_deltas_ms = {key: {"last": None, "min": None, "max": None}
            for key in ("adc_age", "current_step", "adc_step", "render_lead")}
        self._input_rms = self._output_rms = self._reference_rms = 0.0
        try:
            self._lib = _library()
            self._echo = self._lib.speex_echo_state_init(frame_size, int(sample_rate * self.TAIL_SECONDS))
            if not self._echo:
                raise OSError("Speex echo initialization failed")
            rate = C.c_int(sample_rate)
            if self._lib.speex_echo_ctl(self._echo, 24, C.byref(rate)):
                raise OSError("Speex sample rate rejected")
        except (OSError, AttributeError):
            self.close()
            self._reason = "library_unavailable"

    @property
    def available(self):
        return bool(self._echo and not self._closed)

    @property
    def ready(self):
        with self._lock:
            return self.available and self._ready

    @property
    def continuation_ready(self):
        """Only a caller's existing utterance owner may use retained tail AEC."""
        with self._lock:
            return self.available and self._continuation_ready

    def _drop_resampler(self):
        if self._resampler:
            self._lib.speex_resampler_destroy(self._resampler)
        self._resampler = None
        self._input_rate = None
        self._resampler_delay = 0

    def reset(self, reason="reset"):
        """Invalidate pending reference and fail closed for the old echo tail."""
        with self._lock:
            self._blocked_until = max(self._blocked_until, max(self._current or 0,
                                      self._render_end or 0) + self.TAIL_SECONDS)
            self._ready = False
            self._continuation_ready = False
            self._valid_frames = 0
            self._clock_paired = False
            self._reason = reason if reason in {"reset", "cancelled", "output_status", "device_changed"} else "invalid_timeline"
            self._counts["resets"] += 1
            self._ring.fill(0)
            self._origin = self._render_end = self._render_when = self._output_end = None
            self._start = self._end = 0
            self._capture_end = None
            if self.available:
                self._lib.speex_echo_state_reset(self._echo)
                self._drop_resampler()

    @staticmethod
    def _time(value):
        return (not isinstance(value, (bool, np.bool_)) and isinstance(value, (int, float, np.integer, np.floating))
                and math.isfinite(float(value)) and 0 < float(value) < 2**32)

    def _reject(self, direction, reason):
        self._last_rejection = reason
        self._counts[f"rejected_{direction}"] += 1
        self.reset("invalid_timeline")

    def _observe_capture_clock_fault(self, adc, now):
        """Relative metadata only, under the existing capture lock, before reset."""
        age = now - adc
        predicates = (
            ("adc_future", age < 0), ("adc_age", age > self.MAX_CLOCK_AGE),
            ("current_backwards", self._current is not None and now < self._current),
            ("adc_step", self._capture_end is not None and abs(adc - self._capture_end) > self.MAX_ADC_DRIFT),
            ("unpaired_render_epoch", self._render_when is not None and not self._clock_paired
                and abs(self._render_when - now) > self.MAX_CLOCK_AGE),
            ("render_ahead", self._render_when is not None and self._render_when - now > self.MAX_CLOCK_AGE),
        )
        for key, matched in predicates:
            if matched:
                self._capture_clock_faults[key] = min(2**63 - 1, self._capture_clock_faults[key] + 1)
        for key, seconds in (
            ("adc_age", age),
            ("current_step", now - self._current if self._current is not None else None),
            ("adc_step", adc - self._capture_end if self._capture_end is not None else None),
            ("render_lead", self._render_when - now if self._render_when is not None else None),
        ):
            stats = self._capture_clock_deltas_ms[key]
            stats["last"] = None
            if seconds is None or not math.isfinite(seconds):
                continue
            value = round(max(-60.0, min(60.0, seconds)) * 1000, 3)
            stats["last"] = value
            stats["min"] = value if stats["min"] is None else min(stats["min"], value)
            stats["max"] = value if stats["max"] is None else max(stats["max"], value)

    def stop_render(self, when):
        """Trim unplayed DAC reference after abort; keep conditioned capture.

        ``when`` is the actual stream clock read after abort, not its former
        queued DAC time. New utterances remain blocked through the echo tail.
        """
        with self._lock:
            if not self.available:
                return False
            # A callback may update currentTime after the abort clock snapshot.
            # Its processed ADC boundary must still precede that abort.
            anchor = self._current if self._current is not None else self._render_when
            if (not self._time(when) or (anchor is not None
                    and abs(float(when) - anchor) > self.MAX_CLOCK_AGE)
                    or (self._capture_end is not None and float(when) + 1e-9 < self._capture_end)):
                self._reject("render", "stop_clock")
                return False
            when = float(when)
            retain = bool((self._ready or self._continuation_ready) and self._clock_paired
                          and self._capture_end is not None and self._origin is not None)
            if self._origin is not None:
                end = max(self._start, min(self._end, math.floor((when - self._origin) * self.sample_rate)))
                self._ring[np.arange(end, self._end) % self._ring.size] = 0
                self._end = end
            self._drop_resampler()
            self._render_when = self._render_end = self._output_end = when
            self._blocked_until = max(self._blocked_until, when + self.TAIL_SECONDS)
            self._valid_frames = 0
            self._ready = False
            self._continuation_ready = retain
            self._reason = "render_stopped"
            return True

    def render(self, samples, rate, when):
        """Queue post-gain/fade/padding mono PCM; return whether it was accepted."""
        with self._lock:
            if not self.available:
                return False
            try:
                values = np.asarray(samples, dtype=np.float32)
            except (TypeError, ValueError, OverflowError):
                self._reject("render", "render_format")
                return False
            if (values.ndim not in (1, 2) or (values.ndim == 2 and values.shape[1] != 1)
                    or rate not in (8_000, 16_000, 22_050, 24_000, 44_100, 48_000) or not self._time(when)
                    or not 0 < values.size <= int(rate * self.MAX_CHUNK_SECONDS)
                    or not np.isfinite(values).all() or np.max(np.abs(values)) > 1):
                self._reject("render", "render_format")
                return False
            when = float(when)
            rate = int(rate)
            if ((self._render_when is not None and when < self._render_when)
                    or (self._current is not None and abs(when - self._current) > self.MAX_CLOCK_AGE)):
                self._reject("render", "render_clock")
                return False
            # Blocking writes may queue several blocks before the DAC consumes one.
            start = max(when, self._render_end or when)
            end = start + values.size / rate
            if end - (self._current if self._current is not None else when) > self.MAX_CLOCK_AGE:
                self._reject("render", "render_queue")
                return False
            continuous = self._render_end is not None and start - self._render_end <= 2 / self.sample_rate
            if not continuous or rate != self._input_rate:
                self._drop_resampler()
                self._input_rate = rate
                self._resampler_delay = 0
                if rate != self.sample_rate:
                    error = C.c_int()
                    self._resampler = self._lib.speex_resampler_init(1, rate, self.sample_rate, 3, C.byref(error))
                    if error.value or not self._resampler:
                        self._reject("render", "resampler")
                        return False
                    self._resampler_delay = self._lib.speex_resampler_get_output_latency(self._resampler)
                # Speex's initial zeros precede the first sample's DAC time.
                self._output_end = start - self._resampler_delay / self.sample_rate
            values = np.ascontiguousarray(values.reshape(-1))
            if self._resampler:
                output = np.empty(math.ceil(values.size * self.sample_rate / rate) + 32, dtype=np.float32)
                n_in, n_out = C.c_uint(values.size), C.c_uint(output.size)
                error = self._lib.speex_resampler_process_float(
                    self._resampler, 0, values.ctypes.data_as(C.POINTER(C.c_float)), C.byref(n_in),
                    output.ctypes.data_as(C.POINTER(C.c_float)), C.byref(n_out))
                if error or n_in.value != values.size:
                    self._reject("render", "resampler_process")
                    return False
                values = output[:n_out.value]
            if self._origin is None:
                self._origin = self._output_end
            position = round((self._output_end - self._origin) * self.sample_rate)
            new_end = position + values.size
            new_start = max(self._start, new_end - self._ring.size)
            if (position < self._end or (new_start > 0 and self._capture_end is None)
                    or (self._capture_end is not None and new_start > 0
                    and new_start > round((self._capture_end - self._origin) * self.sample_rate))):
                self._reject("render", "render_history")
                return False
            # Only the retained gap is filled; a long idle interval costs bounded work.
            gap = np.arange(max(self._end, new_start), position)
            self._ring[gap % self._ring.size] = 0
            indices = np.arange(position, new_end)
            self._ring[indices % self._ring.size] = values
            self._start, self._end = new_start, new_end
            self._output_end += values.size / self.sample_rate
            self._render_when, self._render_end = when, end
            self._counts["render_chunks"] += 1
            return True

    def capture(self, samples, input_adc_time, current_time, status=None):
        """Return same-shape float32 PCM. Unusable clocks leave PCM untouched.

        Callers must inspect ready *after this call*, before granting commands
        during playback. AEC is a signal processor, not command authorization.
        """
        try:
            values = np.array(samples, dtype=np.float32, copy=True)
        except (TypeError, ValueError, OverflowError):
            with self._lock:
                self._reject("capture", "capture_format")
            raise
        with self._lock:
            if not self.available:
                return values
            if (values.size != self.frame_size or values.ndim not in (1, 2)
                    or (values.ndim == 2 and values.shape[1] != 1) or not np.isfinite(values).all()
                    or np.max(np.abs(values)) > 1 or status
                    or not self._time(input_adc_time) or not self._time(current_time)):
                self._reject("capture", "capture_format")
                return values
            adc, now = float(input_adc_time), float(current_time)
            if (not 0 <= now - adc <= self.MAX_CLOCK_AGE
                    or (self._current is not None and now < self._current)
                    or (self._capture_end is not None and abs(adc - self._capture_end) > self.MAX_ADC_DRIFT)
                    or (self._render_when is not None and not self._clock_paired
                        and abs(self._render_when - now) > self.MAX_CLOCK_AGE)
                    or (self._render_when is not None and self._render_when - now > self.MAX_CLOCK_AGE)):
                try:
                    self._observe_capture_clock_fault(adc, now)
                except Exception:
                    pass  # Optional diagnostics cannot prevent the original rejection.
                self._reject("capture", "capture_clock")
                return values
            sample_time = self._capture_end if self._capture_end is not None else adc
            # Track USB/host clock phase slowly; microphone samples stay untouched.
            # At most one reference sample per frame supports 1953 ppm drift.
            correction = max(-1 / self.sample_rate, min(1 / self.sample_rate, (adc - sample_time) / 16))
            sample_time += correction
            self._capture_end = sample_time + self.frame_size / self.sample_rate
            self._current = now
            self._counts["capture_frames"] += 1
            if self._origin is None:
                self._ready = False
                self._continuation_ready = False
                return values
            self._clock_paired = True
            position = round((sample_time - self._origin) * self.sample_rate)
            if self._start > 0 and position < self._start:
                self._reject("capture", "capture_history")
                return values
            reference = np.zeros(self.frame_size, dtype=np.float32)
            lo, hi = max(position, self._start), min(position + self.frame_size, self._end)
            if hi > lo:
                reference[lo - position:hi - position] = self._ring[np.arange(lo, hi) % self._ring.size]
            rec = np.ascontiguousarray(np.rint(values.reshape(-1) * 32767), dtype=np.int16)
            far = np.ascontiguousarray(np.rint(reference * 32767), dtype=np.int16)
            clean = np.empty(self.frame_size, dtype=np.int16)
            pointer = C.POINTER(C.c_int16)
            self._lib.speex_echo_cancellation(self._echo, rec.ctypes.data_as(pointer),
                                             far.ctypes.data_as(pointer), clean.ctypes.data_as(pointer))
            result = clean.astype(np.float32) / 32768
            self._valid_frames = self._valid_frames + 1 if now >= self._blocked_until else 0
            self._ready = self._valid_frames >= 3
            if self._ready:
                self._continuation_ready = False
            self._reason = "synchronized" if self._ready else "synchronizing"
            self._input_rms = float(np.sqrt(np.mean(values * values)))
            self._output_rms = float(np.sqrt(np.mean(result * result)))
            self._reference_rms = float(np.sqrt(np.mean(reference * reference)))
            return result.reshape(values.shape)

    def diagnostics(self):
        with self._lock:
            return {"available": self.available, "ready": self.ready,
                    "continuation_ready": self.continuation_ready, "reason": self._reason,
                    "sample_rate": self.sample_rate, "frame_size": self.frame_size,
                    "tail_ms": round(self.TAIL_SECONDS * 1000),
                    "processing_delay_samples": 0,
                    "reference_delay_samples": self._resampler_delay,
                    "last_rejection": self._last_rejection,
                    "capture_clock_faults": dict(self._capture_clock_faults),
                    "capture_clock_deltas_ms": {key: dict(stats)
                        for key, stats in self._capture_clock_deltas_ms.items()},
                    "buffered_samples": min(self._ring.size, self._end - self._start),
                    "input_rms": self._input_rms, "output_rms": self._output_rms,
                    "reference_rms": self._reference_rms, **self._counts}

    def close(self):
        with self._lock:
            self._ready = False
            self._continuation_ready = False
            self._closed = True
            self._ring.fill(0)
            self._start = self._end = 0
            if self._lib:
                self._drop_resampler()
                if self._echo:
                    self._lib.speex_echo_state_destroy(self._echo)
            self._echo = None
            self._reason = "closed"
