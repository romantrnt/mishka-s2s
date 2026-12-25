"""Passive, bounded projections of actual recovery-owner evidence; no device I/O."""
from __future__ import annotations

import math

ROLES = ("hid", "audio", "lighting", "rfid")
ATTENTION_REASONS = frozenset(("host_attached_guest_missing", "approved_role_unrecovered",
                               "ambiguous_role_identity", "unshared_role", "host_status_unavailable"))
ATTENTION_LABELS = {
    "host_attached_guest_missing": "host attached / guest missing",
    "approved_role_unrecovered": "approved role still missing",
    "ambiguous_role_identity": "role identity ambiguous",
    "unshared_role": "role not shared",
    "host_status_unavailable": "host status unavailable",
}


def host_attention(value):
    """Only a real HostAttachRecovery snapshot may establish attention.

    Host attach alone is never guest endpoint readiness. RFID is optional.
    No arbitrary text, paths, hardware IDs or per-device serials are emitted.
    """
    if not isinstance(value, dict):
        return {}
    result = {}
    for role in ROLES:
        item = value.get(role)
        if not isinstance(item, dict):
            continue
        reason, count, required, elapsed = (item.get(k) for k in ("reason", "consecutive", "required", "age_s"))
        if (not isinstance(reason, str) or reason not in ATTENTION_REASONS
                or type(count) is not int or not 3 <= count < 2**31
                or required is not (role != "rfid")
                or type(elapsed) not in (int, float) or not 0 <= elapsed <= 10**15 or not math.isfinite(elapsed)):
            continue
        result[role] = {"reason": reason, "consecutive": count, "required": required,
                        "age_s": round(elapsed, 3)}
    return result
