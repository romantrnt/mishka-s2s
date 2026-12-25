"""Exact-role USB recovery planning. No live Windows execution is exposed.

Host observations/leases here are fixture or future *verified internal* objects,
not authority derived from HTTP/JSON. The only executor shipped is synthetic.
Clinical USB dispatcher owns one healer; a supervisor must never start another.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
from typing import Optional

ROLES = ("hid", "audio", "lighting", "rfid")
ACTION = "pnp_restart_exact_role"
COMMAND = r"C:\Windows\System32\pnputil.exe"
MAX_ATTEMPTS = 2
COOLDOWN_MS = 30_000
WAIT_MS = 30_000
OBSERVATION_MAX_MS = 3_000
LEASE_MAX_MS = 8_000
HOOK_MAX_MS = 2_000

_VID = re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}")
_INSTANCE = re.compile(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\[A-Z0-9&_.#-]{1,128}")
_STUB_INSTANCE = re.compile(r"USB\\VID_80EE&PID_CAFE\\[A-Z0-9&_.#-]{1,128}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_LOCATION = re.compile(r"PCIROOT\([0-9A-F]+\)(?:#PCI\([0-9A-F]+\))+#USBROOT\([0-9A-F]+\)(?:#USB\([0-9A-F]+\)){1,8}")
_BUS = re.compile(r"[1-9][0-9]?-[1-9][0-9]?")
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,96}")


def token(value):
    return type(value) is str and bool(_TOKEN.fullmatch(value))


def integer(value, low=0, high=2**63-1):
    return type(value) is int and low <= value <= high


def exact(value, truth):
    return value is truth


def recent(now, then, max_age):
    return integer(now) and integer(then) and 0 <= now-then <= max_age


@dataclass(frozen=True)
class Enrollment:
    role: str
    vid_pid: str
    instance_id: str
    location_path: str
    bus_id: str
    enrollment_generation: str
    owner_key: str
    dedicated_port: bool
    exclusive_wsl: bool
    single_role_device: bool
    parent_hub_attested: bool
    parent_fingerprint: str

    def valid(self):
        if not (self.role in ROLES and type(self.vid_pid) is str and _VID.fullmatch(self.vid_pid)
                and type(self.instance_id) is str and type(self.location_path) is str
                and type(self.bus_id) is str and _LOCATION.fullmatch(self.location_path)
                and _BUS.fullmatch(self.bus_id) and token(self.enrollment_generation)
                and token(self.owner_key) and self.dedicated_port is True
                and self.exclusive_wsl is True and self.single_role_device is True
                and self.parent_hub_attested is True
                and type(self.parent_fingerprint) is str and _SHA256.fullmatch(self.parent_fingerprint)):
            return False
        m = _INSTANCE.fullmatch(self.instance_id)
        # No wildcard, interface child, unknown descriptor, hub, or generic ID.
        return bool(m and ":".join(m.groups()).lower() == self.vid_pid
                    and self.vid_pid not in {"0000:0000", "0000:0002"})

    def fingerprint(self):
        if not self.valid():
            return None
        return hashlib.sha256("\0".join((self.role,self.vid_pid,self.instance_id,
            self.location_path,self.bus_id,self.enrollment_generation,self.owner_key,
            self.parent_fingerprint)).encode()).hexdigest()


@dataclass(frozen=True)
class RecoveryLease:
    action: str
    role: str
    target_fingerprint: str
    owner_key: str
    generation: int
    incident_id: str
    nonce: str
    issued_mono_ms: int
    expires_mono_ms: int
    host_epoch: str
    claim_generation: str
    old_guest_generation: str
    maintenance_held: bool
    verified_onhook: bool
    onhook_mono_ms: int
    active_visit: bool
    urgent: bool
    cleanup_complete: bool
    fault_revoked: bool

    def valid(self, now):
        return bool(self.action == ACTION and self.role in ROLES
            and all(token(v) for v in (self.owner_key,self.incident_id,self.nonce,
                self.host_epoch,self.claim_generation,self.old_guest_generation))
            and integer(self.generation,1) and recent(now,self.issued_mono_ms,LEASE_MAX_MS)
            and integer(self.expires_mono_ms) and now <= self.expires_mono_ms
            and 0 < self.expires_mono_ms-self.issued_mono_ms <= LEASE_MAX_MS
            and recent(now,self.onhook_mono_ms,HOOK_MAX_MS)
            and self.maintenance_held is True and self.verified_onhook is True
            and self.active_visit is False and self.urgent is False
            and self.cleanup_complete is True and self.fault_revoked is True)


@dataclass(frozen=True)
class HostObservation:
    role: str
    instance_id: str
    location_path: str
    bus_id: str
    vid_pid: str
    host_epoch: str
    claim_generation: str
    pnp_generation: str
    owner_key: str
    observed_mono_ms: int
    sequence: int
    consecutive: int
    state: str
    exact_match_count: int
    local_attested: bool
    foreign_owner: bool
    guest_absent: bool
    old_owner_released: bool
    unknown_descriptor: bool
    single_role_scope: bool
    parent_location_attested: bool
    # USB/IP substitutes an exact present stub for the original approved
    # PnP instance while attached. Scope is the *mapped instance*, never
    # the generic 80ee:cafe hardware ID nor the absent original.
    target_kind: str
    target_instance_id: str
    target_pnp_present: bool
    original_pnp_present: bool
    target_location_path: str
    target_parent_fingerprint: str
    target_claim_matches: bool
    target_match_count: int

    def matches(self, enrolled):
        return (self.role,self.instance_id,self.location_path,self.bus_id,self.vid_pid,
                self.owner_key) == (enrolled.role,enrolled.instance_id,enrolled.location_path,
                enrolled.bus_id,enrolled.vid_pid,enrolled.owner_key)

    def mapped_stub(self, enrolled):
        return bool(self.target_kind == "usbipd_stub"
            and type(self.target_instance_id) is str and _STUB_INSTANCE.fullmatch(self.target_instance_id)
            and self.target_instance_id != enrolled.instance_id
            and self.target_pnp_present is True and self.original_pnp_present is False
            and self.target_location_path == enrolled.location_path
            and self.target_parent_fingerprint == enrolled.parent_fingerprint
            and self.target_claim_matches is True and integer(self.target_match_count,1,1))

    def fresh(self, now):
        return (recent(now,self.observed_mono_ms,OBSERVATION_MAX_MS)
                and integer(self.sequence,1) and integer(self.consecutive,3,2**31-1)
                and integer(self.exact_match_count,1,1)
                and all(token(v) for v in (self.host_epoch,self.claim_generation,self.pnp_generation,self.owner_key)))


@dataclass(frozen=True)
class Plan:
    phase: str
    reason: str
    role: str
    argv: tuple = field(default=(), repr=False, compare=False)
    # "ready" can only come from the normal Clinical admission owner, never this helper.
    def receipt(self):
        return {"phase":self.phase,"reason":self.reason,"role":self.role if self.role in ROLES else None,
                "command_kind":ACTION if self.argv else None,"live_execution":False,"ready":False}


@dataclass
class _Episode:
    incident_id: str
    owner_key: str
    host_epoch: str
    attempts: int = 0
    phase: str = "observe"
    due_mono_ms: int = 0
    nonces: set = field(default_factory=set)
    last_sequence: int = 0
    old_pnp_generation: str = ""
    old_guest_generation: str = ""
    old_owner_generation: int = 0
    target_fingerprint: str = ""


class PnPCommandAdapter:
    @staticmethod
    def restart_argv(enrolled,observed):
        if (type(enrolled) is not Enrollment or not enrolled.valid()
                or type(observed) is not HostObservation or not observed.matches(enrolled)
                or not observed.mapped_stub(enrolled)):
            raise ValueError("unapproved exact mapped PnP instance")
        return (COMMAND, "/restart-device", observed.target_instance_id)


class SyntheticWindowsExecutor:
    """No subprocess, shell, Windows API or device access, ever."""
    def __init__(self, outcome="completed"):
        if outcome not in ("completed","definite_failure","unknown"):
            raise ValueError("invalid synthetic outcome")
        self.outcome = outcome
        self.calls = []
    def restart(self, argv, *, timeout_s, shell):
        assert timeout_s == 15 and shell is False
        assert type(argv) is tuple and len(argv)==3 and argv[:2]==(COMMAND,"/restart-device")
        assert type(argv[2]) is str and _STUB_INSTANCE.fullmatch(argv[2])
        self.calls.append(argv)
        return self.outcome


@dataclass(frozen=True)
class RebindReceipt:
    role: str
    incident_id: str
    owner_key: str
    host_epoch: str
    target_fingerprint: str
    host_pnp_generation: str
    new_guest_generation: str
    new_owner_generation: int
    observed_mono_ms: int
    onhook_mono_ms: int
    exact_host_identity: bool
    verified_guest_endpoint: bool
    all_required_ready: bool
    verified_onhook: bool
    active_visit: bool
    urgent: bool
    old_owner_released: bool
    fresh_dark_host_write: bool
    dark_writer_verified_current: bool


class RoleHealer:
    """A synthetic single-owner transaction model. No real restart capability.

    The caller must be one existing Clinical dispatcher and receive fresh
    evidence from a private guardian. JSON claims are NOT a guardian.
    A process migration requires durable, private pre-dispatch fencing before
    enabling any real executor; no recovery authority is persisted here.
    """
    def __init__(self):
        self._episodes = {}
        self._inflight = None

    def _blocked(self, reason, role):
        return Plan("blocked", reason, role)

    def plan(self, enrolled: Optional[Enrollment], lease: Optional[RecoveryLease],
             observed: Optional[HostObservation], now):
        role = observed.role if type(observed) is HostObservation else None
        if type(enrolled) is not Enrollment or not enrolled.valid():
            return self._blocked("enrollment_unavailable",role)
        role = enrolled.role
        if role == "rfid":
            return self._blocked("optional_reader_engineering_only",role)
        if type(observed) is not HostObservation:
            return self._blocked("observation_unavailable",role)
        if observed.unknown_descriptor is not False:
            return self._blocked("unknown_descriptor",role)
        if observed.state != "attached_guest_missing":
            return self._blocked("existing_attach_or_remote_maintenance",role)
        if not observed.fresh(now) or not observed.matches(enrolled):
            return self._blocked("identity_or_observation_unproven",role)
        if not observed.mapped_stub(enrolled):
            return self._blocked("exact_present_stub_unproven",role)
        if (observed.local_attested is not True or observed.foreign_owner is not False
                or observed.guest_absent is not True or observed.old_owner_released is not True
                or observed.single_role_scope is not True or observed.parent_location_attested is not True):
            return self._blocked("owner_unattested",role)
        if type(lease) is not RecoveryLease or not lease.valid(now):
            return self._blocked("safe_lease_unavailable",role)
        if ((lease.role,lease.owner_key,lease.target_fingerprint,lease.host_epoch,lease.claim_generation) !=
            (role,enrolled.owner_key,enrolled.fingerprint(),observed.host_epoch,observed.claim_generation)):
            return self._blocked("lease_mismatch",role)
        if self._inflight is not None or any(
                other != role and episode.phase != "handoff"
                for other, episode in self._episodes.items()):
            # A common physical hub may share failures. Never accumulate
            # destructive role operations while another is unresolved.
            return self._blocked("dispatcher_busy",role)
        previous=self._episodes.get(role)
        if previous is not None:
            if previous.phase=="handoff":
                if (lease.incident_id == previous.incident_id or
                        lease.generation <= previous.old_owner_generation):
                    return self._blocked("retired_incident",role)
            else:
                if ((lease.incident_id,lease.owner_key,lease.host_epoch,lease.target_fingerprint) !=
                    (previous.incident_id,previous.owner_key,previous.host_epoch,previous.target_fingerprint)):
                    return self._blocked("unresolved_incident_changed",role)
                if previous.phase in ("waiting_reenumeration","quarantine"):
                    return self._blocked("pending_result_unproven",role)
                if previous.attempts >= MAX_ATTEMPTS:
                    return self._blocked("budget_exhausted",role)
                if now < previous.due_mono_ms:
                    return Plan("cooldown","retry_later",role)
                if lease.nonce in previous.nonces or observed.sequence <= previous.last_sequence:
                    return self._blocked("replayed_lease_or_observation",role)
        # PnPUtil exact full *present stub* instance path, not the absent
        # physical original or all devices sharing the generic stub VID/PID.
        return Plan("eligible_dry_run","exact_role_plan_only",role,
                    PnPCommandAdapter.restart_argv(enrolled,observed))

    def dispatch_simulated(self, enrolled, lease, observed, rechecked, now,
                           executor: SyntheticWindowsExecutor):
        if type(executor) is not SyntheticWindowsExecutor:
            return self._blocked("real_execution_disabled",getattr(observed,"role",None))
        first=self.plan(enrolled,lease,observed,now)
        if not first.argv:
            return first
        again=self.plan(enrolled,lease,rechecked,now)
        if not again.argv or type(rechecked) is not HostObservation:
            return self._blocked("pre_dispatch_recheck_failed",first.role)
        key=lambda v:(v.role,v.instance_id,v.location_path,v.bus_id,v.vid_pid,v.host_epoch,
                      v.claim_generation,v.pnp_generation,v.owner_key,v.target_instance_id,
                      v.target_location_path,v.target_parent_fingerprint)
        if (key(observed)!=key(rechecked) or rechecked.sequence<=observed.sequence
                or rechecked.observed_mono_ms<observed.observed_mono_ms):
            return self._blocked("pre_dispatch_identity_changed",first.role)
        role=first.role
        episode=self._episodes.get(role)
        if episode is None or episode.phase=="handoff":
            episode=_Episode(lease.incident_id,lease.owner_key,lease.host_epoch,
                             target_fingerprint=lease.target_fingerprint)
            self._episodes[role]=episode
        # Reserve one attempt BEFORE invoking the command. A real service must
        # durably journal this exact transition atomically before doing I/O.
        episode.attempts+=1; episode.nonces.add(lease.nonce)
        episode.last_sequence=rechecked.sequence
        episode.phase="dispatch_pending"
        episode.old_owner_generation=lease.generation
        episode.old_pnp_generation=rechecked.pnp_generation
        episode.old_guest_generation=lease.old_guest_generation
        self._inflight=role
        try:
            result=executor.restart(again.argv,timeout_s=15,shell=False)
        except Exception:
            result="unknown"
        finally:
            self._inflight=None
        if result=="completed":
            episode.phase="waiting_reenumeration"
            episode.due_mono_ms=now+WAIT_MS
            return Plan(episode.phase,"simulated_command_completed_not_ready",role)
        if result=="definite_failure":
            episode.phase="cooldown"
            episode.due_mono_ms=now+COOLDOWN_MS*episode.attempts
            return Plan(episode.phase,"simulated_command_failed",role)
        episode.phase="quarantine"
        return Plan(episode.phase,"simulated_result_unknown_no_retry",role)

    def check_wait(self, role, now):
        if role not in ROLES:
            return self.status(None,now)
        episode=self._episodes.get(role)
        if episode and episode.phase=="waiting_reenumeration" and integer(now) and now>=episode.due_mono_ms:
            episode.phase="quarantine"
        return self.status(role,now)

    def complete_rebind(self, receipt: RebindReceipt, now):
        if type(receipt) is not RebindReceipt or receipt.role not in ROLES:
            return self._blocked("rebind_receipt_unavailable",None)
        role=receipt.role; episode=self._episodes.get(role)
        if not episode or episode.phase not in ("waiting_reenumeration","quarantine","cooldown"):
            return self._blocked("no_current_recovery",role)
        if ((receipt.incident_id,receipt.owner_key,receipt.host_epoch,receipt.target_fingerprint) !=
              (episode.incident_id,episode.owner_key,episode.host_epoch,episode.target_fingerprint)
            or not recent(now,receipt.observed_mono_ms,OBSERVATION_MAX_MS)
            or not recent(now,receipt.onhook_mono_ms,HOOK_MAX_MS)
            or not integer(receipt.new_owner_generation,episode.old_owner_generation+1)
            or not token(receipt.host_pnp_generation) or receipt.host_pnp_generation==episode.old_pnp_generation
            or not token(receipt.new_guest_generation) or receipt.new_guest_generation==episode.old_guest_generation
            or receipt.exact_host_identity is not True or receipt.verified_guest_endpoint is not True
            or receipt.all_required_ready is not True or receipt.verified_onhook is not True
            or receipt.active_visit is not False or receipt.urgent is not False
            or receipt.old_owner_released is not True or receipt.fresh_dark_host_write is not True
            or receipt.dark_writer_verified_current is not True):
            return self._blocked("new_guest_dark_or_visit_proof_missing",role)
        episode.phase="handoff"
        episode.old_owner_generation=receipt.new_owner_generation
        return Plan("await_guest_rebind","handoff_to_clinical_admission_only",role)

    def status(self,role,now):
        episode=self._episodes.get(role) if role in ROLES else None
        if episode is None:
            return {"role":role if role in ROLES else None,"phase":"observe","attempts":0,
                    "retry_in_ms":0,"live_execution":False,"ready":False}
        delay=max(0,episode.due_mono_ms-now) if integer(now) and episode.phase=="cooldown" else 0
        return {"role":role,"phase":episode.phase,"attempts":episode.attempts,
                "retry_in_ms":delay,"live_execution":False,"ready":False}
