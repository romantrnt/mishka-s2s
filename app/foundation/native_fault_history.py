"""Bounded process-local first-fault evidence; never a recovery/admission guard."""
from collections import deque
import hashlib
import json
import math
import threading
import time

from .clinical_usb import Endpoint

_ROLES = frozenset({"hid", "lighting", "audio"})
_STAGES = frozenset({
    "device_unavailable", "device_disconnected", "reader_exception",
    "input_desynchronized", "dispatch_failure", "guardian_fence",
    "clinical_role_or_reader_unready", "clinical_role_changed_or_missing",
    "lighting_rebind_failed", "audio_role_or_owner_unready",
    "serial_read", "serial_batch_write", "serial_batch_retry",
    "terminal_dark_recovery", "output_batch_write", "output_queue_overflow",
})
_EXCEPTIONS = frozenset({
    "OSError", "TimeoutError", "ConnectionError", "BufferError", "RuntimeError",
    "ValueError", "TypeError", "InterruptedError", "BlockingIOError",
    "FileNotFoundError", "PermissionError", "BrokenPipeError",
    "_IncompleteLightingLineError", "OtherError",
})


def _number(value, maximum=2**63-1):
    return value if type(value) is int and 0 <= value <= maximum else None


def _enum(value, allowed):
    return value if type(value) is str and value in allowed else None


def _incarnation(role, endpoint):
    # Only the already verified enrolled endpoint object held by this exact
    # owner. No current sysfs read or raw device pathname/USB ID is exported.
    if type(endpoint) is not Endpoint:
        return None
    wire = json.dumps([role, str(endpoint.parent), endpoint.generation,
                       str(endpoint.node)], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(wire.encode("ascii")).hexdigest()


class NativeFaultHistory:
    MAX_ENTRIES = 24

    def __init__(self):
        self._lock = threading.Lock()
        self._rows = deque(maxlen=self.MAX_ENTRIES)
        self._latest = {}

    def record(self, role, owner_generation, evidence, *, endpoint=None):
        """One first fault per role+owner generation; no payload/error prose."""
        if role not in _ROLES or _number(owner_generation) is None:
            return
        evidence = evidence if type(evidence) is dict else {}
        stamp = evidence.get("at_monotonic")
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
            stamp = time.monotonic()
        row = {
            "role": role, "owner_generation": owner_generation,
            "instance_sha256": _incarnation(role, endpoint),
            "output_generation": _number(evidence.get("generation")) if role == "lighting" else None,
            "stage": _enum(evidence.get("fault_stage"), _STAGES) or _enum(evidence.get("stage"), _STAGES) or _enum(evidence.get("kind"), _STAGES) or "unknown",
            "exception_type": _enum(evidence.get("exception_type"), _EXCEPTIONS),
            "cause_type": _enum(evidence.get("cause_type"), _EXCEPTIONS),
            "errno": _number(evidence.get("errno"), 4095),
            "at_monotonic": stamp,
        }
        with self._lock:
            if owner_generation <= self._latest.get(role, -1):
                return
            self._latest[role] = owner_generation
            self._rows.append(row)

    def snapshot(self):
        with self._lock:
            return [dict(row) for row in self._rows]
