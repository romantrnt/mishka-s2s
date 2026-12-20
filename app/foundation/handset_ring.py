"""Playback boundaries of the two approved phone sounds, in source frames."""
from __future__ import annotations

import hashlib
import time


# ringtone.wav contains four copies of the same strike, not four events.
# Each strike begins just after 100 ms. Past 4 s there is only room tone.
# The distance between copies is NOT (file length / 4).
RATE = 44100
STRIDE = 186588
ATTACK = 4410
END = 176400
WINDOWS = tuple((i * STRIDE + ATTACK, i * STRIDE + END) for i in range(4))
WELCOME_SHA256 = "6e17b7210579ca5f0f557a2cea3f7f8c4a2a02e1cffbc843ea943654f51bddea"
INVITATION_SHA256 = "c94fded1050fa7e5a2037c919f52baffddc84ac5e299ea95fc947eafb29f646b"


def approved_welcome(rendered):
    return hashlib.sha256(rendered).hexdigest() == WELCOME_SHA256


def invitation_windows(rendered):
    # A replacement recording has no certified repeat boundaries. Stop
    # promptly on pickup rather than guessing or replaying a new sound.
    return WINDOWS if hashlib.sha256(rendered).hexdigest() == INVITATION_SHA256 else ()


class RingOutput:
    """One output owner. Only native I/O commits the start of an iteration."""

    def __init__(self, *, index, lifted=None, windows=()):
        self.lifted = lifted
        self.windows = windows
        self.limit = None
        self.stats = dict(index=index, kind="invitation" if lifted else "pickup",
                          first_write_ms=None, lift_frame=None, frames=0, finished_ms=None)

    def next_size(self, cursor, size):
        if self.lifted is None:
            return size
        if self.limit is None and self.lifted():
            # A selection before the first strike, at a repeat boundary
            # or during room tone owns no further audible samples.
            self.limit = next((end for start, end in self.windows if start < cursor < end), cursor)
            self.stats["lift_frame"] = cursor
        if self.limit is not None:
            return min(size, max(0, self.limit - cursor))
        # Never combine the end of a strike, the gap and the next attack in
        # one irrevocable write. Recheck at the actual I/O boundary.
        boundary = next((n for pair in self.windows for n in pair if n > cursor), cursor + size)
        return min(size, boundary - cursor, RATE // 40)

    def wrote(self, cursor, count, started):
        if not cursor:
            self.stats["first_write_ms"] = round(started * 1000)
        self.stats["frames"] = cursor + count

    def finished(self):
        self.stats["finished_ms"] = round(time.monotonic() * 1000)
