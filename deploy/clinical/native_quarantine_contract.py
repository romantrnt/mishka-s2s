"""Fail-closed evidence contract for a future independent native quarantine.

This module does NOT implement a firewall, USB/IP policy, unbind/bind,
hardware inhibition, privileged issuer, or an actuator. A passing assessment
means only that the supplied, independently authenticated evidence has the
required structure and chronology for guardian review. It is not a lease,
proof that the host implementation exists, or permission to reset or attach.

Reason for the independent ingress-first requirement: usbipd's persisted
bindings permit attach without admin, and AutoBind policy is not attach-deny
for an already bound device. Query->unbind alone has a first-claim race.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

ROLES = ("hid", "audio", "lighting", "rfid")
REQUIRED_CHAIN = frozenset(("hid", "audio", "lighting"))
# A future externally commissioned ingress implementation must cover each
# applicable path, not assume a firewall rule applies to host loopback.
MANDATORY_ROUTE_TESTS = frozenset((
    "native_local_ipv4", "native_local_ipv6",
    "wsl_guest_to_host_current_mode", "direct_host_lan",
    "existing_flow_egress", "guardian_crash_default_deny",
    "prelogin_boot_default_deny", "first_claim_race", "unrelated_role_isolation",
))
TTL_MS = 5_000
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
OPAQUE = re.compile(r"[0-9a-f]{32,64}\Z")


def _digest(value):
    return type(value) is str and DIGEST.fullmatch(value) is not None


def _opaque(value):
    return type(value) is str and OPAQUE.fullmatch(value) is not None


def _integer(value):
    return type(value) is int and 0 <= value < (1 << 53)


@dataclass(frozen=True)
class EnrolledRole:
    role: str
    native_instance: str
    # Only exact persisted share fingerprints from the enrolled branch.
    # A generic hardware VID/PID selector may never substitute for this set.
    known_share_fingerprints: tuple[str, ...]


@dataclass(frozen=True)
class Commissioning:
    enabled: bool
    host: str
    branch: str
    guardian_source: str
    transport_fingerprint: str
    enforcement_scope: Literal["exact_role_ingress", "dedicated_usbipd_ingress"]
    role_inventory: tuple[EnrolledRole, ...]
    proof_sha256: str
    # Verified negative tests from the actual configured enforcement + hardware
    # rather than the guest process or a synthetic mock.
    route_tests: frozenset[str]
    actual_independent_output_inhibition_qualified: bool


@dataclass(frozen=True)
class RoleReadback:
    role: str
    native_instance: str
    # No current descendants/claims while evaluating upstream reenumeration.
    native_absent: bool
    usbip_claim_count: int
    # Empty current persisted share set after exact unshare; the known old
    # fingerprints are retained separately in the commissioning inventory.
    current_persisted_share_fingerprints: tuple[str, ...]
    # Actual native inventory after barrier closed and exact removal receipt.
    prior_persisted_share_fingerprints: tuple[str, ...]
    removed_share_fingerprints: tuple[str, ...]
    # Explicit native readback, not a missing or unparsed policy table.
    relevant_auto_bind_allow_count: int


@dataclass(frozen=True)
class QuarantineReadback:
    host: str
    branch: str
    guardian_source: str
    transport_fingerprint: str
    commissioned_proof_sha256: str
    host_epoch: str
    sequence: int
    monotonic_ms: int
    # Trigger and timestamps from the same native authoritative clock.
    barrier_closed_ms: int
    first_unshare_ms: int
    last_unshare_confirmed_ms: int
    enforcement_scope: Literal["exact_role_ingress", "dedicated_usbipd_ingress"]
    inventory_complete: bool
    relevant_policy_inventory_complete: bool
    actual_native_barrier_closed: bool
    actual_output_inhibited: bool
    durable_attach_admission_fence: bool
    old_guest_egress_impossible: bool
    current_branch_exact: bool
    # An ordinary "source string" alone is not proof; this readback must have
    # been independently authenticated by the commissioned adapter.
    roles: tuple[RoleReadback, ...]
    foreign_share_count: int
    foreign_current_claim_count: int
    foreign_inventory_unchanged: bool
    unresolved_prior_protected: bool | None
    current_protected: bool | None


@dataclass(frozen=True)
class Assessment:
    evidence_qualified_for_guardian_review: bool
    reason: str
    # This layer is never an authority.
    actuator_authorized: bool = False
    guest_admission_authorized: bool = False


def _deny(reason):
    return Assessment(False, reason)


def _roles_valid(enrollment):
    rows=enrollment.role_inventory
    if type(rows) is not tuple or not 3 <= len(rows) <= 4:
        return False
    if any(type(r) is not EnrolledRole or type(r.role) is not str or r.role not in ROLES or not _digest(r.native_instance)
           or type(r.known_share_fingerprints) is not tuple
           or not r.known_share_fingerprints
           or any(not _digest(v) for v in r.known_share_fingerprints)
           or len(set(r.known_share_fingerprints)) != len(r.known_share_fingerprints)
           for r in rows):
        return False
    names=[r.role for r in rows];ids=[r.native_instance for r in rows]
    shares=[v for r in rows for v in r.known_share_fingerprints]
    return (len(set(names)) == len(names) and REQUIRED_CHAIN <= set(names)
            and len(set(ids)) == len(ids) and len(set(shares)) == len(shares))


def assess(enrollment, observed, *, independent_signature_verified,
           actual_commissioning_verified, host_epoch, now_monotonic_ms,
           previous_verified_sequence):
    """Review current native evidence without creating or granting a lease.

    The caller must be an independently provisioned signature verifier/native
    adapter, and must persist used sequence/epoch and incident budgets BEFORE
    dispatch. This pure function cannot verify those operating-system facts.
    Both booleans must come from that trusted boundary, never HTTP/guest/UI.
    """
    if type(enrollment) is not Commissioning or enrollment.enabled is not True:
        return _deny("not_enrolled")
    if (independent_signature_verified is not True
            or actual_commissioning_verified is not True
            or type(observed) is not QuarantineReadback):
        return _deny("independent_source_unproved")
    if not (_digest(enrollment.host) and _digest(enrollment.branch)
            and _digest(enrollment.guardian_source) and _digest(enrollment.transport_fingerprint) and _digest(enrollment.proof_sha256)
            and enrollment.enforcement_scope in ("exact_role_ingress", "dedicated_usbipd_ingress")
            and _roles_valid(enrollment)):
        return _deny("invalid_enrollment")
    if (type(enrollment.route_tests) is not frozenset
            or enrollment.route_tests != MANDATORY_ROUTE_TESTS
            or enrollment.actual_independent_output_inhibition_qualified is not True):
        return _deny("commissioning_qualification_unproved")
    if (observed.host != enrollment.host or observed.branch != enrollment.branch
            or observed.guardian_source != enrollment.guardian_source
            or observed.transport_fingerprint != enrollment.transport_fingerprint
            or observed.commissioned_proof_sha256 != enrollment.proof_sha256
            or observed.enforcement_scope != enrollment.enforcement_scope
            or not _opaque(host_epoch) or observed.host_epoch != host_epoch):
        return _deny("enrollment_identity_unproved")
    if (not _integer(observed.sequence) or observed.sequence < 1
            or not _integer(previous_verified_sequence)
            or observed.sequence <= previous_verified_sequence):
        return _deny("replayed_or_invalid_sequence")
    if (not _integer(now_monotonic_ms) or not _integer(observed.monotonic_ms)
            or not 0 <= now_monotonic_ms-observed.monotonic_ms <= TTL_MS):
        return _deny("stale_native_readback")
    if (observed.unresolved_prior_protected is not False
            or not (observed.current_protected is False or observed.current_protected is None)):
        return _deny("protected_or_unresolved_owner")
    if (observed.inventory_complete is not True
            or observed.relevant_policy_inventory_complete is not True
            or observed.current_branch_exact is not True):
        return _deny("native_inventory_unproved")
    if (observed.actual_native_barrier_closed is not True
            or observed.actual_output_inhibited is not True
            or observed.durable_attach_admission_fence is not True
            or observed.old_guest_egress_impossible is not True):
        return _deny("barrier_or_egress_unproved")
    times=(observed.barrier_closed_ms, observed.first_unshare_ms,
           observed.last_unshare_confirmed_ms, observed.monotonic_ms)
    if (any(not _integer(v) for v in times)
            or not times[0] < times[1] <= times[2] <= times[3]):
        return _deny("ingress_not_closed_before_unshare")
    if not (_integer(observed.foreign_share_count)
            and _integer(observed.foreign_current_claim_count)
            and observed.foreign_inventory_unchanged is True):
        return _deny("foreign_scope_unproved")
    # Service-wide ingress blocking is allowed to be reviewed only for a
    # dedicated implementation with positively zero foreign shares/claims.
    if (observed.enforcement_scope == "dedicated_usbipd_ingress"
            and (observed.foreign_share_count or observed.foreign_current_claim_count)):
        return _deny("foreign_scope_unproved")
    if type(observed.roles) is not tuple or len(observed.roles) != len(enrollment.role_inventory):
        return _deny("role_inventory_mismatch")
    expected={r.role:r for r in enrollment.role_inventory}
    read={}
    for r in observed.roles:
        if (type(r) is not RoleReadback or type(r.role) is not str or r.role in read or r.role not in expected
                or r.native_instance != expected[r.role].native_instance):
            return _deny("role_inventory_mismatch")
        read[r.role]=r
        if r.native_absent is not True:
            return _deny("native_descendant_present")
        if not _integer(r.usbip_claim_count) or r.usbip_claim_count != 0:
            return _deny("role_claim_present_or_unproved")
        if (type(r.current_persisted_share_fingerprints) is not tuple
                or len(r.current_persisted_share_fingerprints) != 0):
            return _deny("persisted_share_present_or_unproved")
        prior=r.prior_persisted_share_fingerprints
        removed=r.removed_share_fingerprints
        if (type(prior) is not tuple or type(removed) is not tuple
                or any(not _digest(v) for v in prior+removed)
                or len(set(prior)) != len(prior) or len(set(removed)) != len(removed)
                or set(prior) != set(removed)
                or not set(prior) <= set(expected[r.role].known_share_fingerprints)):
            return _deny("exact_unshare_receipt_unproved")
        if not _integer(r.relevant_auto_bind_allow_count) or r.relevant_auto_bind_allow_count != 0:
            return _deny("auto_bind_policy_present_or_unproved")
    if set(read) != set(expected):
        return _deny("role_inventory_mismatch")
    # UNKNOWN current protected is acceptable ONLY for quarantined native
    # enumeration, never for WSL termination/rebind/admission; prior protected
    # must be durably clear and all independent barriers proven above.
    return Assessment(True, "native_quarantine_evidence_for_guardian_review")
