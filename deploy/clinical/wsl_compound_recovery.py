"""One exact WSL compound recovery, downstream of existing host guardian.

Source-only capability. No CLI, scheduler, guardian issuer or enabled
production enrollment. Always use existing single privileged dispatcher.
No WSL launch/list/shell probes, shutdown, force, registry/service mutation
apart from separately gated exact terminate/SCM STOP/START. An unresolved
command or clock/owner/fence change is never permission to replay.
"""
from __future__ import annotations
from dataclasses import dataclass,asdict,replace
import hashlib,hmac,json,copy,os,re,stat,subprocess,threading,time,uuid
from pathlib import Path
if __package__:
    from . import host_orchestration as o,host_service_restart_guard as g,healer_supervisor as store
else:
    import host_orchestration as o,host_service_restart_guard as g,healer_supervisor as store

DISTRO="Ubuntu-24.04"; SERVICE="WslService"
STEPS=("terminate","stop_service","start_service")
PROOF_STEPS=(*STEPS,"observe")
JOURNAL="wsl-compound-journal.json"
MAX_RECORDS=32; TERM_TIMEOUT=20; SCM_CALL_TIMEOUT=35; VERIFY_TIMEOUT_MS=45_000
PHASES=("terminate_reserved","terminate_dispatched","terminate_wait","stop_ready","stop_service_reserved","stop_service_dispatched","stop_pending","start_ready","start_service_reserved","start_service_dispatched","start_pending","distro_terminated_native_only","service_running_native_only","blocked","uncertain")
TERMINAL=("distro_terminated_native_only","service_running_native_only","blocked","uncertain")

def canon(x):return json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
def sha(x):return hashlib.sha256(x).hexdigest()
def digest(x):return o.digest(x)
def integer(x,lo=0,hi=o.MAX_INT):return o.integer(x,lo,hi)
def bools(x,names):return all(type(getattr(x,k)) is bool for k in names)

@dataclass(frozen=True)
class Enrollment:
    host_fingerprint:str|None=None
    wsl_target_fingerprint:str|None=None
    owner_sid_sha256:str|None=None
    registration_sha256:str|None=None
    wsl_executable_sha256:str|None=None
    service_config_sha256:str|None=None
    service_acl_sha256:str|None=None
    service_image_sha256:str|None=None
    service_account_sha256:str|None=None
    guardian_key_sha256:str|None=None
    enabled:bool=False

def enrolled(en,outer,key):
    return (isinstance(en,Enrollment) and en.enabled is True and all(digest(getattr(en,k)) for k in (
        "host_fingerprint","wsl_target_fingerprint","owner_sid_sha256","registration_sha256","wsl_executable_sha256",
        "service_config_sha256","service_acl_sha256","service_image_sha256","service_account_sha256","guardian_key_sha256"))
        and o._key_ok(outer,key) and en.wsl_target_fingerprint==outer.wsl_target_fingerprint
        and hmac.compare_digest(en.guardian_key_sha256,sha(key)) and en.guardian_key_sha256==outer.guardian_key_sha256)

@dataclass(frozen=True)
class NativeProof:
    owner_sid_sha256:str
    registration_sha256:str
    registration_count:int
    wsl_executable_sha256:str
    service_config_sha256:str
    service_acl_sha256:str
    service_image_sha256:str
    service_account_sha256:str
    service:g.ServiceObservation
    own_process:bool
    accepts_stop:bool
    active_dependents:int
    process_stamp:str|None
    process_account_sha256:str|None
    old_service_retired:bool|None

@dataclass(frozen=True)
class Context:
    native:NativeProof
    host_fingerprint:str
    native_boot_fingerprint:str
    incident_fingerprint:str
    # These are fresh independent guardian observations, NEVER inferred by
    # the native SCM/registry reader. Unknown/missing cannot be coerced true.
    all_users_dedicated:bool
    exact_claims_zero:bool
    no_unknown_clients:bool
    boot_start_quiescent:bool
    old_owners_retired:bool
    independent_fence_attested:bool
    service_restart_required:bool

@dataclass(frozen=True)
class StepProof:
    step:str
    reservation_sha256:str
    context_sha256:str
    evidence_sha256:str
    issued_mono_ms:int
    expires_mono_ms:int


def proof_shape(p):return (isinstance(p,StepProof) and p.step in PROOF_STEPS and all(digest(getattr(p,k)) for k in ("reservation_sha256","context_sha256","evidence_sha256")) and integer(p.issued_mono_ms,1) and integer(p.expires_mono_ms,p.issued_mono_ms+1,p.issued_mono_ms+g.PROOF_MS))
def sign_step(p,key):
    """Only external independently enrolled guardian/test fixture; no mint CLI."""
    if not proof_shape(p) or type(key) is not bytes or len(key)!=32:raise ValueError("step proof")
    x=asdict(p);return dict(proof=x,mac=hmac.new(key,canon(x),hashlib.sha256).hexdigest())
def verify_step(w,key):
    try:
        if type(w) is not dict or set(w)!={"proof","mac"} or not digest(w["mac"]) or type(w["proof"]) is not dict:return None
        p=StepProof(**w["proof"])
        return p if proof_shape(p) and hmac.compare_digest(sign_step(p,key)["mac"],w["mac"]) else None
    except (ValueError,TypeError,AttributeError,RecursionError):return None

def native_valid(p,en):
    return (isinstance(p,NativeProof) and all(getattr(p,k)==getattr(en,k) for k in ("owner_sid_sha256","registration_sha256","wsl_executable_sha256","service_config_sha256","service_acl_sha256","service_image_sha256","service_account_sha256"))
        and type(p.registration_count) is int and p.registration_count==1 and p.own_process is True and type(p.accepts_stop) is bool
        and type(p.active_dependents) is int and p.active_dependents==0 and g.service_observation_valid(p.service) and p.service.native_query_exact and not p.service.operation_uncertain
        and (p.old_service_retired is None or type(p.old_service_retired) is bool)
        and ((p.service.state_code==4 and digest(p.process_stamp) and p.process_account_sha256==en.service_account_sha256)
             or (p.service.state_code!=4 and p.process_stamp is None and p.process_account_sha256 is None)))

