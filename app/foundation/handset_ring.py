"""Playback boundaries of the two approved phone sounds, in source frames."""
from __future__ import annotations

import hashlib
import time


# ringtone.wav contains four copies of the same strike, not four events.
# Each strike begins just after 100 ms, rings actively through ~1.8 s and
# decays naturally to -46 dB by 2.6 s (STRIKE_END). Past 2.6 s through 4.0 s
# (END) is near-silent room tone. The distance between copies is NOT (length / 4).
RATE = 44100
STRIDE = 186588
ATTACK = 4410
STRIKE_END = 114660
END = 176400
TOTAL_INVITATION_FRAMES = 776160
PICKUP_FADE_MS = 40
STRIKE_FADE_MS = 60
# Match the 7-stage handset_lift_wave (7 * 120 ms = 840 ms) plus a warm
# full-panel landing hold (360 ms = READINESS_WAVE_DURATION_MS = 1200 ms) so
# late-strike and inter-strike pickups never cut into speech mid-wave.
MIN_POST_LIFT_MS = 1200
MIN_POST_LIFT_FRAMES = round(RATE * MIN_POST_LIFT_MS / 1000.0)
WINDOWS = tuple((i * STRIDE + ATTACK, i * STRIDE + STRIKE_END) for i in range(4))
WELCOME_SHA256 = "6e17b7210579ca5f0f557a2cea3f7f8c4a2a02e1cffbc843ea943654f51bddea"
INVITATION_SHA256 = "c94fded1050fa7e5a2037c919f52baffddc84ac5e299ea95fc947eafb29f646b"


def approved_welcome(rendered):
    return hashlib.sha256(rendered).hexdigest() == WELCOME_SHA256


def invitation_windows(rendered):
    # A replacement recording has no certified repeat boundaries. Stop
    # promptly on pickup rather than guessing or replaying a new sound.
    return WINDOWS if hashlib.sha256(rendered).hexdigest() == INVITATION_SHA256 else ()


def taper_pcm16_tail(raw_pcm: bytes, rate: int, *, fade_ms: int = STRIKE_FADE_MS) -> bytes:
    """Apply a smooth half-cosine taper to the tail of mono PCM16 bytes."""
    import numpy as np
    if not raw_pcm or len(raw_pcm) < 4 or rate <= 0 or fade_ms <= 0:
        return raw_pcm
    samples = np.frombuffer(raw_pcm, dtype="<i2").astype(np.float32)
    count = min(len(samples), max(1, int(round(rate * fade_ms / 1000.0))))
    ramp = 0.5 * (1.0 + np.cos(np.pi * np.arange(1, count + 1, dtype=np.float32) / (count + 1)))
    samples[-count:] *= ramp
    return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()


