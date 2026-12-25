"""Private upstream Code43 enumeration actuator, NOT a recovery dispatcher.

No CLI, no auto-enable, no WSL/USBIP attach/reset, no port/controller restart,
no live enrollment or authority issuer. The existing independent host guardian
must provide a signed, freshly rechecked durable fence. Current bench evidence
alone is not authority for unattended use.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time
import threading
from typing import Callable

ACTION="native_upstream_reenumerate"
ROLES=("hid","audio","lighting","rfid")
REQUIRED=("hid","audio","lighting")
KEY_RE=re.compile(r"[a-f0-9]{64}")
OPAQUE_RE=re.compile(r"[a-f0-9]{32}")
VID_RE=re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}")
ROOT_RE=re.compile(r"PCIROOT\([0-9A-F]+\)(?:#PCI\([0-9A-F]+\))+#USBROOT\([0-9A-F]+\)")
LOCATION_RE=re.compile(r"PCIROOT\([0-9A-F]+\)(?:#PCI\([0-9A-F]+\))+#USBROOT\([0-9A-F]+\)(?:#USB\([0-9A-F]+\))+")
UNKNOWN_RE=re.compile(r"USB\\(?:VID_0000&PID_[0-9A-F]{4}|DEVICE_DESCRIPTOR_FAILURE|UNKNOWN)\\[A-Z0-9&_.#-]{1,160}")
PORT_RE=re.compile(r"Port_#[0-9]{4}\.Hub_#[0-9]{4}")
MAX_LEASE_MS=5_000
MAX_HOOK_MS=2_000
MAX_OBS_MS=3_000
COOLDOWN_MS=300_000
WINDOW_MS=86_400_000
MAX_ATTEMPTS=2
MAX_ROWS=128
MAX_DURABLE_ROWS=4096  # v2 preserves every nonce/attempt; fail closed at capacity
MAX_BOOT_EPOCHS=512
MAX_JSON=65_536


def sha(raw:bytes):return hashlib.sha256(raw).hexdigest()
def digest(s):return type(s) is str and bool(KEY_RE.fullmatch(s))
def opaque(s):return type(s) is str and bool(OPAQUE_RE.fullmatch(s))
def integer(n,lo=0,hi=(1<<53)-1):return type(n) is int and lo<=n<=hi
def exact(value,want):return type(value) is type(want) and value==want
def mono_ms():return time.monotonic_ns()//1_000_000
def wall_ms():return time.time_ns()//1_000_000

def canonical(x):
    return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")

def unique_json(raw):
    def pairs(xs):
        result={}
        for k,v in xs:
            if k in result:raise ValueError("duplicate_field")
            result[k]=v
        return result
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError("nonfinite")))

@dataclass(frozen=True)
class RoleSpec:
    role:str
    vid_pid:str
    instance_hash:str|None
    location_path:str|None

    def valid(self,hub_path):
        if self.role not in ROLES or not isinstance(self.vid_pid,str) or not VID_RE.fullmatch(self.vid_pid):return False
        if self.role=="rfid":return self.instance_hash is None and self.location_path is None
        return (digest(self.instance_hash) and isinstance(self.location_path,str)
                and LOCATION_RE.fullmatch(self.location_path) is not None
                and self.location_path.startswith(hub_path+"#USB(")
                and self.location_path.count("#USB(")==hub_path.count("#USB(")+1)

@dataclass(frozen=True)
class Enrollment:
    """All physical identifiers are private enrollment data, never public status."""
    target_hash:str
    parent_hash:str
    container_hash:str
    old_hub_hash:str
    root_path:str
    hub_path:str
    location_info:str
    port_address:int
    roles:tuple[RoleSpec,...]
    windows_owner_hash:str
    authority_key_sha256:str|None=None
    adapter_enabled:bool=False
    independent_isolation_enrolled:bool=False
    usbipd_executable_sha256:str|None=None
    pnputil_executable_sha256:str|None=None

    def valid(self):
        if not (all(digest(x) for x in (self.target_hash,self.parent_hash,self.container_hash,self.old_hub_hash,self.windows_owner_hash))
            and len({self.target_hash,self.parent_hash,self.old_hub_hash})==3 and
            isinstance(self.root_path,str) and ROOT_RE.fullmatch(self.root_path)
            and isinstance(self.hub_path,str) and self.hub_path==self.root_path+f"#USB({self.port_address:X})"
            and isinstance(self.location_info,str) and PORT_RE.fullmatch(self.location_info)
            and integer(self.port_address,1,127) and int(self.location_info[6:10])==self.port_address
            and isinstance(self.roles,tuple) and len(self.roles)==4
            and all(isinstance(s,RoleSpec) and s.valid(self.hub_path) for s in self.roles)
            and {s.role for s in self.roles}==set(ROLES)
            and len({s.vid_pid for s in self.roles})==4
            and len({s.instance_hash for s in self.roles if s.role in REQUIRED})==3
            and len({s.location_path for s in self.roles if s.role in REQUIRED})==3
            and type(self.adapter_enabled) is bool and type(self.independent_isolation_enrolled) is bool
            and (self.authority_key_sha256 is None or digest(self.authority_key_sha256))):
            return False
        return not self.adapter_enabled or (digest(self.authority_key_sha256)
            and digest(self.usbipd_executable_sha256) and digest(self.pnputil_executable_sha256)
            and self.independent_isolation_enrolled is True)

    def fingerprint(self):
        # Include the exact authorization enrollment and policy capability.
        if not self.valid():raise ValueError("invalid_enrollment")
        return sha(canonical(asdict(self)))

@dataclass(frozen=True)
class Observation:
    started_ms:int
    sampled_ms:int
    facts:dict=field(repr=False)

    def fresh(self,now):
        return integer(self.started_ms) and integer(self.sampled_ms,self.started_ms) and 0<=now-self.sampled_ms<=MAX_OBS_MS and self.sampled_ms-self.started_ms<=MAX_OBS_MS

def _roles(f):
    r=f.get("roles")
    if type(r) is not list or len(r)!=4 or any(type(x) is not dict for x in r):return None
    if {x.get("role") for x in r}!=set(ROLES):return None
    return {x["role"]:x for x in r}

def eligible(e:Enrollment,o:Observation,now):
    if not e.valid() or not isinstance(o,Observation) or not o.fresh(now) or type(o.facts) is not dict:return False
    f=o.facts;rows=_roles(f)
    if rows is None:return False
    if not all(exact(f.get(k),v) for k,v in {"count":1,"old_hub_present_count":0,"target_owned_or_shared_count":0}.items()):return False
    if not integer(f.get("target_bus_count"),0,1):return False
    if any(any(not exact(x.get(k),0) for k in ("bus_count","attached_count","shared_count","present_count")) for x in rows.values()):return False
    d=f.get("target")
    if type(d) is not dict:return False
    raw=d.get("id")
    if type(raw) is not str or UNKNOWN_RE.fullmatch(raw.upper()) is None or sha(raw.upper().encode("ascii"))!=e.target_hash:return False
    expected={"instance_hash":e.target_hash,"parent_hash":e.parent_hash,"container_hash":e.container_hash,
        "class":"USB","status":"Error","problem":43,"problem_status":0,"address":e.port_address,
        "port":e.location_info,"parent_count":1,"parent_problem":0,"parent_path_exact":True,
        "parent_children_known":True,"target_is_parent_child":True,"other_same_port_count":0,"present_child_count":0,"target_children_known":True}
    return all(exact(d.get(k),v) for k,v in expected.items())

def enumerated(e:Enrollment,o:Observation,now):
    """Native enumeration only: exact old hub and verified detached child identities."""
    if not e.valid() or not isinstance(o,Observation) or not o.fresh(now):return False
    f=o.facts;rows=_roles(f)
    if rows is None:return False
    if not all(exact(f.get(k),v) for k,v in {"count":0,"old_hub_present_count":1,
        "target_bus_count":0,"target_owned_or_shared_count":0,"old_hub_scope_ok":True,
        "old_hub_exact_present_children":True}.items()):return False
    for role in REQUIRED:
        row=rows[role]
        if not all(exact(row.get(k),v) for k,v in {"bus_count":1,"attached_count":0,
            "original_present_count":1,"original_hash_exact":True,"original_path_exact":True,
            "original_parent_exact":True,"original_problem_ok":True,"exact_direct_child":True}.items()):return False
    return all(exact(rows["rfid"].get(k),0) for k in ("bus_count","attached_count","present_count"))

# Exact field contract agreed with Frontend; the independent verifier is owned
# by host_orchestration, not duplicated or minted by this actuator.
LEASE_FIELDS=frozenset(("action target_fingerprint host_epoch incident_id generation owner_key nonce issued_mono_ms "
    "expires_mono_ms onhook_mono_ms dark_mono_ms observed_seq fence_fingerprint maintenance_held durable_ack "
    "attach_closed admission_closed egress_closed old_outputs_revoked cleanup_complete inflight_drained "
    "no_foreign_consumer active_visit urgent verified_onhook verified_dark physical_isolation_attested "
    "attach_dispatch_exclusive fence_readback output_behavior_qualified guest_cleanup_known prior_active_urgent_clear "
    "resolved_protected_epoch resolved_protected_seq").split())

def validated_lease(e,envelope,key,verify_host_lease,now):
    if not e.adapter_enabled or not digest(e.authority_key_sha256) or type(key) is not bytes or len(key)!=32 or not hmac.compare_digest(sha(key),e.authority_key_sha256):return None
    try:
        lease=verify_host_lease(envelope,key)
        if lease is None:return None
        x=asdict(lease)
        if set(x)!=LEASE_FIELDS:return None
        if not (x["action"]==ACTION and hmac.compare_digest(x["target_fingerprint"],e.fingerprint())
            and opaque(x["host_epoch"]) and opaque(x["nonce"]) and digest(x["owner_key"]) and digest(x["fence_fingerprint"])
            and integer(x["incident_id"],1) and integer(x["generation"],1) and integer(x["observed_seq"],1)
            and integer(x["issued_mono_ms"]) and integer(x["expires_mono_ms"])
            and 0<=now-x["issued_mono_ms"]<=MAX_LEASE_MS and now<=x["expires_mono_ms"]
            and 0<x["expires_mono_ms"]-x["issued_mono_ms"]<=MAX_LEASE_MS):
            return None
        # Native enumeration quarantine is not rebind/admission. All physical
        # endpoints are separately required absent by eligible(). A missing
        # guest hook/dark/visit is not fabricated as a positive receipt.
        if not e.independent_isolation_enrolled or not all(x[k] is True for k in (
            "maintenance_held","durable_ack","attach_closed","admission_closed","egress_closed",
            "old_outputs_revoked","inflight_drained","no_foreign_consumer","physical_isolation_attested",
            "attach_dispatch_exclusive","fence_readback","output_behavior_qualified","prior_active_urgent_clear")):return None
        # Known active/urgent always denies. Unknown current only in this fully
        # qualified native quarantine, with durable clear prior visit/urgent.
        if any(x[k] is not False and x[k] is not None for k in ("active_visit","urgent")):return None
        ep,seq=x["resolved_protected_epoch"],x["resolved_protected_seq"]
        if not ((ep is None and exact(seq,0)) or (opaque(ep) and integer(seq,1))):return None
        if type(x["guest_cleanup_known"]) is not bool or type(x["cleanup_complete"]) is not bool:return None
        if x["guest_cleanup_known"] is not x["cleanup_complete"]:return None
        # Missing guest cleanup is NOT represented as complete; known failed
        # cleanup (known true/complete false) likewise denies.
        if not all(type(x[k]) is bool for k in ("verified_onhook","verified_dark")):return None
        for claim,stamp in (("verified_onhook","onhook_mono_ms"),("verified_dark","dark_mono_ms")):
            if x[claim]:
                if not integer(x[stamp]) or not 0<=now-x[stamp]<=MAX_HOOK_MS:return None
            elif x[stamp] is not None:return None
        return x
    except (TypeError,ValueError,AttributeError,KeyError,RecursionError):return None

def same_authorization(a,b):
    if a is None or b is None:return False
    keys=("action","target_fingerprint","host_epoch","incident_id","generation","owner_key","nonce","fence_fingerprint",
          "resolved_protected_epoch","resolved_protected_seq")
    return all(a[k]==b[k] for k in keys) and b["observed_seq"]>a["observed_seq"] and b["issued_mono_ms"]>=a["issued_mono_ms"]

def guardian_state_matches(s,l,now):
    """Match actual independently persisted shared host_orchestration final_preflight.

    Caller must independently verify the full shared journal via its valid_state
    and obtain a fresh private durable readback. This is not a lease issuer.
    """
    if type(s) is not dict or s.get("epoch")!=l["host_epoch"] or s.get("sample_seq")!=l["observed_seq"]:return False
    if (s.get("protected_epoch"),s.get("protected_seq"))!=(l["resolved_protected_epoch"],l["resolved_protected_seq"]):return False
    inc=s.get("incident")
    if type(inc) is not dict or inc.get("ordinal")!=l["incident_id"] or inc.get("final_authorized_seq")!=l["observed_seq"] or inc.get("reconcile") is not False:return False
    pending=inc.get("pending");f=inc.get("fence")
    if type(pending) is not dict or f!={"fingerprint":l["fence_fingerprint"],"generation":l["generation"],"owner_key":l["owner_key"]}:return False
    keys=("action","target_fingerprint","host_epoch","incident_id","generation","owner_key","nonce","fence_fingerprint")
    return (all(pending.get(k)==l[k] for k in keys)
        and integer(pending.get("observed_seq"),1,l["observed_seq"]-1)
        and integer(pending.get("expires_mono_ms"),now+1) and integer(s.get("mono"),1,now)
        and now-s["mono"]<=MAX_LEASE_MS
        and inc.get("last_outcome")=="reserved")


# Private ledger is deliberately preprovisioned. Runtime never creates or
# resets it after a missing/corrupt state. SQLite durable reservation commits
# before any native command; future unknown outcomes never replay.
SCHEMA="""
CREATE TABLE meta (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
 enrollment TEXT NOT NULL, epoch TEXT NOT NULL, highwater INTEGER NOT NULL,
 generation INTEGER NOT NULL, pending INTEGER, mono INTEGER NOT NULL, wall INTEGER NOT NULL);