def current_context(ctx,e,en):
    return (isinstance(ctx,Context) and all(digest(getattr(ctx,k)) for k in ("host_fingerprint","native_boot_fingerprint","incident_fingerprint"))
        and ctx.host_fingerprint==en.host_fingerprint and native_valid(ctx.native,en)
        and (ctx.native.service.host_epoch,ctx.native.service.sequence,ctx.native.service.monotonic_ms,ctx.native.service.wall_ms)==(e.host_epoch,e.sample_seq,e.monotonic_ms,e.wall_ms)
        and bools(ctx,("all_users_dedicated","exact_claims_zero","no_unknown_clients","boot_start_quiescent","old_owners_retired","independent_fence_attested","service_restart_required"))
        and all(getattr(ctx,k) for k in ("all_users_dedicated","exact_claims_zero","no_unknown_clients","boot_start_quiescent","old_owners_retired","independent_fence_attested")))

def authorized(step,state,reservation,e,outer,lease,ctx,witness,en,key,*,distro_running,require_final=True):
    if not enrolled(en,outer,key) or not o.wsl_compound_guard(state,reservation,e,outer,lease,key,distro_running=distro_running,require_final=require_final) or not current_context(ctx,e,en):return False
    p=verify_step(witness,key)
    return (p is not None and p.step==step and p.reservation_sha256==sha(canon(reservation)) and p.context_sha256==sha(canon(asdict(ctx)))
        and p.evidence_sha256==o._evidence_sha(e) and p.issued_mono_ms<=e.monotonic_ms<p.expires_mono_ms)


def initial():return dict(v=1,records=[])
def _record(state,ctx):return next((r for r in state["records"] if r["incident_fingerprint"]==ctx.incident_fingerprint and r["host_fingerprint"]==ctx.host_fingerprint),None)
def _record_bound(r,ctx,reservation):return (r is not None and r["native_boot_fingerprint"]==ctx.native_boot_fingerprint and r["host_epoch"]==reservation["host_epoch"] and r["reservation_sha256"]==sha(canon(reservation)))

def valid(state):
    try:
        if type(state) is not dict or set(state)!={"v","records"} or type(state["v"]) is not int or state["v"]!=1 or type(state["records"]) is not list or len(state["records"])>MAX_RECORDS:return False
        seen=set();reservations=set()
        for r in state["records"]:
            if type(r) is not dict or set(r)!={"incident_fingerprint","host_fingerprint","native_boot_fingerprint","host_epoch","reservation_sha256","phase","steps","last_seq","last_mono","last_wall","old_process_stamp","distro_samples","last_distro_mono","pending","outcome"}:return False
            if not all(digest(r[k]) for k in ("incident_fingerprint","host_fingerprint","native_boot_fingerprint","reservation_sha256","old_process_stamp")) or not o.opaque(r["host_epoch"]) or r["phase"] not in PHASES:return False
            if not all(integer(r[k],1) for k in ("last_seq","last_mono","last_wall")) or not integer(r["distro_samples"],0,2) or not integer(r["last_distro_mono"],0,r["last_mono"]):return False
            if type(r["steps"]) is not list or not 1<=len(r["steps"])<=3 or [x.get("step") for x in r["steps"]]!=list(STEPS[:len(r["steps"])]):return False
            for x in r["steps"]:
                if type(x) is not dict or set(x)!={"step","reserved_seq","dispatched_seq","dispatched_mono"} or not integer(x["reserved_seq"],1,r["last_seq"]):return False
                if (x["dispatched_seq"] is None)!=(x["dispatched_mono"] is None):return False
                if x["dispatched_seq"] is not None and (not integer(x["dispatched_seq"],x["reserved_seq"]+1,r["last_seq"]) or not integer(x["dispatched_mono"],1,r["last_mono"])):return False
            count=len(r["steps"]);last=r["steps"][-1];ph=r["phase"]
            if any(x["dispatched_seq"] is None for x in r["steps"][:-1]) or any(b["reserved_seq"]<=a["dispatched_seq"] for a,b in zip(r["steps"],r["steps"][1:])):return False
            expected={"terminate_reserved":(1,False),"terminate_dispatched":(1,True),"terminate_wait":(1,True),"stop_ready":(1,True),"distro_terminated_native_only":(1,True),"stop_service_reserved":(2,False),"stop_service_dispatched":(2,True),"stop_pending":(2,True),"start_ready":(2,True),"start_service_reserved":(3,False),"start_service_dispatched":(3,True),"start_pending":(3,True),"service_running_native_only":(3,True)}
            if ph in expected and (count,last["dispatched_seq"] is not None)!=expected[ph]:return False
            if ph in ("stop_ready","distro_terminated_native_only","stop_service_reserved","stop_service_dispatched","stop_pending","start_ready","start_service_reserved","start_service_dispatched","start_pending","service_running_native_only") and r["distro_samples"]!=2:return False
            if r["pending"] is not None:
                p=g.CompoundPending(**r["pending"])
                if p.operation not in STEPS[1:] or p.host_epoch!=r["host_epoch"] or p.phase not in ("waiting","terminal","stalled","uncertain") or not integer(p.started_mono_ms,1,r["last_mono"]) or not integer(p.last_sequence,1,r["last_seq"]) or not integer(p.last_mono_ms,p.started_mono_ms,r["last_mono"]) or not integer(p.progress_hint_ms,0,g.SCM_MAX_WAIT_HINT_MS) or (p.checkpoint is None)!=(p.progress_mono_ms is None) or p.checkpoint is not None and (not integer(p.checkpoint,0,0xffffffff) or not integer(p.progress_mono_ms,p.started_mono_ms,p.last_mono_ms)):return False
                dispatch=next((x for x in r["steps"] if x["step"]==p.operation),None)
                if not dispatch or dispatch["dispatched_mono"]!=p.started_mono_ms:return False
            elif ph in ("stop_service_dispatched","stop_pending","start_ready","start_service_reserved","start_service_dispatched","start_pending","service_running_native_only"):return False
            if ph in ("start_ready","start_service_reserved") and (r["pending"]["operation"]!="stop_service" or r["pending"]["phase"]!="terminal"):return False
            if ph=="service_running_native_only" and (r["pending"]["operation"]!="start_service" or r["pending"]["phase"]!="terminal"):return False
            if r["outcome"] not in (None,"accepted","native_terminal","blocked","uncertain","stalled"):return False
            k=(r["host_fingerprint"],r["incident_fingerprint"])
            if k in seen or r["reservation_sha256"] in reservations:return False
            seen.add(k);reservations.add(r["reservation_sha256"])
        return True
    except (TypeError,ValueError,KeyError,AttributeError):return False

