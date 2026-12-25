"""Bounded technical observations only: no conversation journal or disk writes."""
from collections import deque
from copy import deepcopy
from hashlib import blake2b
import asyncio
import secrets
import threading
import time

from .canonical_contract import STATE_NAMES
from .domain import EVENT_TYPES


COMPONENTS = frozenset({
    "hid_start", "hid_reader", "physical_lighting_loss", "story_playback",
    "device_command", "panel_session", "uart_ingress", "uart_egress",
    "raw_uart", "phrase_audio", "story_audio", "shutdown",
    "headless_audio", "headless_audio_capture", "headless_audio_processing",
})
LIGHT_CHECKS = frozenset({"checking", "write_timeout", "transport"})
STATUSES = frozenset({
    "ready", "degraded", "available", "unavailable", "simulated", "active",
    "stopped", "not_started", "device_unavailable", "device_disconnected",
    "input_desynchronized", "reader_exception", "dispatch_failure", "unknown",
})
RUNTIME_STATES = frozenset({"BOOTING", "WARMING_UP", "READY", "DEGRADED", "STOPPING"})


def enum(value, allowed, default="unknown"):
    return value if isinstance(value, str) and value in allowed else default


class OperatorMonitor:
    MAX_WAITERS = 8
    MAX_WAIT_MS = 800

    def __init__(self, capacity=240):
        self._lock = threading.Lock()
        self._items = deque(maxlen=capacity)
        self._cursor = 0
        self._revision = 0
        self._waiters = {}
        self._stream = secrets.token_hex(8)  # Process identity, never a visitor identifier.
        self._mode = "idle"
        # Process-private lookup only. Never store a visitor ID in a timeline
        # or send it to either UI. Closed episodes live only in the bounded log.
        self._scope_key = secrets.token_bytes(32)
        self._alerts = {}
        # A second session opening/closing Help must not dismiss the first
        # session's disclosure. Like alerts, notices are scoped to a live visit.
        self._notices = {}
        self._health = None
        self._append("started", {})

    def _append(self, kind, data, level="info"):
        self._cursor += 1
        item = {"cursor": self._cursor, "at": time.time(), "kind": kind, "level": level, "data": data}
        self._items.append(item)
        self._changed_locked()
        return item

    def _changed_locked(self):
        """Coalesce each observer wake. No waiting, snapshot or I/O in publication."""
        self._revision += 1
        if not self._waiters:
            return
        waiters, self._waiters = self._waiters, {}
        for event, loop in waiters.items():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # client loop has already shut down
                pass

    async def wait_for_change(self, *, stream, after, revision, wait_ms):
        """Bounded full-operator wait; health changes still get a periodic poll.

        Return False on saturation so the client uses its ordinary poll cadence.
        An already changed process/cursor/revision never sleeps. Cancellation
        removes its registration, without retaining session content or a thread.
        """
        if not 0 < wait_ms <= self.MAX_WAIT_MS:
            return False
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        with self._lock:
            if stream != self._stream or after != self._cursor or revision != self._revision:
                return True
            if len(self._waiters) >= self.MAX_WAITERS:
                return False
            self._waiters[event] = loop
        try:
            try:
                await asyncio.wait_for(event.wait(), wait_ms / 1000)
            except asyncio.TimeoutError:
                pass
        finally:
            with self._lock:
                self._waiters.pop(event, None)
        return True

    def event(self, event):
        if not isinstance(event, dict):
            return
        kind = enum(event.get("event_type") or event.get("type"), EVENT_TYPES, None)
        if kind is None or kind in {"SilentHoldTick", "MenuTutorialStep", "StoryPositionUpdated"}:
            return
        data = {"event": kind}
        payload = event.get("payload")
        if kind in {"ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld"} and isinstance(payload, dict):
            button = payload.get("button_id")
            if type(button) is int and 1 <= button <= 7:
                data["button"] = button
        with self._lock:
            self._append("event", data)

    def _scope(self, sid):
        if not isinstance(sid, str):
            return None
        return blake2b(sid.encode("utf-8", "surrogatepass"), key=self._scope_key, digest_size=16).digest()

    def _end_locked(self, owner):
        previous = self._alerts.pop(owner, None)
        if previous:
            item = self._append("alert_ended", {"kind": previous["kind"], "adult_acknowledged": False})
            item["episode"] = previous["episode"]

    def session_reset(self, session_id):
        with self._lock:
            owner = self._scope(session_id)
            self._end_locked(owner)
            if self._notices.pop(owner, None) is not None:
                self._changed_locked()

    def observe(self, state, event):
        self.state(state, session_id=event.session_id)
        self.event({"type": event.event_type, "payload": event.payload})

    def state(self, state, *, session_id=None):
        if not isinstance(state, dict):
            state = {}
        owner = self._scope(session_id if session_id is not None else state.get("session_id"))
        mode = enum(state.get("mode"), STATE_NAMES | {"idle"})
        eligible = ({"help_requested", "urgent_safety"} if mode == "safety_stop"
                    else {"help_button", "help_voice"} if mode == "wellbeing_check" else set())
        kind = enum(state.get("support_alert_kind"), eligible, None)
        nc_kind = enum(state.get("non_critical_alert_kind"), {"child_complaint", "ambiguous_distress", "help_shared"}, None)
        nc_seq = int(state.get("non_critical_alert_seq") or 0) if nc_kind else 0
        with self._lock:
            if mode != self._mode:
                self._append("state", {"from": self._mode or "unknown", "to": mode})
                self._mode = mode
            previous = self._alerts.get(owner)
            if kind is None:
                self._end_locked(owner)
            elif not previous or previous["kind"] != kind:
                item = self._append("alert_opened", {"kind": kind},
                                    "info" if kind in {"help_button", "help_voice"} else "error")
                # Upgrades retain the original episode without a false resolution.
                item["episode"] = previous["episode"] if previous else item["cursor"]
                self._alerts[owner] = {"kind": kind, "opened_at": item["at"], "cursor": item["cursor"],
                                       "episode": item["episode"], "adult_acknowledged": False,
                                       "delivery_confirmed": False}
            if nc_kind is None or mode in {"idle", "session_closed", "soft_end"}:
                if self._notices.pop(owner, None) is not None:
                    self._changed_locked()
            elif nc_seq > self._notices.get(owner, {}).get("seq", 0):
                item = self._append("support_notice", {
                    "kind": nc_kind, "seq": nc_seq, "level": "non_critical",
                    "adult_acknowledged": False, "delivery_confirmed": False,
                }, "info")
                self._notices[owner] = {
                    "kind": nc_kind, "seq": nc_seq, "level": "non_critical",
                    "opened_at": item["at"], "cursor": item["cursor"],
                    "adult_acknowledged": False, "delivery_confirmed": False,
                }

    def error(self, item):
        # Never retain exception messages, paths, IDs or arbitrary diagnostic strings.
        stage = item.get("stage") if isinstance(item, dict) else None
        with self._lock:
            self._append("error", {"component": enum(stage, COMPONENTS)}, "error")

    def has_active_alerts(self) -> bool:
        with self._lock:
            return bool(self._alerts or self._notices)

    def reset(self, *, clear_alerts=True):
        self.state({"mode": "idle"})
        with self._lock:
            if clear_alerts:
                self._notices.clear()
                for owner in tuple(self._alerts):
                    self._end_locked(owner)
            self._append("reset", {})

    def snapshot(self, *, after=0, stream="", health=None, runtime=None, lighting=None):
        health = health if isinstance(health, dict) else {}
        safe_health = {"status": enum(health.get("status"), STATUSES),
                       "runtime": enum(runtime, RUNTIME_STATES),
                       "handset": enum(health.get("handset"), {"up", "down"}),
                       "hardware_mode": enum(health.get("hardware_mode"), {"physical", "simulator"}),
                       "venue_context": enum(health.get("venue_context"), {"exhibition", "clinical"}, "clinical")}
        # A failed audio direction does not imply a missing USB phone.
        for key in ("phone_connected", "audio_input_ready", "audio_output_ready"):
            safe_health[key] = health[key] if type(health.get(key)) is bool else None
        for key in ("audio", "hid", "lighting"):
            source = health.get(key)
            safe_health[key] = enum(source.get("status") if isinstance(source, dict) else None, STATUSES)
        source = health.get("lighting")
        check = enum(source.get("check"), LIGHT_CHECKS, None) if isinstance(source, dict) else None
        if safe_health["lighting"] == "unavailable" and check:
            safe_health["lighting_check"] = check
        targets = lighting if isinstance(lighting, dict) else {}
        safe_health["lit_channels"] = sum(type(targets.get(str(i))) is int and targets[str(i)] == 1 for i in range(18))
        component_health = {key: value for key, value in safe_health.items() if key != "lit_channels"}
        with self._lock:
            if component_health != self._health:
                self._append("health", component_health)
                self._health = component_health
            restart = bool(stream and stream != self._stream) or after > self._cursor
            oldest = self._items[0]["cursor"]
            gap = restart or (after > 0 and after < oldest - 1)
            since = 0 if gap else after
            # The singular field remains usable by existing polling clients.
            priority = {"urgent_safety": 0, "help_requested": 1}
            active = sorted(self._alerts.values(), key=lambda a: (priority.get(a["kind"], 2), a["episode"]))
            notice = max(self._notices.values(), default=None,
                         key=lambda n: (n["kind"] != "help_shared", n["cursor"]))
            return {"stream": self._stream, "cursor": self._cursor, "observation_revision": self._revision,
                    "gap": gap, "sampled_at": time.time(),
                    "oldest_cursor": oldest, "capacity": self._items.maxlen,
                    "items": deepcopy([item for item in self._items if item["cursor"] > since]),
                    "alert": dict(active[0]) if active else None, "alerts": deepcopy(active),
                    "non_critical_alert": deepcopy(notice), "health": dict(safe_health), "mode": self._mode,
                    "storage": "bounded_process_memory", "transcripts_enabled": False}


class OperatorErrorBuffer(deque):
    """Keep existing error semantics and observe only a fixed component code."""
    def __init__(self, monitor, *, maxlen):
        super().__init__(maxlen=maxlen)
        self._monitor = monitor

    def append(self, item):
        super().append(item)
        self._monitor.error(item)
