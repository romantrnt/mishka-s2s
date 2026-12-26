"""One retained raw-HID reader/semantic owner, optional enrolled bench only.

No device discovery bypass, evdev event synthesis, permission changes or idle
reset. Stand owns opt-in, exact native incarnation/control-attempt budget and
admission; native owner owns the descriptor, tracker owns report ordering.
The only startup control transfer is RawHIDOwner.get_input_once().
"""
from __future__ import annotations

import select
import threading
import time

from .clinical_hidraw import RawHIDOwner
from .input_adapters import NormalizedInputEvent
from .lenovo_raw_owner import (Candidate, ControlBaseline, Edge, RawOwner, SPACE,
                        MAX_DRAIN, MAX_POLL_GAP, boot_bitmap)


class RawHIDInputAdapter:
    """Raw transport current != actual interrupt verified != stand admission.

    All native open/control/read/close operations run on the SAME retained
    worker. Callback invocations are outside the tracker lock. The private
    on_candidate callback posts to the stand owner loop; it must not admit
    directly on this worker. current_guard and quiet_guard must be nonblocking.
    """
    def __init__(self, native_owner: RawHIDOwner, epoch, callback, on_candidate,
                 quiet_guard, on_error=None, *, claim_control_attempt):
        if not isinstance(native_owner, RawHIDOwner):
            raise TypeError("explicit RawHIDOwner required")
        if not callable(claim_control_attempt):
            raise TypeError("explicit one-shot incarnation authority required")
        self._claim_control_attempt = claim_control_attempt
        self.native_owner = native_owner
        self.epoch = epoch
        self.callback = callback
        self.on_candidate = on_candidate
        self.quiet_guard = quiet_guard
        self.on_error = on_error
        self._stop = threading.Event()
        self._startup = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._tracker = None
        self._sent_candidate = None
        self._error = None
        self._revision = 0
        self._read_attempts = 0
        self._read_batches = 0

    def open(self):
        """Start once, returning immediately; lifecycle retains pending worker."""
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                raise RuntimeError("raw adapter cannot reopen")
            self._thread = threading.Thread(target=self._run, name="mishka-hidraw-owner", daemon=True)
            self._thread.start()

    def startup_terminal(self) -> bool:
        return self._startup.is_set()

    def _quiet(self):
        return not self._stop.is_set() and self.quiet_guard() is True

    def _drain(self):
        """Bounded actual packet reads; EAGAIN means queue empty, not onhook."""
        packets = []
        while not self._stop.is_set():
            packet = self.native_owner.read_packet()
            with self._lock:
                self._read_attempts += 1
            if packet is None:
                return packets
            boot_bitmap(packet)  # validate all, including pre-control queue
            packets.append(packet)
            if len(packets) >= MAX_DRAIN:
                raise RuntimeError("unverified raw backlog")
        raise RuntimeError("raw reader revoked")

    def _fail(self, kind, exc=None):
        # Never include raw report bytes, path/instance or exception message.
        item = {"kind": kind}
        if exc is not None:
            item["exception_type"] = type(exc).__name__
        with self._lock:
            if self._error is not None:
                return
            self._error = item
            self._revision += 1
            if self._tracker:
                self._tracker.fence(kind)
        if not self._stop.is_set() and self.on_error is not None:
            try:
                self.on_error(dict(item))
            except Exception:
                pass

    def _process(self, packets):
        if not self.native_owner.current() or self._stop.is_set():
            raise RuntimeError("raw owner changed")
        now = time.monotonic()
        with self._lock:
            tracker = self._tracker
            if tracker is None or self._stop.is_set():
                return
            edges, candidate = tracker.interrupt_batch(packets, epoch=self.epoch,
                                                      now=now, current=True)
            if tracker.fault:
                raise RuntimeError(tracker.fault)
            if packets:
                self._read_batches += 1
            revision = self._revision
            if candidate is self._sent_candidate:
                candidate = None
            if candidate is not None:
                self._sent_candidate = candidate
        # The stand independently checks the exact ingress generation/owner.
        # Never hold the tracker lock while posting callbacks (lock inversion).
        if candidate is not None and not self._stop.is_set():
            self.on_candidate(candidate)
        for edge in edges:
            with self._lock:
                allowed = (revision == self._revision and self._tracker is tracker
                           and tracker.admitted and not tracker.fault and not self._stop.is_set())
            if not allowed or not self.native_owner.current():
                return
            payload = {} if edge.button_id is None else {"button_id": edge.button_id}
            self.callback(NormalizedInputEvent(edge.kind, payload, "hid", time.time()))

    def _run(self):
        try:
            with self._lock:
                startup_revision = self._revision
            if self._stop.is_set() or not self.native_owner.open_owned():
                raise RuntimeError("exact raw open denied")
            pre = self._drain()
            # Stand/factory owns the process-local consumed identity set across
            # adapter replacements. Reserve BEFORE the actual native call; a
            # failed/inflight attempt cannot silently replenish that budget.
            if (not self.native_owner.current() or not self._quiet() or
                    self._claim_control_attempt() is not True):
                raise RuntimeError("control incarnation budget unavailable")
            buf, rc = self.native_owner.get_input_once(self._quiet)
            sampled = time.monotonic()
            post = self._drain()
            if not self.native_owner.current() or self._stop.is_set():
                raise RuntimeError("raw owner revoked during startup")
            tracker = RawOwner(self.epoch, sampled)
            if not tracker.seed_control(buf, rc, epoch=self.epoch, now=sampled,
                                        prequeue_empty=not pre, postqueue_empty=not post):
                raise RuntimeError("control level invalid")
            with self._lock:
                if self._stop.is_set() or startup_revision != self._revision:
                    raise RuntimeError("raw owner revoked during startup")
                self._tracker = tracker
            # A post-control queued interrupt is actual evidence, but NOT an
            # armed first lift (nonempty queue deliberately disables baseline).
            self._process(post)
            self._startup.set()
            poller = select.poll()
            poller.register(self.native_owner.fd, select.POLLIN | select.POLLERR |
                            select.POLLHUP | select.POLLNVAL)
            while not self._stop.is_set():
                ready = poller.poll(40)
                if self._stop.is_set():
                    break
                if any(fd != self.native_owner.fd or
                       flags & (select.POLLERR | select.POLLHUP | select.POLLNVAL)
                       for fd, flags in ready):
                    raise OSError("raw poll transport lost")
                # No reports while idle is entirely legal. In particular it
                # does not become an automatic reset/lift/physical-ready claim.
                packets = self._drain() if ready else []
                self._process(packets)
        except Exception as exc:
            self._fail("raw_reader_exception", exc)
        finally:
            self._startup.set()
            with self._lock:
                if self._tracker is not None:
                    self._tracker.fence("raw_reader_terminal")
            if not self.native_owner.close_owned():
                self._fail("raw_close_unverified")

    def _current_cached_locked(self, now):
        t = self._tracker
        return bool(self._thread and self._thread.is_alive() and self._startup.is_set()
                    and not self._stop.is_set() and not self._error and t and not t.fault
                    and 0 <= now-t.last_poll <= MAX_POLL_GAP)

    def transport_current(self) -> bool:
        # Current identity recheck is read-only metadata, not report/GET/read.
        with self._lock:
            if not self._current_cached_locked(time.monotonic()):
                return False
        if not self.native_owner.current():
            return False
        with self._lock:
            return self._current_cached_locked(time.monotonic())

    def is_ready(self) -> bool:
        """Compatibility transport-owner check; not phone/interrupt readiness."""
        return self.transport_current()

    def physical_ready(self) -> bool:
        if not self.transport_current():
            return False
        with self._lock:
            return bool(self._tracker and self._tracker.interrupt_proven)

    def semantic_input_accepted(self) -> bool:
        # A current candidate/edge source, NOT authorization to admit a visitor.
        # Stand explicitly gates typed candidates; ordinary edges only when
        # tracker admitted and current stand ingress permits them.
        return self.transport_current()

    def admitted_raw_current(self) -> bool:
        if not self.transport_current():
            return False
        with self._lock:
            return bool(self._tracker and self._tracker.ready_candidate)

    def arm_snapshot(self) -> ControlBaseline | None:
        if not self.transport_current():
            return None
        with self._lock:
            return self._tracker.arm_snapshot(epoch=self.epoch, now=time.monotonic())

    def raw_onhook_snapshot(self) -> Candidate | None:
        if not self.transport_current():
            return None
        with self._lock:
            return self._tracker.raw_onhook_snapshot(epoch=self.epoch, now=time.monotonic())

    def consume_candidate(self, candidate: Candidate, *, runtime_guard,
                          armed_baseline=None, armed_at=None) -> tuple[Edge, ...]:
        """Only stand calls inside its existing ingress/admission owner locks."""
        current = self.transport_current()
        with self._lock:
            if self._tracker is None:
                return ()
            return self._tracker.consume(candidate, epoch=self.epoch, now=time.monotonic(),
                runtime_guard=runtime_guard is True and current,
                armed_baseline=armed_baseline, armed_at=armed_at)

    def revoke_admission(self):
        """Fence old semantics/arm; require a NEW actual clean onhook packet.

        Keep transport/one-shot budget. No synthesized key-ups, GET, or cached
        old control/raw level reused after an audio/light/guardian revocation.
        """
        with self._lock:
            self._revision += 1
            self._sent_candidate = None
            t = self._tracker
            if t:
                t.pending = None
                t.baseline_armed = False
                t.baseline_receipt = None
                t.control_baseline = None
                t.admitted = False
                t.level = None
                t.last_raw_report_at = None
                t._pressed_digits = 0
                t._last_digit_edge.clear()

    def confirmed_on_hook(self) -> bool:
        # Legacy missed-hangup cleanup requires a fresh kernel level read.
        # Raw transport must NOT supply a fabricated fresh sample from cache.
        return False

    def native_release_verified(self) -> bool:
        return bool((self._thread is None or not self._thread.is_alive())
                    and self.native_owner.close_verified)

    def close(self, timeout=.5):
        self._stop.set()
        self.revoke_admission()
        if self._thread is not None:
            if self._thread is threading.current_thread():
                raise RuntimeError("cannot close raw reader from itself")
            self._thread.join(timeout=max(0.0, min(float(timeout), 2.0)))
        if not self.native_release_verified():
            raise TimeoutError("raw worker/FD retirement unverified")
        return True

    def diagnostics(self) -> dict:
        # Passive evidence only. No raw bytes, keys, device identity, or ioctl.
        now = time.monotonic()
        with self._lock:
            t = self._tracker
            current = self._current_cached_locked(now)
            actual = bool(current and t and t.interrupt_proven)
            state = "fenced" if self._error or self._stop.is_set() else (
                t.phase if t else "waiting_control")
            age = None if not t or t.last_raw_report_at is None else max(
                0.0, min(86400.0, now-t.last_raw_report_at))
            return {"backend": "hid", "ready": current,
                "physical_ready": actual, "semantic_input_accepted": current,
                "status": state, "reader_alive": bool(self._thread and self._thread.is_alive()),
                "events": t.semantic_event_count if t else 0,
                "raw_key_events": 0,  # not evdev; never conflate report and key counts
                "read_attempts": self._read_attempts, "read_batches": self._read_batches,
                "errors": int(self._error is not None),
                "last_error": dict(self._error) if self._error else None,
                "initial_level_sync": {"status": "raw_control" if t and t.control_consumed else "not_attempted"},
                "raw_transport": {"state": state, "owner_current": current,
                    "control_onhook_verified": bool(t and t.control_baseline == SPACE),
                    "interrupt_verified": actual, "standby_armed": None,  # actual stand authority
                    "report_count": t.raw_sequence if t else 0,
                    "semantic_event_count": t.semantic_event_count if t else 0,
                    "last_report_age_s": age}}