def advance(r,e):
    if e.host_epoch!=r["host_epoch"] or e.sample_seq<=r["last_seq"] or e.monotonic_ms<=r["last_mono"] or abs((e.wall_ms-r["last_wall"])-(e.monotonic_ms-r["last_mono"]))>5000:return False
    r.update(last_seq=e.sample_seq,last_mono=e.monotonic_ms,last_wall=e.wall_ms);return True


def prepare(state,step,outer_state,reservation,e,outer,lease,ctx,witness,en,key):
    if not valid(state):raise ValueError("compound journal invalid")
    s=copy.deepcopy(state);r=_record(s,ctx)
    if step=="terminate":
        if (r is not None or any(x["reservation_sha256"]==sha(canon(reservation)) for x in s["records"]) or len(s["records"])>=MAX_RECORDS or not authorized(step,outer_state,reservation,e,outer,lease,ctx,witness,en,key,distro_running=True,require_final=False)
                or ctx.native.service.state_code!=4 or not digest(ctx.native.process_stamp)):return s,False
        r=dict(incident_fingerprint=ctx.incident_fingerprint,host_fingerprint=ctx.host_fingerprint,native_boot_fingerprint=ctx.native_boot_fingerprint,host_epoch=e.host_epoch,reservation_sha256=sha(canon(reservation)),phase="terminate_reserved",steps=[],last_seq=e.sample_seq,last_mono=e.monotonic_ms,last_wall=e.wall_ms,old_process_stamp=ctx.native.process_stamp,distro_samples=0,last_distro_mono=0,pending=None,outcome=None);s["records"].append(r)
    elif step in STEPS[1:]:
        needed="stop_ready" if step=="stop_service" else "start_ready"
        if (not _record_bound(r,ctx,reservation) or r["phase"]!=needed or not authorized(step,outer_state,reservation,e,outer,lease,ctx,witness,en,key,distro_running=False)
                or not ctx.service_restart_required or not _native_step_ok(step,r,ctx.native) or not advance(r,e)):return s,False
        r["phase"]=step+"_reserved"
    else:return s,False
    r["steps"].append(dict(step=step,reserved_seq=e.sample_seq,dispatched_seq=None,dispatched_mono=None));r["outcome"]=None
    return s,True

def _native_step_ok(step,r,n):
    if step in ("terminate","stop_service"):
        return (n.service.state_code==4 and n.process_stamp==r["old_process_stamp"] and n.service.win32_exit==0 and n.service.service_exit==0
                and (step!="stop_service" or n.accepts_stop is True))
    return step=="start_service" and n.service.state_code==1 and n.process_stamp is None and n.old_service_retired is True and n.service.win32_exit==0 and n.service.service_exit==0


def consume(state,step,outer_state,reservation,e,outer,lease,ctx,witness,en,key):
    """Write-ahead dispatch authorization; caller MUST persist before command."""
    if not valid(state):raise ValueError("compound journal invalid")
    s=copy.deepcopy(state);r=_record(s,ctx)
    if (step not in STEPS or not _record_bound(r,ctx,reservation) or r["phase"]!=step+"_reserved"
            or r["steps"][-1]["step"]!=step or r["steps"][-1]["dispatched_seq"] is not None
            or not authorized(step,outer_state,reservation,e,outer,lease,ctx,witness,en,key,distro_running=step=="terminate")
            or step!="terminate" and not ctx.service_restart_required or not _native_step_ok(step,r,ctx.native) or not advance(r,e)):return s,None
    if step=="terminate" and outer_state["incident"]["final_authorized_seq"]!=e.sample_seq:return s,None
    r["steps"][-1].update(dispatched_seq=e.sample_seq,dispatched_mono=e.monotonic_ms);r["phase"]=step+"_dispatched"
    if step!="terminate":r["pending"]=asdict(g.compound_pending(step,e.host_epoch,e.monotonic_ms,e.sample_seq))
    p=verify_step(witness,key);l=o.verify_host_lease(lease,key)
    return s,dict(step=step,context_sha256=sha(canon(asdict(ctx))),reservation_sha256=r["reservation_sha256"],seq=e.sample_seq,old_process_stamp=r["old_process_stamp"],expires_mono_ms=min(p.expires_mono_ms,l.expires_mono_ms))


def command_result(state,permit,ctx,outcome):
    """Accepted command != terminal state. Exception/timeout spends step."""
    if not valid(state):raise ValueError("compound journal invalid")
    s=copy.deepcopy(state);r=_record(s,ctx)
    if (not r or permit is None or r["phase"]!=permit.get("step","")+"_dispatched" or r["reservation_sha256"]!=permit.get("reservation_sha256")
            or r["last_seq"]!=permit.get("seq") or sha(canon(asdict(ctx)))!=permit.get("context_sha256") or outcome not in ("accepted","blocked","uncertain")):return s
    r["outcome"]=outcome
    if outcome!="accepted":r["phase"]=outcome;return s
    r["phase"]={"terminate":"terminate_wait","stop_service":"stop_pending","start_service":"start_pending"}[permit["step"]];return s