class RingOutput:
    """One output owner. Only native I/O commits the start of an iteration."""

    def __init__(self, *, index, lifted=None, windows=(), total_frames=TOTAL_INVITATION_FRAMES):
        self.lifted = lifted
        self.windows = windows
        self.total_frames = int(total_frames)
        self.limit = None
        self.settle_frames = 0
        self.stats = dict(index=index, kind="invitation" if lifted else "pickup",
                          first_write_ms=None, lift_frame=None, fade_frames=0,
                          settle_frames=0, frames=0, finished_ms=None)

    def _compute_pickup_limit(self, cursor: int) -> tuple[int, int]:
        """Finish only the active ring strike organically, never starting a new strike.

        - Before Strike 0 attacks (<= ATTACK): let Strike 0 play through STRIKE_END.
        - Inside Strike i (start < cursor < end): finish Strike i naturally, ensuring
          at least MIN_POST_LIFT_FRAMES (capped before Strike i+1) so the pickup
          light wave settles before speech begins.
        - During a silent inter-strike gap (end <= cursor <= next_attack): never
          admit Strike i+1; finish after a brief quiet settle (MIN_POST_LIFT_FRAMES)
          using zero-PCM padding only for any shortfall before next_attack.
        """
        if not self.windows:
            return cursor, 0
        first_start, first_end = self.windows[0]
        if cursor <= first_start:
            return min(first_end, self.total_frames), 0
        for idx, (start, end) in enumerate(self.windows):
            next_attack = self.windows[idx + 1][0] if idx + 1 < len(self.windows) else self.total_frames
            next_attack = min(next_attack, self.total_frames)
            if start < cursor < end:
                desired = max(end, min(cursor + MIN_POST_LIFT_FRAMES, next_attack))
                return min(desired, self.total_frames), 0
            if end <= cursor <= next_attack:
                limit = min(cursor + MIN_POST_LIFT_FRAMES, next_attack)
                shortfall = max(0, MIN_POST_LIFT_FRAMES - max(0, limit - cursor))
                return limit, shortfall
        return min(cursor, self.total_frames), 0

    def next_size(self, cursor, size):
        if self.lifted is None:
            return size
        if self.limit is None and self.lifted():
            self.limit, self.settle_frames = self._compute_pickup_limit(cursor)
            self.stats["lift_frame"] = cursor
            self.stats["settle_frames"] = self.settle_frames
        if self.limit is not None:
            # Keep 25 ms I/O granularity while finishing the strike so hangup
            # or Back-7 aborts immediately without waiting for a large write.
            return min(size, max(0, self.limit - cursor), RATE // 40)
        # Never combine the end of a strike, the gap and the next attack in
        # one irrevocable write. Recheck at the actual I/O boundary.
        boundary = next((n for pair in self.windows for n in pair if n > cursor), cursor + size)
        return min(size, boundary - cursor, RATE // 40)

    def shape_chunk(self, cursor, chunk, rate):
        """Apply a smooth half-cosine taper on the final STRIKE_FADE_MS before self.limit."""
        if self.limit is None or not self.windows or len(chunk) == 0:
            return chunk
        lift = self.stats["lift_frame"]
        if lift is None or self.limit <= lift:
            return chunk
        fade_len = min(max(1, int(round(rate * STRIKE_FADE_MS / 1000.0))), self.limit - lift)
        fade_start = self.limit - fade_len
        chunk_end = cursor + len(chunk)
        if chunk_end <= fade_start:
            return chunk
        import numpy as np
        out = chunk.copy()
        overlap_start = max(cursor, fade_start)
        overlap_end = min(chunk_end, self.limit)
        if overlap_end > overlap_start:
            idx = np.arange(overlap_start - fade_start + 1, overlap_end - fade_start + 1, dtype=np.float32)
            ramp = (0.5 * (1.0 + np.cos(np.pi * idx / (fade_len + 1)))).reshape(-1, 1)
            out[overlap_start - cursor:overlap_end - cursor] *= ramp
            self.stats["fade_frames"] = max(self.stats["fade_frames"], overlap_end - fade_start)
        return out

    def fade_tail(self, cursor, samples, rate):
        """Short cosine fade-out tail for uncertified ring files without strike windows."""
        if self.lifted is None or self.windows or cursor <= 0 or cursor >= len(samples):
            return None
        end = len(samples)
        fade_frames = max(1, int(round(rate * PICKUP_FADE_MS / 1000.0)))
        count = min(fade_frames, end - cursor, len(samples) - cursor)
        if count <= 0:
            return None
        import numpy as np
        ramp = (0.5 * (1.0 + np.cos(np.pi * np.arange(1, count + 1, dtype=np.float32) / (count + 1)))).reshape(-1, 1)
        tail = samples[cursor:cursor + count].copy() * ramp
        if self.stats["lift_frame"] is None:
            self.stats["lift_frame"] = cursor
        self.stats["fade_frames"] = count
        return tail

    def wrote(self, cursor, count, started):
        if not cursor:
            self.stats["first_write_ms"] = round(started * 1000)
        self.stats["frames"] = cursor + count

    def finished(self):
        self.stats["finished_ms"] = round(time.monotonic() * 1000)