CREATE TABLE attempts (incident INTEGER PRIMARY KEY, nonce_hash TEXT UNIQUE NOT NULL,
 generation INTEGER NOT NULL, mono INTEGER NOT NULL, wall INTEGER NOT NULL,
 disposition TEXT NOT NULL CHECK(disposition IN ('reserved','dispatching','cancelled','returned','uncertain','enumerated','unverified')),
 exit_code INTEGER);
"""

def safe_path(path,directory):
    p=Path(path)
    if not p.is_absolute():return False
    try:
        for x in (p,*p.parents):
            st=x.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400:return False
        st=p.lstat()
        return stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=2*1024*1024
    except OSError:return False

# Additive v2 metadata preserves original rows and raw outcomes, including
# uncertain/reserved rows reconciled by an independently verified new owner.
BOOT_SCHEMA="""
CREATE TABLE boot_clock (id INTEGER PRIMARY KEY CHECK(id=1), epoch TEXT NOT NULL,
 anchor_mono INTEGER NOT NULL, anchor_wall INTEGER NOT NULL, logical_ms INTEGER NOT NULL);
CREATE TABLE boot_epochs (ordinal INTEGER PRIMARY KEY, epoch TEXT UNIQUE NOT NULL,
 previous_epoch TEXT, sampled_mono INTEGER NOT NULL, sampled_wall INTEGER NOT NULL,
 logical_ms INTEGER NOT NULL, proof_sha TEXT);