def observe(state,outer_state,reservation,e,outer,lease,ctx,witness,en,key):
    """Fresh independent postcommand observation, never executes or opens."""
    if not valid(state):raise ValueError("compound journal invalid")
    s=copy.deepcopy(state);r=_record(s,ctx)
    if not _record_bound(r,ctx,reservation) or r["phase"] not in ("terminate_wait","stop_pending","start_pending"):return s
    if not authorized("observe",outer_state,reservation,e,outer,lease,ctx,witness,en,key,distro_running=False):return s
    if not advance(r,e):return s
    n=ctx.native;phase=r["phase"]
    if phase=="terminate_wait":
        # Command client actually exited 0; native distro absence is separate.
        start=r["steps"][0]["dispatched_mono"]
        if e.monotonic_ms-start>=VERIFY_TIMEOUT_MS:r.update(phase="uncertain",outcome="stalled");return s
        if n.service.state_code!=4 or n.process_stamp!=r["old_process_stamp"]:
            # External STOP_PENDING is observation only, never permission to
            # stop again, start, or interpret timeout as termination success.
            r.update(phase="uncertain",outcome="uncertain");return s
        if not r["distro_samples"] or e.monotonic_ms-r["last_distro_mono"]>=2000:r["distro_samples"]=min(2,r["distro_samples"]+1);r["last_distro_mono"]=e.monotonic_ms
        if r["distro_samples"]>=2:
            r["phase"]="stop_ready" if ctx.service_restart_required else "distro_terminated_native_only";r["outcome"]="native_terminal"
        return s
    p=g.compound_pending_step(g.CompoundPending(**r["pending"]),n.service);r["pending"]=asdict(p)
    if p.phase in ("stalled","uncertain"):r.update(phase="uncertain",outcome=p.phase);return s
    if p.phase=="terminal":
        if phase=="stop_pending" and n.old_service_retired is True and n.process_stamp is None:r.update(phase="start_ready",outcome="native_terminal")
        elif phase=="start_pending" and digest(n.process_stamp) and n.process_stamp!=r["old_process_stamp"] and n.process_account_sha256==en.service_account_sha256:r.update(phase="service_running_native_only",outcome="native_terminal")
        else:r.update(phase="uncertain",outcome="uncertain")
    return s


def expire_without_authority(state,host_fingerprint,incident_fingerprint,host_epoch,monotonic_ms):
    """Negative-only local observer expiry; never grants a continuation.
    Called from trusted local monotonic watcher on absence of fresh proof.
    Host epoch change preserves spent intent and forces reconciliation.
    """
    if not valid(state) or not digest(host_fingerprint) or not digest(incident_fingerprint) or not o.opaque(host_epoch) or not integer(monotonic_ms,1):raise ValueError("expiry evidence")
    s=copy.deepcopy(state)
    for r in s["records"]:
        if r["host_fingerprint"]!=host_fingerprint or r["incident_fingerprint"]!=incident_fingerprint or r["phase"] in TERMINAL:continue
        if host_epoch!=r["host_epoch"] or monotonic_ms<r["last_mono"]:
            r.update(phase="uncertain",outcome="uncertain");continue
        last=r["steps"][-1];started=last["dispatched_mono"]
        if started is not None and monotonic_ms-started>=g.SCM_ABSOLUTE_MS or started is None and monotonic_ms-r["last_mono"]>=g.PROOF_MS:
            r.update(phase="uncertain",outcome="stalled")
    return s


def status(state,ctx):
    if not valid(state):raise ValueError("compound journal invalid")
    r=_record(state,ctx)
    return dict(v=1,mode="compound_wsl_recovery_observation",phase=r["phase"] if r else "not_reserved",steps_spent=len(r["steps"]) if r else 0,
        no_replay=True,force_allowed=False,guest_start_authorized=False,admission_open_authorized=False,clinical_ready=False,
        native_completion_only=bool(r and r["phase"] in TERMINAL[:2]),actual_executor_enrolled=False)


class DurableJournal:
    """Existing dispatcher lock/positive ACL proof required, SQLite FULL.

    File must be create-only preseeded by separate enrollment; this runtime
    never initializes a missing database, refunds records or creates another
    dispatcher lock/task. ACL checker must cover directory, DB and sidecars.
    """
    def __init__(self,path,lock_owned,acl_verified):
        import sqlite3
        self.path=Path(path);self.lock_owned=lock_owned;self.acl_verified=acl_verified;self.mutex=threading.RLock()
        self.check();before=store.file_info(self.path)
        self.db=sqlite3.connect(self.path.as_uri()+"?mode=rw",uri=True,timeout=1,isolation_level=None,check_same_thread=False)
        try:
            if not os.path.samestat(before,store.file_info(self.path)):raise ValueError("journal replaced")
            self.db.execute("PRAGMA synchronous=FULL");self.db.execute("PRAGMA journal_mode=DELETE")
            self.load()
        except BaseException:self.db.close();raise
    def check(self):
        if not self.path.is_absolute() or not callable(self.lock_owned) or self.lock_owned() is not True or not callable(self.acl_verified) or self.acl_verified(self.path) is not True:raise ValueError("dispatcher lock/acl unproved")
        store.private_dir(self.path.parent);store.file_info(self.path)
    def load(self):
        with self.mutex:return self._load()
    def _load(self):
        self.check();rows=self.db.execute("SELECT payload FROM compound_state WHERE slot=1").fetchall()
        if len(rows)!=1 or type(rows[0][0]) is not str or len(rows[0][0])>65536:raise ValueError("compound journal missing")
        def unique(pairs):
            d={}
            for k,v in pairs:
                if k in d:raise ValueError("duplicate journal field")
                d[k]=v
            return d
        s=json.loads(rows[0][0],object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError("nonfinite")))
        if not valid(s) or canon(s).decode("ascii")!=rows[0][0]:raise ValueError("compound journal invalid")
        return s
    def persist(self,before,after):
        with self.mutex:return self._persist(before,after)
    def _persist(self,before,after):
        if not valid(before) or not valid(after):raise ValueError("compound journal invalid")
        self.check();self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.load()!=before:raise ValueError("compound journal changed")
            raw=canon(after).decode("ascii")
            if len(raw)>65536:raise ValueError("compound journal bound")
            if self.db.execute("UPDATE compound_state SET payload=? WHERE slot=1",(raw,)).rowcount!=1:raise ValueError("compound journal missing")
            self.db.execute("COMMIT")
        except BaseException:self.db.execute("ROLLBACK");raise
        if self.load()!=after:raise ValueError("compound journal readback")
    def close(self):self.db.close()


