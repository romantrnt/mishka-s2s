"""Headless physical input adapters for Linux keyboard/HID devices."""

from __future__ import annotations

import errno
import fcntl
import math
import os
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class NormalizedInputEvent:
    type: str
    payload: dict
    source: str = "hid"
    timestamp: float = 0.0


@dataclass(frozen=True)
class HookObservation:
    status: str
    observed_monotonic: float | None
    fd_closed: bool


def observe_verified_on_hook(device_path, *, verify_fd, current) -> HookObservation:
    """Two real EVIOCGKEY samples on one verified read-only fd.

    No reader thread, event reads, callbacks or semantic ingress. The
    lifecycle caller retains this worker if a kernel syscall fails to
    return; it must not open another fd until close is proven.
    """
    fd = None
    sampled = None
    status = "unavailable"
    closed = True
    try:
        if not current():
            return HookObservation("stale", None, True)
        fd = os.open(device_path, os.O_RDONLY | os.O_NONBLOCK)
        request, size = KeyboardHIDInputAdapter._ev_iocgkey()
        for index in range(2):
            if not current():
                status = "stale"
                break
            verify_fd(fd)
            bitmap = bytearray(size)
            fcntl.ioctl(fd, request, bitmap, True)
            verify_fd(fd)
            if not current():
                status = "stale"
                break
            pressed = {code for code in KeyboardHIDInputAdapter.SUPPORTED_KEY_CODES
                       if bitmap[code//8] & (1 << (code%8))}
            sampled = time.monotonic()
            if pressed != {KeyboardHIDInputAdapter.KEY_SPACE}:
                status = "not_onhook"
                break
            if index == 0:
                time.sleep(.12)
        else:
            status = "onhook"
    except Exception:
        status, sampled = "unavailable", None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                # The descriptor's release is now unproven. Never advertise
                # a successful sample or let another local owner open.
                closed = False
    if not closed:
        return HookObservation("close_unverified", None, False)
    return HookObservation(status, sampled if status in {"onhook","not_onhook"} else None, True)


class KeyboardHIDInputAdapter:
    """Read Linux ``evdev`` keyboard events without a browser dependency.

    The parser intentionally uses the stable Linux input_event ABI and has no
    dependency on python-evdev, which keeps the adapter usable in a minimal
    appliance image. ``feed_key`` is also available for deterministic tests.
    """

    EVENT_STRUCT = struct.Struct("llHHI")
    EV_SYN = 0x00
    EV_KEY = 0x01
    SYN_DROPPED = 0x03
    KEY_CODES = {2: 1, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6, 8: 7}
    KEY_SPACE = 57
    KEY_MAX = 0x2FF
    SUPPORTED_KEY_CODES = frozenset(KEY_CODES) | {KEY_SPACE}

    def __init__(self, device_path: str, callback: Callable[[NormalizedInputEvent], None], *,
                 debounce_ms: int = 35, poll_s: float = 0.05,
                 on_error: Callable[[dict], None] | None = None) -> None:
        if not device_path:
            raise ValueError("HID device path is required")
        self.device_path = str(device_path)
        self.callback = callback
        self.on_error = on_error
        self.debounce_s = max(0, int(debounce_ms)) / 1000.0
        self.poll_s = max(0.005, float(poll_s))
        self._fd: int | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pressed: set[int] = set()
        self._known_levels: set[int] = set()
        self._last_edge: dict[int, float] = {}
        self._ready = False
        self._closed = False
        self._events = 0
        self._raw_key_events = 0
        self._last_raw_key: dict | None = None
        self._errors = 0
        self._last_error: dict | None = None
        self._status = "stopped"
        self._initial_level_sync: dict = {"status": "not_attempted", "first_event_policy": "requires_level_sync"}
        self._unknown_level_blocked = False
        self._unverified_events = 0
        self._desynchronized = False
        self._reset_reader_stats()

    def _reset_reader_stats(self) -> None:
        self._reader_stats = dict.fromkeys(("raw_presses", "raw_releases", "raw_repeats",
            "suppressed_duplicates", "read_attempts", "read_batches", "full_read_batches"), 0)
        self._reader_stats.update(read_attempt_gap_max_ms=0.0, sleep_overshoot_max_ms=0.0)
        self._last_read_attempt = None

    def _count_reader_stat(self, key: str) -> None:
        self._reader_stats[key] = min(2**63 - 1, self._reader_stats[key] + 1)

    @staticmethod
    def _reader_now() -> float | None:
        try:
            value = time.monotonic()
            return float(value) if type(value) in (int, float) and math.isfinite(value) else None
        except Exception:
            return None  # An optional observation cannot change reader authority.

    def _observe_reader_interval(self, key: str, start, end, *, expected_s=0.0) -> None:
        if start is not None and end is not None:
            elapsed_ms = max(0.0, min(60000.0, (end - start - expected_s) * 1000))
            self._reader_stats[key] = max(self._reader_stats[key], elapsed_ms)

    @classmethod
    def _ev_iocgkey(cls) -> tuple[int, int]:
        size = (cls.KEY_MAX + 1 + 7) // 8
        request = (2 << 30) | (size << 14) | (ord("E") << 8) | 0x18
        return request, size

    def confirmed_on_hook(self) -> bool:
        """Re-read this verified descriptor for cleanup only. Never emit an edge."""
        with self._lock:
            if (not self.is_ready() or self._fd is None or self._desynchronized
                    or self._unknown_level_blocked or self._initial_level_sync.get("status") != "synced"
                    or self._initial_level_sync.get("space_pressed") is not True
                    or self._pressed != {self.KEY_SPACE} or self.KEY_SPACE in self._last_edge):
                return False
            request, size = self._ev_iocgkey()
            bitmap = bytearray(size)
            try:
                fcntl.ioctl(self._fd, request, bitmap, True)
            except (OSError, ValueError):
                return False
            return (self.is_ready() and not self._desynchronized and self.KEY_SPACE not in self._last_edge
                    and self._pressed == {self.KEY_SPACE}
                    and {code for code in self.SUPPORTED_KEY_CODES
                         if bitmap[code // 8] & (1 << (code % 8))} == {self.KEY_SPACE})

    def observe_admission_on_hook(self) -> HookObservation:
        """Fresh two-sample current reader proof, without semantic input.

        Unlike missed-hangup cleanup, a real later placement is eligible.
        Use one duplicated verified reader FD; the lifecycle retains the
        worker and bars replacement if its native close is unproved. Never
        hold the reader lock across a potentially blocked kernel ioctl.
        """
        fd = None
        stamp = None
        status = "unavailable"
        closed = True
        try:
            with self._lock:
                if (not self.is_ready() or self._fd is None or self._desynchronized
                        or self._unknown_level_blocked or self._initial_level_sync.get("status") != "synced"
                        or self._pressed != {self.KEY_SPACE} or not callable(getattr(self, "verify_fd", None))):
                    return HookObservation("not_onhook", None, True)
                original, thread = self._fd, self._thread
                # The physical Space remains held on-hook. Evdev autorepeat
                # is not an edge and cannot starve this stable proof.
                def edge_epoch():
                    return (self._reader_stats["raw_presses"], self._reader_stats["raw_releases"])
                raw_epoch = edge_epoch()
                fd = os.dup(original)

            def current():
                with self._lock:
                    return (self._fd == original and self._thread is thread and self.is_ready()
                            and thread is not None and thread.is_alive() and not self._desynchronized
                            and not self._unknown_level_blocked and edge_epoch() == raw_epoch
                            and self._pressed == {self.KEY_SPACE})

            request, size = self._ev_iocgkey()
            for i in range(2):
                if not current():
                    status = "stale"
                    break
                self.verify_fd(fd)
                bitmap = bytearray(size)
                fcntl.ioctl(fd, request, bitmap, True)
                self.verify_fd(fd)
                if not current():
                    status = "stale"
                    break
                stamp = time.monotonic()
                if {code for code in self.SUPPORTED_KEY_CODES
                        if bitmap[code//8] & (1 << (code%8))} != {self.KEY_SPACE}:
                    status = "not_onhook"
                    break
                if i == 0:
                    time.sleep(.12)
            else:
                status = "onhook"
        except Exception:
            status, stamp = "unavailable", None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    closed = False
        return HookObservation(status if closed else "close_unverified",
                               stamp if closed and status == "onhook" else None, closed)

    def _sync_initial_levels(self) -> None:
        fd = self._fd
        if fd is None:
            self._unknown_level_blocked = True
            self._initial_level_sync = {"status": "unavailable", "error_code": "initial_level_unavailable", "first_event_policy": "reject_unverified_first_event"}
            return
        request, size = self._ev_iocgkey()
        bitmap = bytearray(size)
        try:
            fcntl.ioctl(fd, request, bitmap, True)
        except (OSError, ValueError) as exc:
            self._unknown_level_blocked = True
            self._initial_level_sync = {"status": "unavailable", "error_code": "initial_level_unavailable", "exception_type": type(exc).__name__, "first_event_policy": "reject_unverified_first_event"}
            self._known_levels.clear()
            return
        self._unknown_level_blocked = False
        self._pressed.clear()
        self._known_levels = set(self.SUPPORTED_KEY_CODES)
        for code in self.SUPPORTED_KEY_CODES:
            if bitmap[code // 8] & (1 << (code % 8)):
                self._pressed.add(self.KEY_CODES.get(code, code))
        self._initial_level_sync = {"status": "synced", "space_pressed": self.KEY_SPACE in self._pressed, "pressed_buttons": sorted(button for button in self.KEY_CODES.values() if button in self._pressed), "first_event_policy": "accept_edges_against_synced_level"}

    def open(self) -> None:
        with self._lock:
            if self._ready:
                return
            self._reset_reader_stats()
            try:
                self._fd = os.open(self.device_path, os.O_RDONLY | os.O_NONBLOCK)
                check = getattr(self, "verify_fd", None)
                if check is not None:
                    try:
                        check(self._fd)
                    except Exception:
                        os.close(self._fd)
                        self._fd = None
                        raise
            except OSError as exc:
                self._report_error("device_unavailable", exc)
                raise
            try:
                self._stop.clear()
                self._closed = False
                self._pressed.clear()
                self._known_levels.clear()
                self._last_edge.clear()
                self._unknown_level_blocked = False
                self._sync_initial_levels()
                self._desynchronized = False
                self._ready = True
                self._status = "active"
                self._thread = threading.Thread(target=self._run, name="mishka-hid-reader", daemon=True)
                self._thread.start()
            except Exception as exc:
                # Acquiring the fd is not equivalent to an initialized input
                # owner. On thread setup failure, close the fd here rather
                # than joining a thread that never started on the next tick.
                self._ready = False
                self._closed = True
                self._stop.set()
                self._unknown_level_blocked = True
                self._pressed.clear()
                self._known_levels.clear()
                self._last_edge.clear()
                self._initial_level_sync = {"status": "unavailable", "error_code": "hid_setup_failed", "first_event_policy": "reject_unverified_first_event"}
                fd, self._fd = self._fd, None
                self._thread = None
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._report_error("device_unavailable", exc)
                raise

    def close(self) -> None:
        with self._lock:
            self._ready = False
            self._closed = True
            self._status = "stopped"
            self._stop.set()
            fd, thread = self._fd, self._thread
            self._fd = None
            self._thread = None
        if thread is not None:
            thread.join(timeout=max(0.2, self.poll_s * 4))
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    shutdown = close

    def is_ready(self) -> bool:
        return self._ready and not self._closed

    def _report_error(self, kind: str, exc: BaseException | None = None) -> None:
        self._errors += 1
        self._status = kind
        self._last_error = {"kind": kind, "exception_type": type(exc).__name__} if exc else {"kind": kind}
        number = getattr(exc, "errno", None)
        if type(number) is int and 0 <= number <= 4095:
            self._last_error["errno"] = number
        callback = self.on_error
        if callback is not None:
            try:
                callback(dict(self._last_error))
            except Exception:
                pass

    def _emit(self, event_type: str, payload: dict) -> None:
        self._events += 1
        try:
            self.callback(NormalizedInputEvent(event_type, payload, "hid", time.time()))
        except Exception as exc:
            self._report_error("dispatch_failure", exc)

    def feed_key(self, key_code: int, value: int, *, timestamp: float | None = None) -> None:
        """Inject a Linux key edge (1=down, 0=up, 2=autorepeat)."""
        # Observe only our eight supported controls, before normalization and
        # admission. This is evidence of received HID, not accepted user intent
        # or proof of current physical levels after a stalled device.
        if int(key_code) in self.SUPPORTED_KEY_CODES and value in (0, 1, 2):
            self._raw_key_events += 1
            if not self._desynchronized:
                self._count_reader_stat({0: "raw_releases", 1: "raw_presses", 2: "raw_repeats"}[value])
            self._last_raw_key = {
                "kind": {0: "release", 1: "press", 2: "repeat"}[value],
                "control": "handset" if int(key_code) == self.KEY_SPACE else "button",
                "button_id": self.KEY_CODES.get(int(key_code)),
                "at_monotonic": time.monotonic() if timestamp is None else float(timestamp),
            }
        # After evdev queue loss no buffered edge has physical authority.
        # Only explicit close/open recovery may establish a new level baseline.
        if self._desynchronized:
            self._unverified_events += 1
            return
        now = time.monotonic() if timestamp is None else float(timestamp)
        # EVIOCGKEY failure leaves the current level unknowable. The first
        # event may be a buffered/current event rather than a new physical edge;
        # suppress it (and remain blocked) instead of silently inventing a lift.
        if self._unknown_level_blocked and int(key_code) in self.SUPPORTED_KEY_CODES and value in (0, 1):
            self._unverified_events += 1
            self._last_error = {"kind": "initial_level_unavailable", "error_code": "first_event_unverified", "policy": "reject_unverified_first_event"}
            return
        button_id = self.KEY_CODES.get(int(key_code))
        if button_id is not None:
            if value == 1:
                if button_id in self._pressed:
                    self._count_reader_stat("suppressed_duplicates")
                    return
                if now - self._last_edge.get(button_id, -1e9) < self.debounce_s:
                    return
                self._pressed.add(button_id)
                self._known_levels.add(int(key_code))
                self._last_edge[button_id] = now
                self._emit("ButtonPressed", {"button_id": button_id})
            elif value == 0:
                if button_id not in self._pressed and int(key_code) in self._known_levels:
                    self._count_reader_stat("suppressed_duplicates")
                    return
                self._pressed.discard(button_id)
                self._known_levels.add(int(key_code))
                self._last_edge[button_id] = now
                self._emit("ButtonReleased", {"button_id": button_id})
            return
        if int(key_code) == self.KEY_SPACE:
            # Space is a physical level with explicit edges: pressed means
            # handset placed (on-hook) and released means handset lifted (off-hook). Autorepeat (value=2) is
            # deliberately ignored and cannot create another lifecycle edge.
            if value == 1:
                if self.KEY_SPACE in self._pressed:
                    self._count_reader_stat("suppressed_duplicates")
                    return
                self._pressed.add(self.KEY_SPACE)
                self._known_levels.add(self.KEY_SPACE)
                self._last_edge[self.KEY_SPACE] = now
                self._emit("SpacePressed", {})
            elif value == 0:
                if self.KEY_SPACE not in self._pressed and self.KEY_SPACE in self._known_levels:
                    self._count_reader_stat("suppressed_duplicates")
                    return
                self._pressed.discard(self.KEY_SPACE)
                self._known_levels.add(self.KEY_SPACE)
                self._last_edge[self.KEY_SPACE] = now
                self._emit("SpaceReleased", {})

    def _run(self) -> None:
        event_size = self.EVENT_STRUCT.size
        buffer = b""
        while not self._stop.is_set():
            fd = self._fd
            if fd is None:
                break
            try:
                now = self._reader_now()
                self._observe_reader_interval("read_attempt_gap_max_ms", self._last_read_attempt, now)
                self._last_read_attempt = now
                self._count_reader_stat("read_attempts")
                chunk = os.read(fd, event_size * 32)
                if not chunk:
                    self._report_error("device_disconnected")
                    self._stop.set()
                    self._ready = False
                    break
                self._count_reader_stat("read_batches")
                if len(chunk) == event_size * 32:
                    self._count_reader_stat("full_read_batches")
                buffer += chunk
                while len(buffer) >= event_size:
                    raw, buffer = buffer[:event_size], buffer[event_size:]
                    _sec, _usec, event_type, code, value = self.EVENT_STRUCT.unpack(raw)
                    if event_type == self.EV_SYN and code == self.SYN_DROPPED:
                        # A lost on-hook edge could leave capture authorized.
                        # Fail closed instead of trusting this batch's tail or
                        # fabricating a lifecycle edge from an ioctl resync.
                        self._desynchronized = True
                        self._ready = False
                        self._stop.set()
                        self._pressed.clear()
                        self._known_levels.clear()
                        self._report_error("input_desynchronized")
                        return
                    if event_type == self.EV_KEY and value in (0, 1, 2):
                        self.feed_key(code, value)
            except BlockingIOError:
                before_sleep = self._reader_now()
                time.sleep(self.poll_s)
                self._observe_reader_interval("sleep_overshoot_max_ms", before_sleep,
                                              self._reader_now(), expected_s=self.poll_s)
            except OSError as exc:
                if exc.errno in (errno.EBADF, errno.EIO) and self._stop.is_set():
                    break
                self._report_error("reader_exception", exc)
                self._stop.set()
                self._ready = False
                break
            except Exception as exc:
                self._report_error("reader_exception", exc)
                self._stop.set()
                self._ready = False
                break

    def diagnostics(self) -> dict:
        return {
            "ready": self.is_ready(),
            "backend": "hid",
                        "pressed_buttons": sorted(self._pressed),
            "events": self._events,
            "raw_key_events": self._raw_key_events,
            "last_raw_key": dict(self._last_raw_key) if self._last_raw_key else None,
            "level_source": "last_observed_hid",
            "errors": self._errors,
            "last_error": self._last_error,
            "status": self._status,
            "reader_alive": bool(self._thread and self._thread.is_alive()),
            # Passive reader-loop evidence only; never poll keys in diagnostics.
            "last_read_attempt_monotonic": self._last_read_attempt,
            "initial_level_sync": dict(self._initial_level_sync),
            "unverified_events": self._unverified_events,
            "input_desynchronized": self._desynchronized,
            "semantic_input_accepted": bool(self.is_ready() and not self._unknown_level_blocked),
            "physical_ready": bool(self.is_ready() and not self._unknown_level_blocked and self._initial_level_sync.get("status") == "synced"),
            **self._reader_stats,
        }
