"""Decode little-endian mono PCM16 without a Python object per sample."""
import numpy as np


def normalized_mono16(raw: bytes) -> memoryview:
    """Return exact sample/32768 values as a contiguous, read-only float32 view."""
    if len(raw) % 2:
        raise ValueError("incomplete PCM16 sample")
    values = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    values *= np.float32(1 / 32768)
    values.flags.writeable = False
    return memoryview(values)