class InertBackend:
    """Explicitly synthetic executor used only by tests, not production."""
    def __init__(self,outcomes=()):self.outcomes=list(outcomes);self.calls=[]
    def execute(self,step,ctx,permit,guard):
        if step not in STEPS or guard() is not True:return "blocked"
        self.calls.append(step);return self.outcomes.pop(0) if self.outcomes else "uncertain"


class _ExecutionGrant:
    """Ephemeral exact capability with independent guardian AND durable
    dispatched-state readback. A Boolean callback alone is not native authority.
    No key or receipt is serialized here. Not a substitute for OS ACL boundary.
    """
    def __init__(self,journal,after,permit,ctx,reservation,outer,en,key,guardian_readback):
        self.journal=journal;self.after=copy.deepcopy(after);self.permit=copy.deepcopy(permit);self.ctx=ctx;self.reservation=copy.deepcopy(reservation);self.outer=outer;self.en=en;self.key=key;self.guardian_readback=guardian_readback
    def __call__(self):
        try:
            if not valid(self.after) or self.journal.load()!=self.after:return False
            r=_record(self.after,self.ctx);p=self.permit
            if (not _record_bound(r,self.ctx,self.reservation) or r["phase"]!=p["step"]+"_dispatched" or r["last_seq"]!=p["seq"] or r["old_process_stamp"]!=p["old_process_stamp"]
                    or r["steps"][-1]["dispatched_seq"]!=p["seq"] or sha(canon(asdict(self.ctx)))!=p["context_sha256"]):return False
            current,ce,cl,cc,cw=self.guardian_readback()
            return (ce.sample_seq==p["seq"] and sha(canon(asdict(cc)))==p["context_sha256"] and sha(canon(asdict(self.ctx)))==p["context_sha256"]
                    and authorized(p["step"],current,self.reservation,ce,self.outer,cl,cc,cw,self.en,self.key,distro_running=p["step"]=="terminate"))
        except Exception:return False


def dispatch(journal,step,outer_state,reservation,e,outer,lease,ctx,witness,en,key,backend,guardian_readback):
    """Consume durable step, independently re-read actual current guardian,
    then dispatch exact native action at most once. No direct CLI entry.

    guardian_readback must return current (state,e,lease,ctx,witness), not
    cached advice, and must hold the same external real fence/dispatcher.
    Native worker uses a thread-safe bounded readback; unavailable denies.
    """
    before=journal.load();after,permit=consume(before,step,outer_state,reservation,e,outer,lease,ctx,witness,en,key)
    if permit is None:return None
    journal.persist(before,after)
    grant=_ExecutionGrant(journal,after,permit,ctx,reservation,outer,en,key,guardian_readback)
    try:outcome=backend.execute(step,ctx,permit,grant) if grant() else "blocked"
    except Exception:outcome="uncertain"
    if outcome not in ("accepted","blocked","uncertain"):outcome="uncertain"
    completed=command_result(after,permit,ctx,outcome)
    journal.persist(after,completed);return outcome


