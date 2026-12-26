"""Local sole-owner retirement for the dedicated bench's present CDC fault.

No PnP/USBIP operation is executed here. A host reservation is durable before
reply; even a guest restart cannot reopen/attach the lighting role while an
external native detach outcome is uncertain. Only after a verified completion
from the authenticated host and actual local role absence can normal attach run.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import stat
import time

NONCE = re.compile(r"[0-9a-f]{32}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
VIDPID = re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}\Z")
IDENTITY = {"schema", "incident_id", "incarnation_sha256", "failure_generation", "reservation_id"}

def marker_path():
    return Path(__file__).resolve().parents[2]/"runtime"/"lighting-role-host-reservation.json"

def marker_present():
    try:
        marker_path().lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True  # unknown is not absent

def identity_valid(data):
    return (type(data) is dict and set(data)==IDENTITY and type(data.get("schema")) is int
            and data["schema"]==1 and type(data["failure_generation"]) is int and data["failure_generation"]>0
            and type(data["incident_id"]) is str and NONCE.fullmatch(data["incident_id"]) is not None
            and type(data["reservation_id"]) is str and NONCE.fullmatch(data["reservation_id"]) is not None
            and type(data["incarnation_sha256"]) is str and HASH.fullmatch(data["incarnation_sha256"]) is not None)

def incarnation(candidate):
    # Never export native endpoint paths or serial numbers. Same exact guest
    # incarnation throughout one authenticated host transaction only.
    raw=json.dumps([str(candidate.parent),candidate.generation,str(candidate.node)],
                   separators=(",",":"),ensure_ascii=True).encode("ascii")
    return hashlib.sha256(raw).hexdigest()

def initial_timeout(diag):
    failure=diag.get("first_failure") or diag.get("last_failure") or {}
    return (diag.get("backend")=="serial" and diag.get("fault_latched") is True
            and diag.get("initial_dark_pending") is True and diag.get("written_batches")==0
            and failure.get("stage")=="output_batch_write" and failure.get("cause_type")=="TimeoutError")

def terminal_settled(diag):
    recovery=diag.get("dark_recovery") or {}
    return (diag.get("dark_recovery_attempts")==1 and recovery.get("status") in
            {"failed","host_dark_written","superseded_or_timed_out"}
            and type(recovery.get("completed_at_monotonic")) in (int,float)
            and diag.get("pending_batches")==0 and diag.get("in_flight") is False)

class LightingRoleRecovery:
    def __init__(self,enabled,*,path=None,clock=time.monotonic):
        self.enabled=bool(enabled); self.path=path or marker_path();self.clock=clock
        from .clinical_usb import DEFAULT_LIGHTING_ID
        self.role_id=os.getenv("MISHKA_CLINICAL_LIGHTING_ID",DEFAULT_LIGHTING_ID).lower()
        self.candidate=None;self.failures=0;self.last_failed_owner=None
        # Unreserved hold can expire and re-hold the very SAME already
        # retired failed writer. Preserve its incident (not its expired lease).
        self._retired_failure_identity=None
        self.incident=None;self.digest=None;self.generation=0;self.reservation=None
        self.phase="idle";self.until=0.;self.store_error=False
        try:
            record=self._read()
        except FileNotFoundError:
            return
        except Exception:
            self.store_error=True;self.phase="reservation_unverified";return
        self.incident=record["incident_id"];self.digest=record["incarnation_sha256"]
        self.generation=record["failure_generation"];self.reservation=record["reservation_id"]
        self.phase="held_reserved" if record["status"]=="reserved" else "waiting_reattach"

    def _read(self):
        fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or st.st_nlink!=1:
                raise ValueError("untrusted_role_reservation")
            raw=f.read(4097)
        data=json.loads(raw)
        if (len(raw)>4096 or type(data) is not dict or set(data)!=IDENTITY|{"status","role_id"}
                or data["status"] not in {"reserved","detached_verified"}
                or type(data["role_id"]) is not str or VIDPID.fullmatch(data["role_id"]) is None
                or data["role_id"]!=self.role_id
                or not identity_valid({k:data[k] for k in IDENTITY})
                or raw!=self._encode(data)):
            raise ValueError("invalid_role_reservation")
        return data

    @staticmethod
    def _encode(data):
        return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")

    def _sync_parent(self):
        fd=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)

    def _write(self,data,replace=False):
        parent=self.path.parent
        info=parent.stat(follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o022:
            raise ValueError("untrusted_role_reservation_parent")
        dest=self.path.with_name(self.path.name+"."+secrets.token_hex(8)+".tmp") if replace else self.path
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write(self._encode(data));f.flush();os.fsync(f.fileno())
        if replace:os.replace(dest,self.path)
        self._sync_parent()
        if self._read()!=data:raise ValueError("role_reservation_readback")

    def identity(self):
        return {"schema":1,"incident_id":self.incident,"incarnation_sha256":self.digest,
                "failure_generation":self.generation,"reservation_id":self.reservation}

    def note_failure(self,candidate,owner,generation,diag):
        if not self.enabled or self.phase!="idle" or candidate is None or not initial_timeout(diag) or not terminal_settled(diag):
            return False
        if candidate!=self.candidate:
            self.candidate=candidate;self.failures=0;self.last_failed_owner=None
            self._retired_failure_identity=None
        if self.last_failed_owner is not owner:
            self.last_failed_owner=owner;self.failures+=1;self.generation=generation
            self._retired_failure_identity=None
        return self.failures>=3

    def hold_released(self,candidate):
        if self.phase!="idle" or candidate!=self.candidate or self.failures<3 or VIDPID.fullmatch(self.role_id) is None:return False
        digest=incarnation(candidate)
        previous=self._retired_failure_identity
        if (previous is not None and previous[0]==candidate
                and previous[1] is self.last_failed_owner and previous[2]==self.generation
                and previous[4]==digest):
            self.incident=previous[3]
        else:
            self.incident=secrets.token_hex(16)
        self.digest=digest;self.reservation=None
        self._retired_failure_identity=(candidate,self.last_failed_owner,self.generation,self.incident,digest)
        self.phase="retired_wait_host_detach";self.until=self.clock()+min(300,30*2**min(4,self.failures-3))
        return True

    def blocked(self,candidate=None,*,actual_absent=False):
        if actual_absent or (candidate is not None and candidate != self.candidate):
            self._retired_failure_identity=None
        if self.phase=="waiting_reattach" and actual_absent:
            try:
                record=self._read()
                if record!={**self.identity(),"status":"detached_verified","role_id":self.role_id}:raise ValueError
                self.path.unlink();self._sync_parent()
            except Exception:
                self.phase="reservation_unverified";self.store_error=True;return True
            self.phase="idle";self.incident=self.digest=self.reservation=None
            self.candidate=None;self.failures=0;self.last_failed_owner=None
            self._retired_failure_identity=None
        elif self.phase=="retired_wait_host_detach" and (self.clock()>=self.until
                or (candidate is not None and candidate!=self.candidate)):
            self.phase="idle";self.incident=self.digest=self.reservation=None
        return self.phase!="idle"

    def recovered(self):
        if self.phase=="idle":
            self.candidate=None;self.failures=0;self.last_failed_owner=None
            self._retired_failure_identity=None

    def reserve(self,body):
        if not identity_valid(body) or self.phase!="retired_wait_host_detach" or self.clock()>=self.until:return False
        if body!={**self.identity(),"reservation_id":body["reservation_id"]}:return False
        try:self._write({**body,"status":"reserved","role_id":self.role_id})
        except Exception:
            self.phase="reservation_unverified";self.store_error=True;return False
        self.reservation=body["reservation_id"];self.phase="held_reserved"
        self._retired_failure_identity=None
        return True

    def complete(self,body):
        if (self.phase!="held_reserved" or type(body) is not dict or body!={**self.identity(),"outcome":"detached_verified"}
                or not identity_valid({k:body[k] for k in IDENTITY})):return False
        try:
            if self._read()!={**self.identity(),"status":"reserved","role_id":self.role_id}:raise ValueError
            self._write({**self.identity(),"status":"detached_verified","role_id":self.role_id},replace=True)
        except Exception:
            self.phase="reservation_unverified";self.store_error=True;return False
        self.phase="waiting_reattach";return True
