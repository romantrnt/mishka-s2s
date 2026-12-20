"""Synthetic C21 lead-in fixtures. No captures or voice references are required."""
from array import array

import numpy as np
import pytest

from app.foundation.c21_render import RATE, soften_lead_in


def burst(ms, level, hz):
    # Integral and fractional periods are both intentional.
    t = np.arange(ms * (RATE // 1000), dtype=np.float32) / RATE
    return np.sin(2 * np.pi * hz * t) * np.float32(2 ** .5 * 10 ** (level / 20))


def synthetic(hz=1400, *, follow=True):
    lead = np.concatenate([burst(10, level, hz) for level in
        (-41, -35, -34, -32, -33, -29, -31, -30, -31, -34)])
    return np.r_[lead, np.zeros(48 * 60, np.float32),
                 burst(240, -10 if follow else -35, 194)]


def test_dampen_only_the_continuation_lead_in_and_keep_alignment():
    source = synthetic()
    pcm = array("f", source)
    assert soften_lead_in(pcm)
    output = np.asarray(pcm)
    assert len(output) == len(source)
    assert np.array_equal(output[:4320], source[:4320] * .125)
    assert np.all(abs(output) <= abs(source))
    assert np.array_equal(output[5040:], source[5040:])
    assert not soften_lead_in(pcm)


@pytest.mark.parametrize("kind", ["vowel", "sibilant", "other", "short", "quiet",
                                  "no_gap", "wrong_shape", "different_level", "late"])
def test_do_not_mask_consonants_breaths_or_unknown_starts(kind):
    x = synthetic()
    if kind == "vowel":
        x = synthetic(180)
    elif kind == "sibilant":
        x = synthetic(4000)
    elif kind == "other":
        x = np.random.default_rng(1).normal(0, .025, len(x)).astype(np.float32)
    elif kind == "short":
        x = x[:330 * 48]
    elif kind == "quiet":
        x = synthetic(follow=False)
    elif kind == "no_gap":
        x[4800:5760] = burst(20, -24, 152)
    elif kind == "wrong_shape":
        x[:4800] = x[:4800][::-1]
    elif kind == "different_level":
        x[0:4800] *= 3
    elif kind == "late":
        x = np.r_[np.zeros(24000, np.float32), x]
    pcm = array("f", x)
    assert not soften_lead_in(pcm)
    assert np.array_equal(pcm, x)