CREATE TABLE attempt_clock (incident INTEGER PRIMARY KEY, epoch TEXT NOT NULL, logical_ms INTEGER UNIQUE NOT NULL);
CREATE TABLE boot_reconciliations (incident INTEGER PRIMARY KEY, previous_epoch TEXT NOT NULL,
 new_epoch TEXT NOT NULL, prior_disposition TEXT NOT NULL, proof_sha TEXT NOT NULL);
"""

class Journal:
    FILE="upstream-pnp-ledger.sqlite3"
    def __init__(self,directory,e,guard):
        self.dir=Path(directory);self.path=self.dir/self.FILE;self.e=e;self.guard=guard
    def _guard(self,existing):
        if not safe_path(self.dir,True) or not self.guard(self.dir,True):raise ValueError("private_directory_unverified")
        if existing and (not safe_path(self.path,False) or not self.guard(self.path,False)):raise ValueError("private_ledger_unverified")
    def _connect(self):
        self._guard(True)
        db=sqlite3.connect(self.path.as_uri()+"?mode=rw",uri=True,timeout=0,isolation_level=None)
        try:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("ledger_corrupt")
            self._validate(db)
            return db
        except BaseException:db.close();raise
    def _validate(self,db):
        meta=db.execute("SELECT id,version,enrollment,epoch,highwater,generation,pending,mono,wall FROM meta").fetchall()
        if len(meta)!=1:raise ValueError("ledger_meta_bounds")
        rid,v,en,ep,hi,gen,pending,last,lastwall=meta[0]
        if (rid!=1 or v not in (1,2) or en!=self.e.fingerprint() or not opaque(ep)
                or not all(integer(k) for k in (hi,gen,last,lastwall))
                or (pending is not None and not integer(pending,1))):raise ValueError("ledger_meta_invalid")
        rows=db.execute("SELECT incident,nonce_hash,generation,mono,wall,disposition,exit_code FROM attempts ORDER BY incident").fetchall()
        if len(rows)>(MAX_ROWS+1 if v==1 else MAX_DURABLE_ROWS):raise ValueError("ledger_history_bounds")
        pending_states={"reserved","dispatching","returned","uncertain","unverified"}
        reconciled={};clocks={};boots={};clock=None
        if v==2:
            clock=db.execute("SELECT id,epoch,anchor_mono,anchor_wall,logical_ms FROM boot_clock").fetchall()
            if len(clock)!=1 or clock[0][0:2]!=(1,ep) or not all(integer(x) for x in clock[0][2:]):raise ValueError("boot_clock_invalid")
            clock=clock[0]
            bs=db.execute("SELECT ordinal,epoch,previous_epoch,sampled_mono,sampled_wall,logical_ms,proof_sha FROM boot_epochs ORDER BY ordinal").fetchall()
            if not 1<=len(bs)<=MAX_BOOT_EPOCHS or bs[-1][1]!=ep:raise ValueError("boot_history_invalid")
            prior=None;prior_logical=0;prior_wall=0
            for no,epoch,previous,mo,wa,logical,proof in bs:
                if (no!=len(boots)+1 or not opaque(epoch) or epoch in boots or previous!=prior or not all(integer(x) for x in (mo,wa,logical))
                    or logical<prior_logical or wa<prior_wall or (no==1 and (proof is not None or (mo,wa,logical)!=(0,0,0)))
                    or (no>1 and (not digest(proof) or not mo or not wa))):raise ValueError("boot_history_invalid")
                boots[epoch]=(no,mo,wa,logical,proof);prior=epoch;prior_logical=logical;prior_wall=wa
            if clock[2]<boots[ep][1] or clock[3]<boots[ep][2] or clock[4]<boots[ep][3]:raise ValueError("boot_clock_invalid")
            cs=db.execute("SELECT incident,epoch,logical_ms FROM attempt_clock").fetchall()
            if len(cs)!=len(rows):raise ValueError("attempt_clock_bounds")
            for i,epoch,logical in cs:
                if not integer(i,1) or epoch not in boots or not integer(logical,1,clock[4]) or i in clocks:raise ValueError("attempt_clock_invalid")
                clocks[i]=(epoch,logical)
            rs=db.execute("SELECT incident,previous_epoch,new_epoch,prior_disposition,proof_sha FROM boot_reconciliations").fetchall()
            if len(rs)>len(rows):raise ValueError("reconciliation_bounds")
            for i,old,new,status,proof in rs:
                if (i not in clocks or old not in boots or new not in boots or old!=clocks[i][0] or boots[new][0]<=boots[old][0]
                    or status not in pending_states or not digest(proof) or proof!=boots[new][4] or i in reconciled):raise ValueError("reconciliation_invalid")
                reconciled[i]=status
        prev=(0,0,0,0);prev_logical=0;prev_boot=0;open_ids=[];seen_nonces=set()
        for seq,nonce,g,mo,wa,status,code in rows:
            if (not all(integer(x,1) for x in (seq,g,mo,wa)) or not digest(nonce) or nonce in seen_nonces
               or not (seq>prev[0] and g>prev[1] and wa>prev[3])
               or status not in pending_states|{"cancelled","enumerated"}
               or (status in ("returned","enumerated","unverified") and type(code) is not int)
               or (status in ("reserved","dispatching","uncertain","cancelled") and code is not None)):
                raise ValueError("ledger_history_invalid")
            if v==1:
                if mo<=prev[2]:raise ValueError("ledger_history_invalid")
            else:
                if seq not in clocks:raise ValueError("attempt_clock_missing")
                epoch,logical=clocks[seq];no,start_mono,start_wall,start_logical,_=boots[epoch]
                if (no<prev_boot or logical<=prev_logical or mo<start_mono or wa<start_wall or logical<start_logical
                    or no==prev_boot and mo<=prev[2] or epoch==ep and (mo>clock[2] or wa>clock[3])):raise ValueError("attempt_clock_invalid")
                if seq in reconciled and status!=reconciled[seq]:raise ValueError("reconciliation_changed")
                prev_boot=no;prev_logical=logical
            if status in pending_states and seq not in reconciled:open_ids.append(seq)
            seen_nonces.add(nonce);prev=(seq,g,mo,wa)
        if hi==0:
            if rows or gen or pending is not None or last or lastwall:raise ValueError("ledger_initial_invalid")
        elif not rows or prev!=(hi,gen,last,lastwall) or open_ids!=([pending] if pending is not None else []):raise ValueError("ledger_fence_invalid")
        if v==2 and (set(clocks)!={r[0] for r in rows} or pending is not None and clocks[pending][0]!=ep):raise ValueError("attempt_clock_scope")

    def _init_boot(self,db,epoch,rows):
        # Execute statements individually inside the already held transaction;
        # sqlite executescript would implicitly commit a v1 migration.
        for sql in BOOT_SCHEMA.split(';'):
            if sql.strip():db.execute(sql)
        last=rows[-1] if rows else None
        mono=last[3] if last else 0;wall=last[4] if last else 0
        db.execute("INSERT INTO boot_clock VALUES (1,?,?,?,?)",(epoch,mono,wall,mono))
        db.execute("INSERT INTO boot_epochs VALUES (1,?,NULL,0,0,0,NULL)",(epoch,))
        for i,nonce,g,mo,wa,status,code in rows:db.execute("INSERT INTO attempt_clock VALUES (?,?,?)",(i,epoch,mo))
        db.execute("UPDATE meta SET version=2 WHERE id=1")

    def provision_new(self,epoch):
        """Separate explicit provisioning only; never called by runtime."""
        if not self.e.valid() or not opaque(epoch):raise ValueError("enrollment")
        self._guard(False)
        fd=os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_BINARY",0),0o600);os.close(fd)
        self._guard(True)
        db=sqlite3.connect(self.path,timeout=0)
        try:
            db.execute("PRAGMA synchronous=FULL");db.executescript(SCHEMA)
            db.execute("INSERT INTO meta VALUES (1,1,?,?,0,0,NULL,0,0)",(self.e.fingerprint(),epoch))
            self._init_boot(db,epoch,[]);self._validate(db);db.commit()
        finally:db.close()

    def reserve(self,l,now,wall):
        db=self._connect()
        try:
            db.execute("BEGIN IMMEDIATE");self._validate(db)
            records=db.execute("SELECT version,enrollment,epoch,highwater,generation,pending,mono,wall FROM meta WHERE id=1").fetchall()
            if len(records)!=1:raise ValueError("ledger_missing_meta")
            v,en,epoch,hi,gen,pending,last,lastwall=records[0]
            if v not in (1,2) or en!=self.e.fingerprint() or epoch!=l["host_epoch"]:raise ValueError("ledger_scope_changed")
            if pending is not None:raise ValueError("pending_reconciliation")
            if not all(integer(x) for x in (hi,gen,last,lastwall)) or l["incident_id"]<=hi or l["generation"]<=gen:raise ValueError("incident_or_generation_replay")
            if not integer(now,1) or not integer(wall,1):raise ValueError("clock_changed")
            logical=now
            if v==1:
                if last:
                    if now<last or wall<lastwall or abs((now-last)-(wall-lastwall))>5000:raise ValueError("clock_changed")
                    if now-last<COOLDOWN_MS:raise ValueError("cooldown")
                count=db.execute("SELECT COUNT(*) FROM attempts WHERE mono>?",(now-WINDOW_MS,)).fetchone()[0]
            else:
                _,_,anchor,anchor_wall,logical0=db.execute("SELECT id,epoch,anchor_mono,anchor_wall,logical_ms FROM boot_clock").fetchone()
                if anchor:
                    if now<=anchor or wall<=anchor_wall or abs((now-anchor)-(wall-anchor_wall))>5000:raise ValueError("clock_changed")
                    logical=logical0+(now-anchor)
                else:logical=1
                if not integer(logical,1):raise ValueError("clock_changed")
                prior=db.execute("SELECT MAX(logical_ms) FROM attempt_clock").fetchone()[0]
                if prior is not None and logical-prior<COOLDOWN_MS:raise ValueError("cooldown")
                count=db.execute("SELECT COUNT(*) FROM attempt_clock WHERE logical_ms>?",(logical-WINDOW_MS,)).fetchone()[0]
                if db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]>=MAX_DURABLE_ROWS:raise ValueError("ledger_history_capacity")
            if count>=MAX_ATTEMPTS:raise ValueError("attempt_budget")
            nonce_hash=sha(l["nonce"].encode("ascii"))
            if db.execute("SELECT COUNT(*) FROM attempts WHERE nonce_hash=?",(nonce_hash,)).fetchone()[0]:raise ValueError("nonce_replay")
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,'reserved',NULL)",(l["incident_id"],nonce_hash,l["generation"],now,wall))
            db.execute("UPDATE meta SET highwater=?,generation=?,pending=?,mono=?,wall=? WHERE id=1",(l["incident_id"],l["generation"],l["incident_id"],now,wall))
            if v==2:
                db.execute("INSERT INTO attempt_clock VALUES (?,?,?)",(l["incident_id"],epoch,logical))
                db.execute("UPDATE boot_clock SET anchor_mono=?,anchor_wall=?,logical_ms=? WHERE id=1",(now,wall,logical))
            else:
                # Preserve v1 legacy semantics until authenticated migration.
                db.execute("DELETE FROM attempts WHERE incident NOT IN (SELECT incident FROM attempts ORDER BY incident DESC LIMIT ?) AND mono<=? AND disposition IN ('cancelled','enumerated')",(MAX_ROWS,now-WINDOW_MS))
            self._validate(db);db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:db.execute("ROLLBACK")
            raise
        finally:db.close()

    def adopt_boot(self,first,second,policy,envelope,key,verify_policy,now,wall):
        """Verified new-OS-boot reconciliation, never called by observer loop.

        Preserve every existing attempt/nonce/gen/highwater and zero downtime
        credit to the logical rolling budget. Keep original pending outcome,
        append separately authenticated historical reconciliation if approved.
        This method does not execute a command or grant an actuator lease.
        """
        from . import upstream_boot_reconcile as boot
        db=self._connect()
        try:
            db.execute("BEGIN IMMEDIATE");self._validate(db)
            v,en,old,hi,gen,pending,last,lastwall=db.execute("SELECT version,enrollment,epoch,highwater,generation,pending,mono,wall FROM meta WHERE id=1").fetchone()
            latest=db.execute("SELECT nonce_hash FROM attempts WHERE incident=?",(hi,)).fetchone()
            reset=(en,old,hi,gen,pending,latest[0] if latest else None)
            p=boot.check(self.e,reset,first,second,policy,envelope,key,verify_policy,now,wall)
            if p is None:raise ValueError("new_boot_reconciliation_unproved")
            if v==1:
                rows=db.execute("SELECT incident,nonce_hash,generation,mono,wall,disposition,exit_code FROM attempts ORDER BY incident").fetchall()
                self._init_boot(db,old,rows)
            if db.execute("SELECT COUNT(*) FROM boot_epochs WHERE epoch=?",(p.new_epoch,)).fetchone()[0]:raise ValueError("boot_epoch_replay")
            no=db.execute("SELECT COUNT(*) FROM boot_epochs").fetchone()[0]+1
            if no>MAX_BOOT_EPOCHS:raise ValueError("boot_history_capacity")
            _,_,anchor,oldwall,logical=db.execute("SELECT id,epoch,anchor_mono,anchor_wall,logical_ms FROM boot_clock").fetchone()
            if wall<=max(oldwall,lastwall):raise ValueError("boot_clock_changed")
            proof=boot.sha(asdict(p))
            db.execute("INSERT INTO boot_epochs VALUES (?,?,?,?,?,?,?)",(no,p.new_epoch,old,now,wall,logical,proof))
            if pending is not None:
                status=db.execute("SELECT disposition FROM attempts WHERE incident=?",(pending,)).fetchone()
                if status is None:raise ValueError("pending_reconciliation")
                db.execute("INSERT INTO boot_reconciliations VALUES (?,?,?,?,?)",(pending,old,p.new_epoch,status[0],proof))
            # Never grant additional elapsed time merely because power cycled.
            # `meta.mono/wall` remain the actual last attempt's original times.
            db.execute("UPDATE boot_clock SET epoch=?,anchor_mono=?,anchor_wall=? WHERE id=1",(p.new_epoch,now,wall))
            db.execute("UPDATE meta SET epoch=?,pending=NULL WHERE id=1",(p.new_epoch,))
            self._validate(db);db.execute("COMMIT")
            return True
        except BaseException:
            if db.in_transaction:db.execute("ROLLBACK")
            raise
        finally:db.close()

    def assert_dispatching(self,l):
        db=self._connect()
        try:
            meta=db.execute("SELECT enrollment,epoch,pending FROM meta WHERE id=1").fetchone()
            row=db.execute("SELECT nonce_hash,generation,disposition FROM attempts WHERE incident=?",
                           (l["incident_id"],)).fetchone()
            return (meta==(self.e.fingerprint(),l["host_epoch"],l["incident_id"])
                    and row==(sha(l["nonce"].encode("ascii")),l["generation"],"dispatching"))
        finally:db.close()

    def transition(self,incident,prior,state,exit_code=None,clear=False):
        db=self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            self._validate(db)
            if db.execute("SELECT pending FROM meta WHERE id=1").fetchone()!=(incident,):raise ValueError("reservation_not_current")
            if db.execute("SELECT disposition FROM attempts WHERE incident=?",(incident,)).fetchone()!=(prior,):raise ValueError("reservation_state_changed")
            db.execute("UPDATE attempts SET disposition=?,exit_code=? WHERE incident=?",(state,exit_code,incident))
            if clear:db.execute("UPDATE meta SET pending=NULL WHERE id=1")
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:db.execute("ROLLBACK")
            raise
        finally:db.close()

@dataclass(frozen=True)
class CommandResult:
    attempted:bool
    exit_code:int|None

class Actuator:
    """Owned by existing single host dispatcher, not a second background service."""
    def __init__(self,e,journal,backend,key,verify_host_lease,*,guardian_readback=None,verify_guardian_state=None,
                 mono=mono_ms,wall=wall_ms,sleep=time.sleep):
        self.e=e;self.j=journal;self.backend=backend;self.key=key;self.verify=verify_host_lease
        self.mono=mono;self.wall=wall;self.sleep=sleep
        self.guardian_readback=guardian_readback;self.verify_guardian_state=verify_guardian_state
    def _guardian_final(self,l):
        if self.guardian_readback is None:return not isinstance(self.backend,NativeBackend)
        if not callable(self.guardian_readback) or not callable(self.verify_guardian_state):return False
        state=self.guardian_readback()
        return self.verify_guardian_state(state) is True and guardian_state_matches(state,l,self.mono())
    def _lease(self,envelope):return validated_lease(self.e,envelope,self.key,self.verify,self.mono())
    def attempt_once(self,envelope,refresh_guardian:Callable[[],dict]):
        out={"action":ACTION,"attempted":False,"native_enumeration_restored":False,"ready":False,
             "guest_attested":False,"automatic_attach":False,"phase":"blocked","reason":"unproven"}
        l=self._lease(envelope)
        if l is None:return {**out,"reason":"guardian_unverified_or_disabled"}
        # Production native backend is only permitted with a real private
        # storage guard and exact enrollment. Synthetic tests use mock backend.
        if isinstance(self.backend,NativeBackend) and (not isinstance(self.j.guard,NativePrivateStorage)
                or not callable(self.guardian_readback) or not callable(self.verify_guardian_state)):
            return {**out,"reason":"native_private_storage_or_guardian_unverified"}
        reserved=False
        try:
            a=self.backend.observe(self.e)
            b=self.backend.observe(self.e)
            now=self.mono()
            if not (eligible(self.e,a,now) and eligible(self.e,b,now) and b.started_ms>=a.sampled_ms and b.sampled_ms>a.sampled_ms
                    and a.facts["target"]["id"]==b.facts["target"]["id"]):
                return {**out,"reason":"native_target_unverified"}
            l2=self._lease(envelope)
            if l2!=l:return {**out,"reason":"guardian_expired_before_reserve"}
            self.j.reserve(l,now,self.wall());reserved=True
            # Renew signed current fence after durable reservation. The guardian
            # must actually re-observe its independent safety interlock; a
            # repeated old sample/nonce alone never authorizes the command.
            refreshed_envelope=refresh_guardian()
            renewed=self._lease(refreshed_envelope)
            if not same_authorization(l,renewed) or not eligible(self.e,b,self.mono()) or not self._guardian_final(renewed):
                self.j.transition(l["incident_id"],"reserved","cancelled",clear=True)
                return {**out,"reason":"guardian_or_native_changed_after_reserve"}
            # A second durable commit claims this exact reservation, before
            # any native action. The one-use capability carries actual renewed
            # signed fence evidence and is tied to this backend and journal.
            self.j.transition(l["incident_id"],"reserved","dispatching")
            permit=_DispatchPermit(self.backend,self.j,renewed,refreshed_envelope,self.key,self.verify,self._guardian_final)
            out["attempted"]=None  # spawned outcome not yet known
            try:result=self.backend.restart(self.e,b,permit)
            except Exception:
                self.j.transition(l["incident_id"],"dispatching","uncertain")
                return {**out,"attempted":True,"phase":"escalated","reason":"command_uncertain_no_replay"}
            if not isinstance(result,CommandResult) or type(result.attempted) is not bool:
                self.j.transition(l["incident_id"],"dispatching","uncertain")
                return {**out,"attempted":True,"phase":"escalated","reason":"command_outcome_unrecognized"}
            if not result.attempted:
                self.j.transition(l["incident_id"],"dispatching","cancelled",clear=True)
                return {**out,"attempted":False,"reason":"native_effectuation_denied"}
            out["attempted"]=True
            if type(result.exit_code) is not int:
                self.j.transition(l["incident_id"],"dispatching","uncertain")
                return {**out,"phase":"escalated","reason":"command_uncertain_no_replay"}
            self.j.transition(l["incident_id"],"dispatching","returned",exit_code=result.exit_code)
            # Known command result is *not* recovery. Passive post-readback
            # only; two distinct positive current exact topology samples.
            positive=0;last=0
            for delay in (1,3,5,10):
                self.sleep(delay)
                try:z=self.backend.observe(self.e)
                except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):positive=0;continue
                if enumerated(self.e,z,self.mono()) and z.sampled_ms>last:
                    positive+=1;last=z.sampled_ms
                    if positive>=2:
                        self.j.transition(l["incident_id"],"returned","enumerated",exit_code=result.exit_code,clear=True)
                        return {**out,"phase":"native_enumerated","native_enumeration_restored":True,"reason":"exact_detached_roles_verified"}
                else:positive=0
            self.j.transition(l["incident_id"],"returned","unverified",exit_code=result.exit_code)
            return {**out,"phase":"escalated","reason":"native_rebind_unverified_no_replay"}
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError,sqlite3.Error,subprocess.SubprocessError):
            return {**out,"phase":"escalated" if reserved else "blocked","reason":"durable_or_native_unverified_no_replay"}

@dataclass
class _DispatchPermit:
    backend:object=field(repr=False)
    journal:Journal=field(repr=False)
    lease:dict=field(repr=False)
    envelope:dict=field(repr=False)
    key:bytes=field(repr=False)
    verifier:Callable=field(repr=False)
    guardian_final:Callable=field(repr=False)
    _used:bool=field(default=False,repr=False)
    _lock:object=field(default_factory=threading.Lock,repr=False)
    def consume(self,backend,e,now):
        with self._lock:
            if self._used or self.backend is not backend or self.journal.e!=e:return False
            verified=validated_lease(e,self.envelope,self.key,self.verifier,now)
            if verified!=self.lease or not self.journal.assert_dispatching(self.lease) or not self.guardian_final(self.lease):return False
            self._used=True
            return True

# The only real command path. No CLI and no production authority are shipped.
# Native observations copy the exact supervised bench guard, adding explicit
# missing-field denial and exact post native child identities.
NATIVE_OBSERVE=r"""
$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'
function UpstreamDigest([string]$x){
 if([string]::IsNullOrWhiteSpace($x)){return $null}
 $h=[Security.Cryptography.SHA256]::Create()
 try{return ([BitConverter]::ToString($h.ComputeHash([Text.Encoding]::UTF8.GetBytes($x.ToUpperInvariant())))).Replace('-','').ToLowerInvariant()}finally{$h.Dispose()}
}
$keyNames=@('LocationPaths','LocationInfo','Parent','Children','ProblemCode','ProblemStatus','Address','ContainerId')
function UpstreamProperties([string]$id){
 $out=@{};foreach($p in @(Get-PnpDeviceProperty -InstanceId $id -KeyName @($keyNames|ForEach-Object{'DEVPKEY_Device_'+$_}) -ErrorAction SilentlyContinue)){$out[$p.KeyName.Substring(15)]=$p.Data};return $out
}
function IntOrNull($v){if($null -eq $v){return $null};return [int64]$v}
function Vid([string]$id){
 if($id -match '^USB\\VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})(\\|&|$)'){return ($Matches[1]+':'+$Matches[2]).ToLowerInvariant()}
 return $null
}
$e=$env:MISHKA_UPSTREAM_ENROLLMENT|ConvertFrom-Json
$all=@(Get-PnpDevice -PresentOnly -ErrorAction Stop)
$target=@($all|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq $e.target_hash})
$hub=@($all|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq $e.old_hub_hash})
$stateRaw=(& $env:MISHKA_UPSTREAM_USBIPD state|Out-String)
if($LASTEXITCODE -ne 0){throw 'usbip_state'}
$st=$stateRaw|ConvertFrom-Json
$rows=@();$directIds=@()
$hubOK=$false;$hubChildKnown=$false;$hubChildMatch=$false;$hubChildren=@()
$hubPaths=@();$rootPaths=@()
if($hub.Count -eq 1){
 $hid=[string]$hub[0].InstanceId;$hp=UpstreamProperties $hid
 $rootParent=@($all|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq $e.parent_hash})
 $rp=if($rootParent.Count -eq 1){UpstreamProperties ([string]$rootParent[0].InstanceId)}else{@{}}
 $hubPaths=@($hp.LocationPaths);$rootPaths=@($rp.LocationPaths)
 $hubOK=((UpstreamDigest ([string]$hp.Parent)) -ceq $e.parent_hash -and
  (IntOrNull $hp.Address) -eq [int]$e.port_address -and [string]$hp.LocationInfo -ceq $e.location_info -and
  (IntOrNull $hp.ProblemCode) -eq 0 -and [string]$hub[0].Status -ceq 'OK' -and
  $rootParent.Count -eq 1 -and (IntOrNull $rp.ProblemCode) -eq 0)
 $hubChildKnown=$hp.ContainsKey('Children');$hubChildren=@($hp.Children|Where-Object{$_ -is [string] -and $_})
}
foreach($spec in $e.roles){
 $found=@($st.Devices|Where-Object{(Vid ([string]$_.InstanceId)) -eq $spec.vid_pid -and $_.BusId -is [string] -and $_.BusId -match '^\d+-\d+$'})
 $present=@($all|Where-Object{(Vid ([string]$_.InstanceId)) -eq $spec.vid_pid})
 $row=@{role=$spec.role;bus_count=$found.Count;attached_count=@($found|Where-Object{-not [string]::IsNullOrWhiteSpace([string]$_.ClientIPAddress)}).Count;shared_count=@($found|Where-Object{$_.PersistedGuid -or $_.ClientIPAddress -or $_.StubInstanceId}).Count;present_count=$present.Count}
 if($spec.role -ne 'rfid' -and $found.Count -eq 1 -and $hub.Count -eq 1){
  $orig=[string]$found[0].InstanceId;$p=UpstreamProperties $orig
  $presentOrig=@($all|Where-Object{[string]$_.InstanceId -ceq $orig})
  $row.original_present_count=$presentOrig.Count
  $row.original_hash_exact=((UpstreamDigest $orig) -ceq $spec.instance_hash)
  $row.original_location_paths=@($p.LocationPaths)
  $row.original_parent_exact=((UpstreamDigest ([string]$p.Parent)) -ceq $e.old_hub_hash)
  $row.original_problem_ok=((IntOrNull $p.ProblemCode) -eq 0 -and $presentOrig.Count -eq 1 -and [string]$presentOrig[0].Status -ceq 'OK')
  $row.exact_direct_child=($hubChildKnown -and $hubChildren -contains $orig)
  if($row.exact_direct_child){$directIds+=$orig}
 }
 $rows+=$row
}
if($hub.Count -eq 1 -and $hubChildKnown){
 $liveChildren=@($all|Where-Object{$hubChildren -contains [string]$_.InstanceId})
 $hubChildMatch=($liveChildren.Count -eq 3 -and $directIds.Count -eq 3 -and @($liveChildren|Where-Object{$directIds -notcontains [string]$_.InstanceId}).Count -eq 0)
}
$targetBus=@($st.Devices|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq $e.target_hash -and $_.BusId -is [string] -and $_.BusId -match '^\d+-\d+$'})
$targetShared=@($st.Devices|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq $e.target_hash -and ($_.PersistedGuid -or $_.StubInstanceId -or $_.ClientIPAddress)})
$x=@{count=$target.Count;old_hub_present_count=$hub.Count;roles=$rows;target_bus_count=$targetBus.Count;target_owned_or_shared_count=$targetShared.Count;old_hub_scope_ok=[bool]$hubOK;old_hub_exact_present_children=[bool]$hubChildMatch;old_hub_location_paths=$hubPaths;root_location_paths=$rootPaths}
if($target.Count -eq 1){
 $d=$target[0];$id=[string]$d.InstanceId;$m=UpstreamProperties $id;$par=[string]$m.Parent
 $parent=@($all|Where-Object{(UpstreamDigest ([string]$_.InstanceId)) -ceq (UpstreamDigest $par)})
 $p=if($parent.Count -eq 1){UpstreamProperties $par}else{@{}}
 $children=@($m.Children|Where-Object{$_ -is [string] -and $_})
 $present_children=@($all|Where-Object{$children -contains [string]$_.InstanceId})
 $peers=0
 foreach($peer in @($p.Children)){
  if($peer -isnot [string] -or !$peer -or $peer -ceq $id){continue}
  $match=@($all|Where-Object{[string]$_.InstanceId -ceq $peer})
  if($match.Count -eq 1){$pm=UpstreamProperties $peer;if([string]$pm.LocationInfo -ceq $e.location_info){$peers++}}
 }
 $x.target=@{id=$id;instance_hash=(UpstreamDigest $id);parent_hash=(UpstreamDigest $par);
 container_hash=(UpstreamDigest ([string]$m.ContainerId));class=[string]$d.Class;status=[string]$d.Status;
 problem=(IntOrNull $m.ProblemCode);problem_status=(IntOrNull $m.ProblemStatus);address=(IntOrNull $m.Address);
 port=[string]$m.LocationInfo;parent_count=$parent.Count;parent_problem=(IntOrNull $p.ProblemCode);
 parent_location_paths=@($p.LocationPaths);
 parent_children_known=$p.ContainsKey('Children');target_is_parent_child=(@($p.Children) -contains $id);
 other_same_port_count=$peers;present_child_count=$present_children.Count;target_children_known=$m.ContainsKey('Children')}
}
$x|ConvertTo-Json -Compress -Depth 8
"""

NATIVE_STORAGE_ACL=r"""
$ErrorActionPreference='Stop'
try{
 $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
 $p=$env:MISHKA_UPSTREAM_PRIVATE_PATH
 $i=Get-Item -LiteralPath $p -Force
 if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){exit 2}
 $a=Get-Acl -LiteralPath $p
 $r=[Security.AccessControl.RawSecurityDescriptor]::new($a.GetSecurityDescriptorBinaryForm(),0)
 if($null -eq $r.Owner -or $r.Owner.Value -cne $sid -or $null -eq $r.DiscretionaryAcl){exit 2}
 if($i.PSIsContainer -and -not ($r.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected)){exit 2}
 $allowed=@($sid,'S-1-5-18','S-1-5-32-544');$ownerRW=$false
 foreach($x in $r.DiscretionaryAcl){
  if($x -isnot [Security.AccessControl.CommonAce] -or $x.IsCallback -or $x.AceQualifier.ToString() -ne 'AccessAllowed' -or
      $allowed -notcontains $x.SecurityIdentifier.Value){exit 2}
  if($x.SecurityIdentifier.Value -ceq $sid -and ($x.AccessMask -band 0x301bf) -eq 0x301bf){$ownerRW=$true}
 }
 if(-not $ownerRW){exit 2}
 [Console]::Write('private')
}catch{exit 3}
"""

def _exact_canonical_path(paths,expected):
    """Match the singular PCIROOT representation, not every Windows alias.

    The real enrolled host exposes a second ACPI/location alias for the
    same devnode. Other aliases do not confer identity. More than one
    PCIROOT candidate (even a duplicate or conflicting case) is ambiguous.
    Raw paths are private and consumed before making an Observation.
    """
    if (type(expected) is not str or not (ROOT_RE.fullmatch(expected) or LOCATION_RE.fullmatch(expected))
            or type(paths) is not list or not 1<=len(paths)<=16
            or any(type(p) is not str or not 1<=len(p)<=1024 or "\x00" in p for p in paths)):
        return False
    if len(set(paths))!=len(paths):return False
    pci=[p for p in paths if p.casefold().startswith("pciroot(")]
    return len(pci)==1 and pci[0]==expected


def _normalize_native_paths(e,facts):
    """Consume native private path arrays into existing exact boolean guards."""
    if type(facts) is not dict:raise ValueError("native_observation_unavailable")
    hub=facts.pop("old_hub_location_paths",None)
    root=facts.pop("root_location_paths",None)
    facts["old_hub_scope_ok"]=(facts.get("old_hub_scope_ok") is True
        and _exact_canonical_path(hub,e.hub_path) and _exact_canonical_path(root,e.root_path))
    rows=facts.get("roles")
    if type(rows) is list:
        specs={s.role:s.location_path for s in e.roles}
        for row in rows:
            if type(row) is not dict:continue
            if "original_location_paths" in row or "original_path_exact" in row:
                paths=row.pop("original_location_paths",None)
                role=row.get("role")
                row["original_path_exact"]=_exact_canonical_path(paths,specs.get(role) if type(role) is str else None)
    target=facts.get("target")
    if type(target) is dict:
        paths=target.pop("parent_location_paths",None)
        target["parent_path_exact"]=_exact_canonical_path(paths,e.root_path)
    return facts


def _cfgmgr_exact_live_leaf(instance,cm):
    """Read-only CfgMgr32 leaf proof: same present devnode before and after.

    CR_NO_SUCH_DEVNODE (0x0d) from CM_Get_Child is accepted only when the
    exact enrolled USB leaf is positively located on both sides. A child,
    disconnection, changed DEVINST, or any unavailable API stays unknown.
    """
    if type(instance) is not str or UNKNOWN_RE.fullmatch(instance.upper()) is None:return False
    import ctypes
    from ctypes import wintypes as W
    try:
        locate=cm.CM_Locate_DevNodeW
        locate.argtypes=[ctypes.POINTER(W.DWORD),W.LPWSTR,W.ULONG];locate.restype=W.ULONG
        child=cm.CM_Get_Child
        child.argtypes=[ctypes.POINTER(W.DWORD),W.DWORD,W.ULONG];child.restype=W.ULONG
        before=W.DWORD();after=W.DWORD();found=W.DWORD()
        if locate(ctypes.byref(before),instance,0)!=0:return False
        if child(ctypes.byref(found),before,0)!=0x0d:return False
        return locate(ctypes.byref(after),instance,0)==0 and after.value==before.value
    except (OSError,ValueError,TypeError,AttributeError):return False


class NativeBackend:
    """Actual Windows native adapter. No direct CLI, private call token required."""
    def __init__(self,e:Enrollment):
        if os.name!="nt" or not e.valid():raise ValueError("windows_enrollment_required")
        self.e=e
        import ctypes
        from ctypes import wintypes as W
        buf=ctypes.create_unicode_buffer(32768)
        fn=ctypes.windll.kernel32.GetSystemDirectoryW
        fn.argtypes=[W.LPWSTR,W.UINT];fn.restype=W.UINT
        n=fn(buf,len(buf))
        if not 0<n<len(buf):raise ValueError("native_system_directory")
        self.system=Path(buf.value)
        self.ps=self.system/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        self.pnputil=self.system/"pnputil.exe"
        self.usbipd=Path(self.system.drive+"\\Program Files\\usbipd-win\\usbipd.exe")
    def _identity(self):
        import csv,io
        p=subprocess.run([str(self.system/"whoami.exe"),"/user","/fo","csv","/nh"],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4)
        if p.returncode!=0:return False
        rows=list(csv.reader(io.StringIO(p.stdout.decode("oem"))))
        return len(rows)==1 and len(rows[0])==2 and sha(rows[0][1].upper().encode("ascii"))==self.e.windows_owner_hash
    @staticmethod
    def _exe_pin(path,expected):
        if not digest(expected):return False
        try:
            # Windows system exe may be a component-store hardlink, not an
            # arbitrary ledger file. Require fixed native path, no reparse and
            # exact executable SHA, rather than a single-link ledger policy.
            for x in (path,*path.parents):
                st=x.lstat()
                if stat.S_ISLNK(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400:return False
            st=path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink<1 or not 1<=st.st_size<=128*1024*1024:return False
            with open(path,"rb") as f:raw=f.read(128*1024*1024+1)
            return sha(raw)==expected
        except OSError:return False
    def _ps(self,body,env,timeout):
        code=base64.b64encode(body.encode("utf-16-le")).decode("ascii")
        q=subprocess.run([str(self.ps),"-NoProfile","-NonInteractive","-EncodedCommand",code],
            env={**os.environ,**env},stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout)
        if q.returncode!=0 or len(q.stdout)>MAX_JSON:raise ValueError("native_observation_unavailable")
        return q.stdout
    def observe(self,e):
        if e!=self.e or not self._identity() or not self._exe_pin(self.usbipd,e.usbipd_executable_sha256):raise ValueError("native_enrollment_unverified")
        start=mono_ms()
        raw=self._ps(NATIVE_OBSERVE,{"MISHKA_UPSTREAM_ENROLLMENT":canonical(asdict(e)).decode("ascii"),
             "MISHKA_UPSTREAM_USBIPD":str(self.usbipd)},18)

        facts=_normalize_native_paths(e,unique_json(raw.decode("utf-8-sig")))
        now=mono_ms();target=facts.get("target")
        # Children is an optional PnP property. Never interpret property
        # absence itself as an empty leaf. Query CfgMgr32 only when that
        # property is explicitly unavailable and EVERY other current
        # exact eligibility predicate would already hold. No native action.
        if type(target) is dict and target.get("target_children_known") is False:
            hypothetical={**facts,"target":{**target,"target_children_known":True}}
            if eligible(e,Observation(start,now,hypothetical),now):
                try:leaf=self._exact_live_leaf(target["id"])
                except (OSError,ValueError,TypeError,AttributeError):leaf=False
                target["target_children_known"]=leaf is True
                now=mono_ms()  # include leaf read in the original bounded sample
        return Observation(start,now,facts)

    @staticmethod
    def _exact_live_leaf(instance):
        if os.name!="nt" or type(instance) is not str or UNKNOWN_RE.fullmatch(instance.upper()) is None:return False
        try:
            import ctypes
            return _cfgmgr_exact_live_leaf(instance,ctypes.WinDLL("CfgMgr32.dll",use_last_error=True))
        except (OSError,ValueError,TypeError,AttributeError):return False

    def restart(self,e,o,permit):
        if not isinstance(permit,_DispatchPermit) or e!=self.e or not e.adapter_enabled or not eligible(e,o,mono_ms()):
            return CommandResult(False,None)
        import ctypes
        admin=ctypes.windll.shell32.IsUserAnAdmin
        admin.restype=ctypes.c_int;admin.argtypes=[]
        if not admin() or not self._identity() or not self._exe_pin(self.pnputil,e.pnputil_executable_sha256):
            return CommandResult(False,None)
        # Final local authorization read right before the exact command,
        # after durable dispatching transaction and native executable check.
        now=mono_ms()
        if not eligible(e,o,now) or not permit.consume(self,e,now):return CommandResult(False,None)
        # Exact raw current hash checked above; argv is not caller-provided.
        try:
            p=subprocess.run([str(self.pnputil),"/restart-device",o.facts["target"]["id"]],
               stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)
            return CommandResult(True,p.returncode)
        except (OSError,subprocess.TimeoutExpired):
            return CommandResult(True,None)

class NativePrivateStorage:
    def __init__(self,backend:NativeBackend,root):
        self.backend=backend;self.root=Path(root)
        if self.root.name!=".mishka-clinical-upstream-recovery" or not self.root.is_absolute():raise ValueError("private_root")
        q=backend._ps("[Console]::Write([Environment]::GetFolderPath('UserProfile'))",{},5)
        if os.path.normcase(str(self.root.parent))!=os.path.normcase(q.decode("utf-8-sig").strip()):raise ValueError("profile_root")
    def __call__(self,path,directory):
        if not self.backend._identity() or (path!=self.root if directory else path!=self.root/Journal.FILE):return False
        try:return self.backend._ps(NATIVE_STORAGE_ACL,{"MISHKA_UPSTREAM_PRIVATE_PATH":str(path)},6).strip()==b"private"
        except (OSError,ValueError,subprocess.SubprocessError):return False
