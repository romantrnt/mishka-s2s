"""Optional guest-side maintenance gate. No host authority is minted here.

The independently enrolled Windows guardian owns attachment and permits. A
signed guest permit is NOT an upstream reset lease or firmware dark proof.
No file/secret is required in the existing disabled A deployment. In required
mode untrusted/unavailable evidence closes the gate; nothing auto-enables it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time

MAX_RECEIPT_BYTES = 4096
MAX_TTL_MS = 5000
MAX_CLOCK_STEP_MS = 1000
_PHASES = frozenset(("closed", "rebind-dark", "open"))
_FIELDS = frozenset(("v","host_epoch","incident_id","generation","seq","branch_fingerprint",
                    "guest_nonce","issued_unix_ms","expires_unix_ms","phase"))
_ID = re.compile(r"[a-zA-Z0-9_.:-]{1,96}")
_HASH = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")


def guardian_required() -> bool:
    # A typo in an explicitly requested configuration must not silently
    # disable its interlock. Absent (or explicitly disabled) preserves A.
    configured = any(os.getenv(name,"").strip() for name in (
        "MISHKA_GUARDIAN_PERMIT_FILE","MISHKA_GUARDIAN_KEY_FILE","MISHKA_GUARDIAN_BRANCH_SHA256"))
    return configured or os.getenv("MISHKA_GUARDIAN_REQUIRED", "").strip().lower() not in ("", "0", "false", "no")


def canonical_payload(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate receipt key")
        out[key] = value
    return out


def _integer(value):
    return type(value) is int and 0 <= value < 2**63


def _read_regular(path, *, max_bytes, private=False):
    # A symlink, FIFO or device is never a trusted permit/key file.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > max_bytes
                or (private and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
            raise ValueError("untrusted receipt file")
        data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("oversized receipt file")
        return data


class GuestGuardian:
    """Bounded cache verified by a single read-only refresh owner.

    Native callbacks/writer guards only touch this in-memory lock and a local
    monotonic deadline; they never perform file I/O or call Windows. A closed
    or invalidated generation cannot become live via renewal. Host epoch and
    guest nonce bind permits across reboot/process replacement.
    """

    def __init__(self, *, branch_fingerprint, key, permit_path=None, guest_nonce=None,
                 wall_ms=lambda: int(time.time()*1000), mono=time.monotonic):
        self.branch = branch_fingerprint
        self._secret = key if type(key) is bytes and len(key)==32 else None
        self.permit_path = permit_path
        self.guest_nonce = guest_nonce if guest_nonce is not None else secrets.token_hex(16)
        self._wall_ms, self._mono = wall_ms, mono
        self._lock = threading.Lock()
        self._host_epoch = None
        self._retired_epochs = set()
        self._generation = 0
        self._seq = 0
        self._last_fingerprint = None
        self._last_phase = "closed"
        self._last_incident = None
        self._need_closed = True
        self._permit_key = None
        self._local_open_key = None
        self._deadline = 0.
        self._expiry_wall_ms = 0
        self._issued_wall_ms = 0
        self._clock_sample = None
        self._reason = "permit_unavailable"

    @classmethod
    def from_env(cls):
        if not guardian_required():
            return None
        permit = os.getenv("MISHKA_GUARDIAN_PERMIT_FILE", "")
        secret = os.getenv("MISHKA_GUARDIAN_KEY_FILE", "")
        branch = os.getenv("MISHKA_GUARDIAN_BRANCH_SHA256", "")
        key = None
        try:
            if not (permit and Path(permit).is_absolute()
                    and secret and Path(secret).is_absolute()
                    and _HASH.fullmatch(branch)):
                raise ValueError("guardian enrollment missing")
            key = _read_regular(secret, max_bytes=32, private=True)
        except (OSError, ValueError):
            pass
        return cls(branch_fingerprint=branch, key=key, permit_path=permit)

    def _fence_locked(self, reason):
        self._permit_key = self._local_open_key = None
        self._deadline = 0.
        self._expiry_wall_ms = self._issued_wall_ms = 0
        self._need_closed = True
        self._reason = reason

    def _fence(self, reason):
        with self._lock:
            self._fence_locked(reason)
        return False

    def _fresh_locked(self):
        if self._permit_key is not None:
            now,wall=self._mono(),self._wall_ms()
            if now>=self._deadline or not self._issued_wall_ms<=wall<self._expiry_wall_ms:
                self._fence_locked("permit_expired")
            elif self._clock_sample is not None:
                last_wall,last_mono=self._clock_sample
                if now<last_mono or abs((wall-last_wall)-(now-last_mono)*1000)>MAX_CLOCK_STEP_MS:
                    self._fence_locked("clock_discontinuity")
        return self._permit_key is not None

    def revoke_local(self):
        return self._fence("local_owner_retired")

    def refresh(self):
        if self._secret is None or not self.permit_path:
            return self._fence("enrollment_unavailable")
        try:
            raw = _read_regular(self.permit_path, max_bytes=MAX_RECEIPT_BYTES)
        except (OSError, ValueError):
            return self._fence("permit_unavailable")
        return self.ingest(raw)

    def ingest(self, raw):
        if self._secret is None or type(raw) is not bytes or len(raw)>MAX_RECEIPT_BYTES:
            return self._fence("invalid_permit")
        try:
            envelope = json.loads(raw, object_pairs_hook=_pairs)
            if type(envelope) is not dict or set(envelope)!={"payload","mac"}:
                raise ValueError
            p, mac = envelope["payload"], envelope["mac"]
            if type(p) is not dict or set(p)!=_FIELDS or type(mac) is not str or not _HASH.fullmatch(mac):
                raise ValueError
            payload = canonical_payload(p)
            expected = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, mac):
                raise ValueError
            if (type(p["v"]) is not int or p["v"]!=1 or p["phase"] not in _PHASES
                    or not all(type(p[k]) is str and _ID.fullmatch(p[k]) for k in ("host_epoch","incident_id"))
                    or not all(_integer(p[k]) and p[k]>0 for k in ("generation","seq","issued_unix_ms","expires_unix_ms"))
                    or type(p["branch_fingerprint"]) is not str or not _HASH.fullmatch(p["branch_fingerprint"])
                    or p["branch_fingerprint"]!=self.branch
                    or type(p["guest_nonce"]) is not str or not _NONCE.fullmatch(p["guest_nonce"])
                    or p["guest_nonce"]!=self.guest_nonce):
                raise ValueError
        except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):
            return self._fence("invalid_permit")
        wall, now = self._wall_ms(), self._mono()
        ttl = p["expires_unix_ms"]-p["issued_unix_ms"]
        if not (0 < ttl <= MAX_TTL_MS and p["issued_unix_ms"] <= wall < p["expires_unix_ms"]):
            return self._fence("permit_expired")
        fingerprint = hashlib.sha256(payload).digest()
        key = (p["host_epoch"],p["incident_id"],p["generation"],self.branch,self.guest_nonce)
        with self._lock:
            self._fresh_locked()
            if self._clock_sample is not None:
                last_wall,last_mono = self._clock_sample
                if abs((wall-last_wall)-(now-last_mono)*1000)>MAX_CLOCK_STEP_MS:
                    self._clock_sample=(wall,now)
                    self._fence_locked("clock_discontinuity")
                    return False
            self._clock_sample=(wall,now)
            if p["host_epoch"] != self._host_epoch:
                if (p["phase"]!="closed" or p["host_epoch"] in self._retired_epochs
                        or len(self._retired_epochs)>=16):
                    self._fence_locked("host_epoch_unproven")
                    return False
                if self._host_epoch is not None:
                    self._retired_epochs.add(self._host_epoch)
                self._host_epoch=p["host_epoch"]
                self._generation=self._seq=0
                self._last_phase="closed"
                self._last_incident=None
                self._last_fingerprint=None
                self._fence_locked("maintenance_closed")
            if p["seq"]==self._seq and fingerprint==self._last_fingerprint:
                # A cached copy never extends its original monotonic deadline.
                return self._fresh_locked()
            if (p["seq"] <= self._seq or p["generation"] < self._generation
                    or (p["generation"]==self._generation and p["incident_id"]!=self._last_incident)):
                self._fence_locked("stale_permit")
                return False
            phase=p["phase"]
            new=p["generation"]>self._generation
            if phase == "closed":
                self._fence_locked("maintenance_closed")
                self._need_closed=False
            elif new:
                if self._need_closed or self._last_phase!="closed" or phase!="rebind-dark":
                    self._fence_locked("rebind_generation_unproven")
                    return False
                self._permit_key=key
                self._local_open_key=None
                self._reason="rebind_dark_only"
            elif (self._need_closed or self._permit_key!=key
                    or self._last_phase not in ("rebind-dark","open")
                    or (self._last_phase=="open" and phase!="open")):
                self._fence_locked("revoked_generation")
                return False
            else:
                self._reason="local_readiness_pending" if phase=="open" and self._local_open_key!=key else (
                    "open" if phase=="open" else "rebind_dark_only")
            self._generation,self._seq=p["generation"],p["seq"]
            self._last_incident,self._last_phase=p["incident_id"],phase
            self._last_fingerprint=fingerprint
            if phase!="closed":
                self._deadline=now+(p["expires_unix_ms"]-wall)/1000.
                self._issued_wall_ms,self._expiry_wall_ms=p["issued_unix_ms"],p["expires_unix_ms"]
            return self._fresh_locked()

    def owner_key(self):
        with self._lock:
            return self._permit_key if self._fresh_locked() else None

    def permits_wire(self, key, *, dark):
        with self._lock:
            return bool(key is not None and self._fresh_locked() and key==self._permit_key
                        and (dark is True or (self._last_phase=="open"
                                              and self._local_open_key==key)))

    def permit_open(self, key):
        return self.permits_wire(key, dark=False)

    def confirm_local_open(self, key):
        """Private stand-only transition after actual new owner/hook/dark checks."""
        with self._lock:
            if key is None or not self._fresh_locked() or key!=self._permit_key or self._last_phase!="open":
                return False
            self._local_open_key=key
            self._reason="open"
            return True

    def snapshot(self):
        with self._lock:
            active=self._fresh_locked()
            return {"required":True,"phase":self._last_phase if active else "closed",
                    "reason":self._reason,"generation":self._generation,"seq":self._seq,
                    "guest_nonce":self.guest_nonce,
                    "open":bool(active and self._last_phase=="open" and self._local_open_key==self._permit_key)}
