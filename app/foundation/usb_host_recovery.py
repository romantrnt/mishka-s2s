"""One bounded Windows attach attempt per missing approved set; never grants readiness."""
from __future__ import annotations

import asyncio
import math
import os
import time

from . import runtime_env
from .usb_healer import Enrollment, Plan, RoleHealer

ROLES = ("hid", "lighting", "audio", "rfid")
OUTCOMES = ("attached", "already_attached", "missing", "ambiguous", "not_shared")
# An attachment claim is not a guest endpoint. Attention describes only
# repeated observations; it cannot grant I/O, reset a device, or imply cause.
_ATTENTION = {
    "already_attached": "host_attached_guest_missing",
    "missing": "approved_role_unrecovered",
    "ambiguous": "ambiguous_role_identity",
    "not_shared": "unshared_role",
    "host_error": "host_status_unavailable",
}
_ATTENTION_THRESHOLD = 3


class HostAttachRecovery:
    """Driven by the existing five-second hardware loop. No second watcher."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.task = None
        self._selection = ()
        self._epoch = 0
        self._due = 0.
        self._attempt = 0
        self._state = "inactive"
        self._outcomes = {}
        self._repeated = {}
        self._role_healer = RoleHealer()

    def observe(self, usb, missing):
        now = self.clock()
        enabled = bool(os.getenv("WSL_DISTRO_NAME"))
        selection = tuple(
            (role, usb.roles[role]) for role in ROLES
            if enabled and role in missing and usb.status.get(role) == "missing_or_unapproved"
            and usb.roles.get(role) in usb.approved and usb.roles.get(role)
            and list(usb.roles.values()).count(usb.roles[role]) == 1
        )
        if selection != self._selection:
            # Keep evidence for unchanged missing identities, but never let
            # one role carry another role's observations or a returned role's
            # old attention into its next loss.
            unchanged = set(selection) & set(self._selection)
            self._repeated = {r: v for r, v in self._repeated.items()
                              if any(r == selected for selected, _ in unchanged)}
            self._selection = selection
            self._epoch += 1
            self._attempt, self._due = 0, now
            self._outcomes = {role: "waiting" for role, _ in selection}
        if not selection:
            self._state = "idle" if enabled else "inactive"
            return
        if self.task is not None and not self.task.done():
            self._state = "checking"
            return
        if now < self._due:
            self._state = "retry"
            return
        self._state = "checking"
        self._attempt += 1
        epoch = self._epoch

        async def run():
            try:
                report = await asyncio.to_thread(runtime_env.attach_wsl_usb, best_effort=True,
                                                 only_ids=tuple(vidpid for _, vidpid in selection))
                outcomes = {role: next((code for code in OUTCOMES if vidpid in report.get(code, ())),
                                       "host_error") for role, vidpid in selection}
            except Exception:
                # The CLI (including OS exception text) can contain private paths or serials.
                outcomes = {role: "host_error" for role, _ in selection}
            if self._epoch == epoch:
                observed_at = self.clock()
                for role, outcome in outcomes.items():
                    if outcome not in _ATTENTION:
                        self._repeated.pop(role, None)
                        continue
                    old = self._repeated.get(role)
                    count, since = ((min(old[1] + 1, 2**31 - 1), old[2])
                                    if old and old[0] == outcome else (1, observed_at))
                    self._repeated[role] = (outcome, count, since)
                self._outcomes = outcomes
                self._state = "retry"
                self._due = observed_at + min(30, 5 << min(3, self._attempt - 1))

        self.task = asyncio.create_task(run(), name="clinical-usb-attach")

    def _healer_scope(self, expected_epoch, enrolled):
        # Private extension point of this same host dispatcher, not a second
        # monitor or external mutation API. Current boot has no enrolled
        # Windows guardian and therefore calls neither method.
        if (type(expected_epoch) is not int or expected_epoch != self._epoch
                or type(enrolled) is not Enrollment or not enrolled.valid()
                or (enrolled.role, enrolled.vid_pid) not in self._selection
                or (self.task is not None and not self.task.done())):
            return False
        previous = self._repeated.get(enrolled.role)
        return bool(previous and previous[0] == "already_attached" and previous[1] >= _ATTENTION_THRESHOLD)

    def plan_role_recovery(self, expected_epoch, enrolled, lease, observed):
        if not self._healer_scope(expected_epoch, enrolled):
            return Plan("blocked", "dispatcher_scope_unproven", getattr(enrolled, "role", None))
        return self._role_healer.plan(enrolled, lease, observed, round(self.clock()*1000))

    def simulate_role_recovery(self, expected_epoch, enrolled, lease, observed, rechecked, executor):
        if not self._healer_scope(expected_epoch, enrolled):
            return Plan("blocked", "dispatcher_scope_unproven", getattr(enrolled, "role", None))
        return self._role_healer.dispatch_simulated(enrolled, lease, observed, rechecked,
                                                    round(self.clock()*1000), executor)

    def snapshot(self):
        now = self.clock()
        result = {"state": self._state, "roles": dict(self._outcomes), "attempt": self._attempt,
                  "retry_in_s": max(0, math.ceil(self._due - now)) if self._state == "retry" else 0}
        attention = {role: {"reason": _ATTENTION[outcome], "consecutive": count,
                            "required": role != "rfid", "age_s": max(0, math.floor(now - since))}
                     for role, (outcome, count, since) in self._repeated.items()
                     if count >= _ATTENTION_THRESHOLD}
        if attention:
            result["attention"] = attention
        return result
