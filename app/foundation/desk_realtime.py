"""Bounded read-only event feed on the existing application loop.
No device polling, private state, trace archive or external control.
"""
import asyncio
import json
import time
from .desk_telemetry import realtime_projection


class DeskSignal:
    MIN_INTERVAL = .025   # cap event burst at 40 frames/s/observer
    METER_INTERVAL = .05  # sample existing scalar counters/levels, not hardware
    MAX_CLIENTS = 2

    def __init__(self):
        self.active = 0
        self.event = None

    def notify(self):
        # Called alongside actual panel-state publication, including animations.
        # No snapshot construction, wait or logging in the device event path.
        if self.event is not None and self.active:
            self.event.set()
            self.event = asyncio.Event()

    async def frames(self, stand):
        if self.active >= self.MAX_CLIENTS:
            return
        self.active += 1
        if self.event is None:
            self.event = asyncio.Event()
        seq = 0
        try:
            while True:
                observed = self.event
                at = time.monotonic()
                frame = realtime_projection(stand, now=at)
                seq += 1
                frame['live_seq'] = seq
                yield b'data: ' + json.dumps(frame, separators=(',', ':'), allow_nan=False).encode('ascii') + b'\n\n'
                # State publication wakes immediately; a timer updates existing
                # metering and independently observed USB/voice boundaries.
                try:
                    await asyncio.wait_for(observed.wait(), timeout=self.METER_INTERVAL)
                except asyncio.TimeoutError:
                    pass
                remaining = self.MIN_INTERVAL - (time.monotonic() - at)
                if remaining > 0:
                    await asyncio.sleep(remaining)
        finally:
            self.active -= 1
            if not self.active:
                self.event = None
