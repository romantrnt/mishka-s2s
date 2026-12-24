"""One bounded Windows attach attempt per missing approved set; never grants readiness."""
from __future__ import annotations

import asyncio
import math
import os
import time

from . import runtime_env

ROLES = ("hid", "lighting", "audio", "rfid")
OUTCOMES = ("attached", "already_attached", "missing", "ambiguous", "not_shared")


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
                self._outcomes = outcomes
                self._state = "retry"
                self._due = self.clock() + min(30, 5 << min(3, self._attempt - 1))

        self.task = asyncio.create_task(run(), name="clinical-usb-attach")

    def snapshot(self):
        return {"state": self._state, "roles": dict(self._outcomes), "attempt": self._attempt,
                "retry_in_s": max(0, math.ceil(self._due - self.clock())) if self._state == "retry" else 0}
