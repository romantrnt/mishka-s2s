"""Numerical equivalence to the original Python s16 audit. Synthetic WAVs only."""
import builtins
import hashlib
import math
import random
import struct
import wave

import pytest

from app.foundation.canonical_contract import VoiceManifest


def write(path, samples, *, width=2, channels=1, rate=24000):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(struct.pack("<%dh" % len(samples), *samples))


@pytest.mark.parametrize("backend", ["native", "portable"])
@pytest.mark.parametrize("case", [
    "silent", "placeholder", "positive", "negative", "boundary", "past_limit", "signed",
    "random", "tail", "int_overflow", "empty", "truncated", "stereo", "rate", "width",
])
def test_voice_asset_gate_and_integer_stats_match_reference(tmp_path, monkeypatch, case, backend):
    if backend == "native":
        pytest.importorskip("numpy")
    else:
        original = builtins.__import__
        def guarded(name, *a, **kw):
            if name == "numpy":
                raise ImportError("optional stack not present")
            return original(name, *a, **kw)
        monkeypatch.setattr(builtins, "__import__", guarded)
    samples = [1, -3, 0, 321] * 4
    if case in {"silent", "placeholder"}:
        samples = [0] * 10
    elif case == "positive":
        samples = [32767]
    elif case == "negative":
        samples = [-32768]
    elif case == "boundary":
        samples = [-32767] + [14] * 99
    elif case == "past_limit":
        samples = [-32768] + [14] * 98
    elif case == "signed":
        samples = [32766, -32766, -32767, -32768, 32767]
    elif case == "random":
        rng = random.Random(742)
        samples = [rng.randint(-32768, 32767) for _ in range(131089)]
    elif case == "tail":
        samples = [1] * 65536 + [-32768]
    elif case == "int_overflow":
        samples = [-32768] * 131073
    elif case == "empty":
        samples = []
    path = tmp_path / "test.wav"
    write(path, samples, channels=2 if case == "stereo" else 1,
          width=1 if case == "width" else 2, rate=8000 if case == "rate" else 24000)
    if case == "truncated":
        path.write_bytes(path.read_bytes()[:-4])
    info = VoiceManifest.inspect_wav(path, allow_silence=case == "placeholder")
    invalid = {"empty": "empty_or_truncated_payload", "truncated": "empty_or_truncated_payload",
               "stereo": "channels_must_be_mono", "rate": "unsupported_sample_rate",
               "width": "sample_width_must_be_16_bit"}
    if case in invalid:
        assert info["validation_status"] == "invalid" and info["validation_reason"] == invalid[case]
        return
    peak = max(abs(v) for v in samples)
    clipped = sum(abs(v) >= 32767 for v in samples)
    rms = math.sqrt(sum(v * v for v in samples) / len(samples))
    reason = ("silent_audio" if case == "silent" else
              "excessive_clipping" if clipped / len(samples) > .01 else None)
    assert info == dict(validation_status="invalid" if reason else "valid", validation_reason=reason,
                        format="wav_pcm_s16le", sample_rate=24000, channels=1, sample_width_bits=16,
                        frame_count=len(samples), duration_ms=round(len(samples) * 1000 / 24000),
                        rms=round(rms, 2), peak_abs=peak, clipped_sample_count=clipped)


def test_manifest_still_requires_exact_asset_hash(tmp_path):
    path = tmp_path / "test.wav"
    write(path, [10, -10])
    catalog = VoiceManifest(tmp_path / "manifest.json")
    raw = dict(status="approved", asset_path=path.name, asset_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert catalog._validate_asset(raw) == raw
    write(path, [11, -11])
    assert catalog._validate_asset(raw) is None