# Actual native read/control capability. The current stand has no enrolled
# compound authority. No code below executes at import or by CLI.
class NativeWindows:
    def __init__(self,en,*,native_execution=False):
        if os.name!="nt" or not isinstance(en,Enrollment) or en.enabled is not True or native_execution is not True:raise ValueError("native executor not enrolled")
        self.en=en;self.old_handle=None;self.old_stamp=None;self.inflight=None
        import ctypes
        from ctypes import wintypes as W
        self.c=ctypes;self.W=W;self.k=ctypes.WinDLL("kernel32",use_last_error=True);self.a=ctypes.WinDLL("advapi32",use_last_error=True)
        self._bind();b=ctypes.create_unicode_buffer(32768);n=self.k.GetSystemDirectoryW(b,len(b))
        if not 0<n<len(b):raise ValueError("system directory")
        self.wsl=Path(b.value)/"wsl.exe"
        if self._file_sha(self.wsl)!=en.wsl_executable_sha256 or self._user_sha(self.k.GetCurrentProcess())!=en.owner_sid_sha256:raise ValueError("native owner/exe")
    def _bind(self):
        c,W,k,a=self.c,self.W,self.k,self.a
        def f(d,n,args,typ):x=getattr(d,n);x.argtypes=args;x.restype=typ
        f(k,"GetSystemDirectoryW",[W.LPWSTR,W.UINT],W.UINT);f(k,"GetTickCount64",[],c.c_ulonglong);f(k,"GetCurrentProcess",[],W.HANDLE)
        f(k,"OpenProcess",[W.DWORD,W.BOOL,W.DWORD],W.HANDLE);f(k,"GetProcessId",[W.HANDLE],W.DWORD);f(k,"CloseHandle",[W.HANDLE],W.BOOL);f(k,"LocalFree",[c.c_void_p],c.c_void_p)
        f(k,"GetProcessTimes",[W.HANDLE,c.POINTER(W.FILETIME),c.POINTER(W.FILETIME),c.POINTER(W.FILETIME),c.POINTER(W.FILETIME)],W.BOOL)
        f(k,"QueryFullProcessImageNameW",[W.HANDLE,W.DWORD,W.LPWSTR,c.POINTER(W.DWORD)],W.BOOL);f(k,"WaitForSingleObject",[W.HANDLE,W.DWORD],W.DWORD)
        f(a,"OpenProcessToken",[W.HANDLE,W.DWORD,c.POINTER(W.HANDLE)],W.BOOL);f(a,"GetTokenInformation",[W.HANDLE,W.DWORD,c.c_void_p,W.DWORD,c.POINTER(W.DWORD)],W.BOOL)
        f(a,"ConvertSidToStringSidW",[c.c_void_p,c.POINTER(W.LPWSTR)],W.BOOL);f(a,"LookupAccountNameW",[W.LPCWSTR,W.LPCWSTR,c.c_void_p,c.POINTER(W.DWORD),W.LPWSTR,c.POINTER(W.DWORD),c.POINTER(W.DWORD)],W.BOOL)
        f(a,"OpenSCManagerW",[W.LPCWSTR,W.LPCWSTR,W.DWORD],W.HANDLE);f(a,"OpenServiceW",[W.HANDLE,W.LPCWSTR,W.DWORD],W.HANDLE);f(a,"CloseServiceHandle",[W.HANDLE],W.BOOL)
        f(a,"QueryServiceStatusEx",[W.HANDLE,W.DWORD,c.c_void_p,W.DWORD,c.POINTER(W.DWORD)],W.BOOL)
        f(a,"QueryServiceConfigW",[W.HANDLE,c.c_void_p,W.DWORD,c.POINTER(W.DWORD)],W.BOOL);f(a,"QueryServiceConfig2W",[W.HANDLE,W.DWORD,c.c_void_p,W.DWORD,c.POINTER(W.DWORD)],W.BOOL)
        f(a,"QueryServiceObjectSecurity",[W.HANDLE,W.DWORD,c.c_void_p,W.DWORD,c.POINTER(W.DWORD)],W.BOOL)
        f(a,"EnumDependentServicesW",[W.HANDLE,W.DWORD,c.c_void_p,W.DWORD,c.POINTER(W.DWORD),c.POINTER(W.DWORD)],W.BOOL)
        f(a,"ControlService",[W.HANDLE,W.DWORD,c.c_void_p],W.BOOL);f(a,"StartServiceW",[W.HANDLE,W.DWORD,c.c_void_p],W.BOOL)
    def now(self):return int(self.k.GetTickCount64())
    def _file_sha(self,p):
        p=Path(p)
        if not p.is_absolute() or not re.fullmatch(r"[A-Za-z]:",p.drive):raise ValueError("native path")
        for a in (p,*p.parents):
            x=a.lstat()
            if stat.S_ISLNK(x.st_mode) or getattr(x,"st_file_attributes",0)&0x400:raise ValueError("native reparse")
        st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or not 1<=st.st_size<=512*1024*1024:raise ValueError("native image")
        h=hashlib.sha256();n=0
        with p.open("rb") as f:
            if not os.path.samestat(st,os.fstat(f.fileno())):raise ValueError("native image changed")
            for b in iter(lambda:f.read(1024*1024),b""):n+=len(b);h.update(b)
        after=p.lstat()
        if n!=st.st_size or not os.path.samestat(st,after) or (st.st_size,st.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError("native image changed")
        return h.hexdigest()
    def _sid_sha(self,ptr):
        c,W=self.c,self.W;s=W.LPWSTR()
        if not self.a.ConvertSidToStringSidW(ptr,c.byref(s)):raise ValueError("native sid")
        try:return sha(s.value.upper().encode("ascii"))
        finally:self.k.LocalFree(c.cast(s,c.c_void_p))
    def _user_sha(self,process):
        c,W=self.c,self.W;t=W.HANDLE()
        if not self.a.OpenProcessToken(process,8,c.byref(t)):raise ValueError("native token")
        try:
            needed=W.DWORD();self.a.GetTokenInformation(t,1,None,0,c.byref(needed))
            if not 1<=needed.value<=65536:raise ValueError("native token")
            b=c.create_string_buffer(needed.value)
            if not self.a.GetTokenInformation(t,1,b,len(b),c.byref(needed)):raise ValueError("native token")
            return self._sid_sha(c.cast(b,c.POINTER(c.c_void_p))[0])
        finally:self.k.CloseHandle(t)
    def _account_sha(self,name):
        known={"localsystem":"S-1-5-18","nt authority\\system":"S-1-5-18","nt authority\\localservice":"S-1-5-19","nt authority\\networkservice":"S-1-5-20"}
        if name.casefold() in known:return sha(known[name.casefold()].encode("ascii"))
        c,W=self.c,self.W;n=W.DWORD();d=W.DWORD();use=W.DWORD()
        self.a.LookupAccountNameW(None,name,None,c.byref(n),None,c.byref(d),c.byref(use))
        if not 1<=n.value<=65536 or not 1<=d.value<=4096:raise ValueError("service account")
        sid=c.create_string_buffer(n.value);domain=c.create_unicode_buffer(d.value)
        if not self.a.LookupAccountNameW(None,name,sid,c.byref(n),domain,c.byref(d),c.byref(use)):raise ValueError("service account")
        return self._sid_sha(sid)
    def _registration(self):
        import winreg
        if self._user_sha(self.k.GetCurrentProcess())!=self.en.owner_sid_sha256:raise ValueError("owner changed")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Lxss",0,winreg.KEY_READ) as root:
            count=winreg.QueryInfoKey(root)[0]
            if count!=1:raise ValueError("registration count")
            name=winreg.EnumKey(root,0)
            if not re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}",name):raise ValueError("registration key")
            uuid.UUID(name.strip("{}"))
            with winreg.OpenKey(root,name,0,winreg.KEY_READ) as key:
                distro,typ=winreg.QueryValueEx(key,"DistributionName");base,bt=winreg.QueryValueEx(key,"BasePath");version,vt=winreg.QueryValueEx(key,"Version")
                if distro!=DISTRO or typ!=winreg.REG_SZ or not isinstance(base,str) or not base or bt not in (winreg.REG_SZ,winreg.REG_EXPAND_SZ) or vt!=winreg.REG_DWORD or version!=2:raise ValueError("registration identity")
            if winreg.QueryInfoKey(root)[0]!=1 or winreg.EnumKey(root,0)!=name:raise ValueError("registration changed")
        return sha(canon(dict(registration_guid=name.upper(),distribution_name=distro,base_path_sha256=sha(base.upper().encode("utf-8")),wsl_version=version))),count
    def _open(self,access):
        scm=self.a.OpenSCManagerW(None,None,1)
        if not scm:raise ValueError("SCM unavailable")
        svc=self.a.OpenServiceW(scm,SERVICE,access)
        if not svc:self.a.CloseServiceHandle(scm);raise ValueError("service unavailable")
        return scm,svc
    def _query(self,svc):
        c,W=self.c,self.W
        class Status(c.Structure):_fields_=[(x,W.DWORD) for x in ("service_type","state","controls","win32_exit","service_exit","checkpoint","wait_hint","pid","flags")]
        v=Status();n=W.DWORD()
        if not self.a.QueryServiceStatusEx(svc,0,c.byref(v),c.sizeof(v),c.byref(n)):raise ValueError("SCM query")
        return v
    def _buf(self,fn,svc,*prefix):
        c,W=self.c,self.W;n=W.DWORD();fn(svc,*prefix,None,0,c.byref(n))
        if not 1<=n.value<=262144:raise ValueError("SCM config")
        b=c.create_string_buffer(n.value)
        if not fn(svc,*prefix,b,len(b),c.byref(n)):raise ValueError("SCM config")
        return b
    def _config(self,svc):
        c,W=self.c,self.W
        class Config(c.Structure):_fields_=[("type",W.DWORD),("start",W.DWORD),("error",W.DWORD),("binary",c.c_void_p),("group",c.c_void_p),("tag",W.DWORD),("deps",c.c_void_p),("account",c.c_void_p),("display",c.c_void_p)]
        class Action(c.Structure):_fields_=[("type",W.DWORD),("delay",W.DWORD)]
        class Failure(c.Structure):_fields_=[("reset",W.DWORD),("reboot",c.c_void_p),("command",c.c_void_p),("count",W.DWORD),("actions",c.c_void_p)]
        def text(ptr):
            if not ptr:return ""
            s=c.wstring_at(ptr)
            if len(s)>32768:raise ValueError("config text")
            return s
        def multi(ptr,buffer):
            if not ptr:return []
            start=c.addressof(buffer);end=start+len(buffer)
            if not start<=ptr<end:raise ValueError("config pointer")
            s=c.wstring_at(ptr,(end-ptr)//2);tail=s.find("\x00\x00")
            if tail<0:raise ValueError("config list")
            return s[:tail].split("\x00") if tail else []
        buf=self._buf(self.a.QueryServiceConfigW,svc);x=Config.from_buffer(buf)
        image=text(x.binary);account=text(x.account)
        if image.startswith('"') and image.endswith('"') and image.count('"')==2:image_path=image[1:-1]
        elif '"' not in image and ' ' not in image:image_path=image
        else:raise ValueError("service image not exact")
        p=Path(image_path)
        if p.name.lower()!="wslservice.exe":raise ValueError("service image name")
        d=dict(service_type=x.type,start_type=x.start,error_control=x.error,binary_path=image,load_group=text(x.group),tag=x.tag,dependencies=multi(x.deps,buf),account=account)
        for level,k in ((3,"delayed_auto"),(4,"noncrash_failure"),(5,"sid_type")):
            q=self._buf(self.a.QueryServiceConfig2W,svc,level)
            if len(q)<4:raise ValueError("service scalar")
            d[k]=W.DWORD.from_buffer(q).value
        q=self._buf(self.a.QueryServiceConfig2W,svc,6);d["required_privileges"]=multi(c.c_void_p.from_buffer(q).value,q)
        q=self._buf(self.a.QueryServiceConfig2W,svc,2);z=Failure.from_buffer(q)
        if z.count>32 or z.count and not z.actions:raise ValueError("service failure config")
        if z.count and not c.addressof(q)<=z.actions<=c.addressof(q)+len(q)-z.count*c.sizeof(Action):raise ValueError("service failure pointer")
        actions=[Action.from_address(z.actions+i*c.sizeof(Action)) for i in range(z.count)]
        d["failure_actions"]=dict(reset=z.reset,reboot=text(z.reboot),command=text(z.command),actions=[(x.type,x.delay) for x in actions])
        acl=self._buf(self.a.QueryServiceObjectSecurity,svc,7)
        return sha(canon(d)),sha(bytes(acl)),self._file_sha(p),self._account_sha(account),p,x.type
    def _dependents(self,svc):
        c,W=self.c,self.W;n=W.DWORD();count=W.DWORD()
        if self.a.EnumDependentServicesW(svc,1,None,0,c.byref(n),c.byref(count)):return count.value
        if c.get_last_error()!=234 or not 1<=n.value<=262144:raise ValueError("dependent query")
        b=c.create_string_buffer(n.value)
        if not self.a.EnumDependentServicesW(svc,1,b,len(b),c.byref(n),c.byref(count)):raise ValueError("dependent query")
        return count.value
    def _process(self,pid,image,image_sha):
        c,W=self.c,self.W;h=self.k.OpenProcess(0x100000|0x1000,False,pid)
        if not h:raise ValueError("service process")
        keep=False
        try:
            size=W.DWORD(32768);b=c.create_unicode_buffer(32768)
            if not self.k.QueryFullProcessImageNameW(h,0,b,c.byref(size)) or os.path.normcase(b.value)!=os.path.normcase(str(image)):raise ValueError("service process image")
            creation=W.FILETIME();exit=W.FILETIME();kernel=W.FILETIME();user=W.FILETIME()
            if not self.k.GetProcessTimes(h,c.byref(creation),c.byref(exit),c.byref(kernel),c.byref(user)):raise ValueError("service creation")
            stamp=sha(canon(dict(pid=int(pid),creation=(int(creation.dwHighDateTime)<<32)|int(creation.dwLowDateTime),image_sha256=image_sha)))
            user_hash=self._user_sha(h)
            if self.old_handle is None:self.old_handle=h;self.old_stamp=stamp;keep=True
            return stamp,user_hash
        finally:
            if not keep:self.k.CloseHandle(h)
    def read(self,host_epoch,seq):
        registration,count=self._registration();owner=self._user_sha(self.k.GetCurrentProcess());exe=self._file_sha(self.wsl)
        scm,svc=self._open(1|4|8|0x20000)
        try:
            conf,acl,image,account,path,kind=self._config(svc);v=self._query(svc);depend=self._dependents(svc);stamp=user=None
            if v.state==4:
                stamp,user=self._process(v.pid,path,image);after=self._query(svc)
                if after.state!=4 or after.pid!=v.pid:raise ValueError("service process changed")
            old_retired=None if self.old_handle is None else self.k.WaitForSingleObject(self.old_handle,0)==0
            # Do not publish PID in STOP_PENDING/START_PENDING/STOPPED.
            e=g.ServiceObservation(host_epoch,seq,self.now(),int(time.time()*1000),v.state,v.checkpoint,v.wait_hint,v.win32_exit,v.service_exit,True)
            return NativeProof(owner,registration,count,exe,conf,acl,image,account,e,kind==16 and v.service_type==16,bool(v.controls&1),depend,stamp,user,old_retired)
        finally:self.a.CloseServiceHandle(svc);self.a.CloseServiceHandle(scm)
    @staticmethod
    def _same_native(a,b):
        # Clock/sequence sampled anew; current terminal state/process/config
        # must otherwise equal the signed exact observation at dispatch.
        return replace(a,service=b.service)==b and (a.service.state_code,a.service.checkpoint,a.service.wait_hint_ms,a.service.win32_exit,a.service.service_exit)==(b.service.state_code,b.service.checkpoint,b.service.wait_hint_ms,b.service.win32_exit,b.service.service_exit)
    def read_bounded(self,host_epoch,seq,timeout=4.0):
        if self.inflight is not None or not 0<timeout<=4:return None
        done=threading.Event();result=[]
        def read():
            try:result.append(self.read(host_epoch,seq))
            except Exception:result.append(None)
            finally:done.set()
        worker=threading.Thread(target=read,daemon=True,name="exact-wsl-readonly-preflight");self.inflight=worker;worker.start()
        if not done.wait(timeout):return None # unresolved thread stays fenced, no later command
        self.inflight=None;return result[0] if len(result)==1 else None
    def _gate(self,ctx,permit,guard):
        if self.inflight is not None or self.old_stamp!=permit.get("old_process_stamp") or self.now()>=permit["expires_mono_ms"] or guard() is not True:return False
        remaining=(permit["expires_mono_ms"]-self.now())/1000
        current=self.read_bounded(ctx.native.service.host_epoch,ctx.native.service.sequence,min(4.0,remaining)) if remaining>0 else None
        return native_valid(current,self.en) and self._same_native(current,ctx.native) and self.now()<permit["expires_mono_ms"] and guard() is True
    def execute(self,step,ctx,permit,grant):
        if (type(grant) is not _ExecutionGrant or grant.en!=self.en or grant.permit!=permit or grant.ctx!=ctx or not grant()):return "blocked"
        return self._execute_bounded(step,ctx,permit,grant)
    def _execute_bounded(self,step,ctx,permit,guard):
        if step not in STEPS or permit.get("step")!=step or not self._gate(ctx,permit,guard):return "blocked"
        if step=="terminate":
            # Exact sole enrolled owner's registered distro. Start no shell;
            # no list, shutdown, force or terminate other distro. On timeout
            # keep the exact client handle and mark uncertain; never kill.
            try:
                p=subprocess.Popen([str(self.wsl),"--terminate",DISTRO],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0));self.inflight=p
                code=p.wait(timeout=TERM_TIMEOUT);self.inflight=None
                return "accepted" if code==0 else "uncertain"
            except (OSError,subprocess.TimeoutExpired):return "uncertain"
        # Native SCM calls can block while another service handler is busy.
        # One own daemon thread, no force on timeout; subsequent calls deny.
        done=threading.Event();result=[]
        def call():
            try:
                if self.now()>=permit["expires_mono_ms"] or guard() is not True:result.append("blocked");return
                current=self.read(ctx.native.service.host_epoch,ctx.native.service.sequence)
                if not native_valid(current,self.en) or not self._same_native(current,ctx.native) or self.old_stamp!=permit.get("old_process_stamp") or self.now()>=permit["expires_mono_ms"] or guard() is not True:result.append("blocked");return
                scm,svc=self._open((0x20 if step=="stop_service" else 0x10)|4)
                try:
                    v=self._query(svc)
                    if v.state!=(4 if step=="stop_service" else 1) or step=="stop_service" and (not (v.controls&1) or not v.pid or v.pid!=self.k.GetProcessId(self.old_handle) or self.k.WaitForSingleObject(self.old_handle,0)!=258) or step=="start_service" and self.k.WaitForSingleObject(self.old_handle,0)!=0 or self.now()>=permit["expires_mono_ms"] or guard() is not True:result.append("blocked");return
                    if step=="stop_service":
                        b=self.c.create_string_buffer(28);ok=self.a.ControlService(svc,1,b)
                    else:ok=self.a.StartServiceW(svc,0,None)
                    result.append("accepted" if ok else "uncertain")
                finally:self.a.CloseServiceHandle(svc);self.a.CloseServiceHandle(scm)
            except Exception:result.append("uncertain")
            finally:done.set()
        worker=threading.Thread(target=call,daemon=True,name="exact-wsl-service-command");self.inflight=worker
        worker.start()
        if not done.wait(SCM_CALL_TIMEOUT):return "uncertain"
        self.inflight=None;return result[0] if len(result)==1 else "uncertain"
    def close(self):
        if self.old_handle is not None:self.k.CloseHandle(self.old_handle);self.old_handle=None
