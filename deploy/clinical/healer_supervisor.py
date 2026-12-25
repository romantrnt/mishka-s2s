"""Independent, executable Clinical outer observer + simulated recovery runner.

Default operation is observe only. No command execution for actual recovery is
implemented here. Native commands exist solely in the fixed read-only probes.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import uuid

if __package__:
    from . import healer_policy as policy, healer_probe as probe
else:
    import healer_policy as policy
    import healer_probe as probe

JOURNAL="healer-journal.json"
STATUS="healer-status.json"
GUEST="healer-guest.json"
LOCK="healer-writer.lock"
MAX_JSON=65_536
HOST_PERIOD=30
GUEST_PERIOD=20


def _reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0)&0x400)


def private_dir(path):
    path=Path(path)
    if not path.is_absolute(): raise ValueError("private_directory_required")
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info): raise ValueError("unsafe_directory")
    for parent in path.parents:
        if _reparse(parent.lstat()): raise ValueError("unsafe_directory")
    if os.name!="nt" and (info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)&0o077):
        raise ValueError("private_directory_required")
    # Windows inherits the pre-enrolled private operator ACL. This source
    # does not purport to install/verify a privileged recovery ACL.
    return path


def file_info(path):
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or _reparse(info) or info.st_nlink!=1
            or os.name!="nt" and (info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)&0o077)):
        raise ValueError("unsafe_receipt")
    return info


def read_json(path):
    before=file_info(path)
    fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0))
    with os.fdopen(fd,"rb") as f:
        after=os.fstat(f.fileno())
        if not os.path.samestat(before,after): raise ValueError("receipt_replaced")
        raw=f.read(MAX_JSON+1)
    if len(raw)>MAX_JSON: raise ValueError("oversized_receipt")
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result: raise ValueError("duplicate_field")
            result[k]=v
        return result
    return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError("nonfinite_receipt")))


def write_json(directory,name,value):
    directory=private_dir(directory)
    dest=directory/name
    try: file_info(dest)
    except FileNotFoundError: pass
    raw=(json.dumps(value,separators=(",",":"),sort_keys=True,allow_nan=False)+"\n").encode("ascii")
    if len(raw)>MAX_JSON: raise ValueError("oversized_receipt")
    fd,temp=tempfile.mkstemp(prefix=".healer-",suffix=".next",dir=directory)
    try:
        if os.name!="nt": os.fchmod(fd,0o600)
        with os.fdopen(fd,"wb") as file:
            file.write(raw);file.flush();os.fsync(file.fileno())
        os.replace(temp,dest)
        if os.name!="nt":
            d=os.open(directory,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
            try: os.fsync(d)
            finally: os.close(d)
    finally:
        try: os.unlink(temp)
        except FileNotFoundError: pass


class Ledger:
    """One writer on the selected private directory, crash-safe reservations."""
    def __init__(self,directory,lock_name=LOCK):
        if lock_name not in (LOCK,"healer-guest-writer.lock"): raise ValueError("invalid_lock")
        self.lock_name=lock_name
        self.directory=private_dir(directory)
        self.fd=None

    def __enter__(self):
        path=self.directory/self.lock_name
        try: file_info(path)
        except FileNotFoundError: pass
        fd=os.open(path,os.O_RDWR|os.O_CREAT|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0),0o600)
        try:
            if not os.path.samestat(os.fstat(fd),file_info(path)):
                raise ValueError("unsafe_lock")
            if os.name=="nt":
                import msvcrt
                # Byte 0 of an empty file may be locked; write nothing before
                # owning it. Use nonblocking lock and do not remove lock file.
                os.lseek(fd,0,os.SEEK_SET);msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.fd=fd
            return self
        except BaseException:
            os.close(fd);raise

    def __exit__(self,*_):
        if self.fd is not None:
            os.close(self.fd);self.fd=None

    def load(self,mode):
        try:
            envelope=read_json(self.directory/JOURNAL)
            if not isinstance(envelope,dict) or set(envelope)!={"v","mode","state"} or envelope["v"]!=1 or envelope["mode"]!=mode:
                raise ValueError("ledger_mode_mismatch")
            state=envelope["state"]
        except FileNotFoundError:
            # Missing ledger with a prior receipt is not a blank retry budget.
            if (self.directory/STATUS).exists(): raise ValueError("ledger_missing")
            state=policy.initial()
        if not policy.validate_journal(state): raise ValueError("ledger_invalid")
        return state

    def persist(self,state,mode):
        if not policy.validate_journal(state): raise ValueError("ledger_invalid")
        write_json(self.directory,JOURNAL,dict(v=1,mode=mode,state=state))

    def publish(self,state,evidence,mode):
        # Journal first; observer failure never permits replaying a command.
        self.persist(state,mode)
        write_json(self.directory,STATUS,policy.status(state,evidence,mode))


class SimulatedExecutor:
    """No process runner. The three outcomes are explicit hypothetical results."""
    def __init__(self, outcomes):
        self.outcomes=list(outcomes)
        if any(x not in ("simulated_ok","simulated_failed","simulated_uncertain") for x in self.outcomes):
            raise ValueError("simulation_outcome")
        self.reservations=[]

    def execute(self,reservation):
        # Deliberately records only synthetic action/role; no command is built.
        self.reservations.append((reservation["action"],reservation["role"]))
        return self.outcomes.pop(0) if self.outcomes else "simulated_uncertain"


class Supervisor:
    def __init__(self, ledger, mode="observe", *, issuer_key=None):
        if mode not in ("observe","simulate"): raise ValueError("invalid_mode")
        if mode=="simulate":
            if type(issuer_key) is not bytes or len(issuer_key)!=32: raise ValueError("simulation_issuer_key_required")
        elif issuer_key is not None: raise ValueError("observer_cannot_authorize")
        self.ledger,self.mode,self.issuer_key=ledger,mode,issuer_key
        self.state=ledger.load(mode)

    def _admit(self,evidence,witness):
        if self.mode=="observe":
            # Never grant authority from a receipt, fake injected lease, or
            # advertised endpoint state. Live action path intentionally absent.
            return replace(evidence,lease=None,role_targets={},absence_attested=False,
                           dispatcher_idle=False,dispatcher_exhausted=())
        return replace(evidence,lease=policy.authenticated_lease(witness,self.issuer_key))

    def observe(self,evidence,witness=None):
        e=self._admit(evidence,witness)
        new,plan=policy.step(self.state,e)
        if new!=self.state:
            self.ledger.publish(new,e,self.mode);self.state=new
        return plan

    def simulate(self,plan,fresh,witness,executor):
        if self.mode!="simulate" or type(executor) is not SimulatedExecutor:
            raise ValueError("real_execution_unavailable")
        e=self._admit(fresh,witness)
        new,reservation=policy.reserve(self.state,plan,e)
        if new!=self.state:
            self.ledger.publish(new,e,self.mode);self.state=new
        if reservation is None: return None
        # The pending reservation has been durably persisted before this point.
        try: outcome=executor.execute(reservation)
        except Exception: outcome="simulated_uncertain"
        new=policy.finish(self.state,e,reservation,outcome)
        self.ledger.publish(new,e,self.mode);self.state=new
        return outcome


def host_evidence(host,guest,epoch,seq,*,wall_ms,monotonic_ms,remote_maintenance=False):
    """Combine independent fixed OS observations with a private diagnostic receipt."""
    base=dict(host_epoch=epoch,sample_seq=seq,wall_ms=wall_ms,monotonic_ms=monotonic_ms,
              task=host["task"],wsl=host["wsl"],boot_target_fingerprint=host["boot_target_fingerprint"],
              remote_maintenance=remote_maintenance)
    if not probe.valid_guest(guest,wall_ms):
        # A stopped/mismatched host is a current host observation, while no
        # current guest evidence exists. No current owner or idle claim.
        if host["task"] in ("mismatch","disabled") or host["wsl"]=="stopped":
            return policy.Evidence(**base,sampled_age_ms=0)
        return policy.Evidence(**base)
    if host["wsl"]!="running":
        return policy.Evidence(**base,sampled_age_ms=0)
    return policy.Evidence(**base,sampled_age_ms=wall_ms-guest["sampled_wall_ms"],
        guest_epoch=guest["publisher_epoch"],guest_seq=guest["sequence"],
        process=guest["process"],api=guest["api"],roles=guest["roles"],
        owner_key=guest["owner_key"],generation=guest["generation"],active_visit=guest["active_visit"])


def guest_snapshot(optional=False):
    return probe.guest_probe(rfid_optional=optional)


def _guest_child(optional):
    """A bounded diagnostic child may be killed on timeout; never the service."""
    argv=[sys.executable,str(Path(__file__).resolve()),"guest-once"]
    if optional: argv.append("--rfid-not-required")
    try:
        p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         timeout=probe.GUEST_BUDGET_MS/1000,check=False)
        if p.returncode==0 and 0<len(p.stdout)<=MAX_JSON:
            value=json.loads(p.stdout)
            if isinstance(value,dict): return value
    except (OSError,ValueError,subprocess.SubprocessError):
        pass
    return dict(process="unknown",api="unknown",roles={k:"unknown" for k in policy.DETAIL_ROLES},
                owner_key=None,generation=None,active_visit=None)


def guest_watch(directory=None,optional=False,once=False):
    import contextlib
    if directory is not None: directory=private_dir(directory)
    with (Ledger(directory,"healer-guest-writer.lock") if directory is not None else contextlib.nullcontext()):
        epoch=uuid.uuid4().hex;seq=0
        while True:
            started=probe.clock_mono();wall=probe.clock_wall()
            result=_guest_child(optional)
            elapsed=probe.clock_mono()-started
            seq+=1
            if elapsed>probe.GUEST_BUDGET_MS:
                elapsed=probe.GUEST_BUDGET_MS
                result=dict(process="unknown",api="unreachable",roles={k:"unknown" for k in policy.DETAIL_ROLES},
                            owner_key=None,generation=None,active_visit=None)
            receipt=probe.make_guest_receipt(result,epoch,seq,wall,elapsed)
            if not probe.valid_guest(receipt,probe.clock_wall()): raise ValueError("guest_receipt_invalid")
            if directory is None: print(json.dumps(receipt,separators=(",",":")),flush=True)
            else: write_json(directory,GUEST,receipt)
            if once:return
            time.sleep(max(1,GUEST_PERIOD-(probe.clock_mono()-started)/1000))


def ingest_guest(directory,stream):
    """Receive diagnostic NDJSON from an already approved existing local pipe.

    No spawning/SSH/socket/WSL start. Reject oversize and replay, never accept
    lease data. Persistent receipt replay protection across normal restarts.
    """
    directory=private_dir(directory)
    with Ledger(directory,"healer-guest-writer.lock"):
        try: previous=read_json(directory/GUEST)
        except FileNotFoundError: previous=None
        retired=[]
        while True:
            raw=stream.readline(MAX_JSON+1)
            if not raw:return
            if len(raw)>MAX_JSON or not raw.endswith(b"\n"):raise ValueError("guest_frame_invalid")
            try: value=json.loads(raw)
            except (ValueError,RecursionError): continue
            if not probe.valid_guest(value,probe.clock_wall()):continue
            if previous:
                same=value["publisher_epoch"]==previous.get("publisher_epoch")
                if (same and value["sequence"]<=previous.get("sequence",0)
                        or not same and value["publisher_epoch"] in retired
                        or value["sampled_wall_ms"]<previous.get("sampled_wall_ms",0)):continue
                if not same:retired=(retired+[previous.get("publisher_epoch")])[-16:]
            write_json(directory,GUEST,value);previous=value


def host_watch(directory,guest_dir,task_sha,*,once=False,maintenance=False,host=None):
    directory=private_dir(directory);guest_dir=private_dir(guest_dir)
    native=host or probe.NativeWindows(task_sha)
    epoch=uuid.uuid4().hex;seq=0
    with Ledger(directory) as ledger:
        sup=Supervisor(ledger)
        while True:
            started=probe.clock_mono()
            observed=native.read()
            try: guest=read_json(guest_dir/GUEST)
            except (OSError,ValueError,RecursionError): guest=None
            seq+=1
            evidence=host_evidence(observed,guest,epoch,seq,wall_ms=probe.clock_wall(),
                                   monotonic_ms=probe.clock_mono(),remote_maintenance=maintenance)
            sup.observe(evidence)
            if once:return
            time.sleep(max(1,HOST_PERIOD-(probe.clock_mono()-started)/1000))


def demo(directory):
    """Deterministic executable demonstration; no native probes or OS actions."""
    epoch="1"*32;issuer=b"simulation-only-issuer-key-0000!" # 32 bytes
    if len(issuer)!=32: raise RuntimeError("simulation_key")
    owner="a"*64;target="b"*64
    with Ledger(directory) as ledger:
        s=Supervisor(ledger,"simulate",issuer_key=issuer)
        if s.state!=policy.initial(): raise ValueError("simulation_requires_new_directory")
        rr={k:"ready" for k in policy.DETAIL_ROLES};rr["lighting"]="failed";rr["rfid"]="not_required"
        def evidence(seq,ms,*,healthy=False):
            return policy.Evidence(epoch,seq,ms,1_800_000_000_000+ms,
                task="running",wsl="running",process="owned",api="ready" if healthy else "degraded",
                roles={**rr,**({"lighting":"ready"} if healthy else {})},sampled_age_ms=0,
                guest_epoch="2"*32,guest_seq=seq,owner_key=owner,generation=7,
                role_targets={"lighting":target},dispatcher_idle=True,dispatcher_exhausted=("lighting",),
                active_visit=False,urgent=False)
        for seq,ms in enumerate((1000,16000,31000),1): s.observe(evidence(seq,ms))
        lease=policy.RecoveryLease("pnp_restart_exact_role","lighting",target,owner,7,1,"3"*32,
            31000,36000,epoch,True,True,31000,False,False,True,True)
        witness=policy.signed_lease(lease,issuer)
        plan=s.observe(evidence(4,32000),witness)
        assert plan is not None
        assert s.simulate(plan,evidence(5,33000),witness,SimulatedExecutor(["simulated_ok"]))=="simulated_ok"
        assert s.state["phase"]=="verifying"
        s.observe(evidence(6,63000,healthy=True))
        s.observe(evidence(7,93000,healthy=True))
        if s.state["phase"]!="healthy": raise RuntimeError("simulation_verification")
        print("SIMULATION only: one reserved role action, two fresh healthy observations, recovered.")


def main(argv=None):
    parser=argparse.ArgumentParser(description="Clinical read-only healer supervisor; no actual recovery commands.")
    sub=parser.add_subparsers(dest="command")
    host=sub.add_parser("watch-host",help="Windows read-only native task/WSL and private guest receipt")
    host.add_argument("--state-dir",required=True,type=Path);host.add_argument("--guest-dir",required=True,type=Path)
    host.add_argument("--task-xml-sha256",required=True);host.add_argument("--once",action="store_true")
    host.add_argument("--remote-maintenance",action="store_true",help="Explicit observation-only maintenance marker")
    guest=sub.add_parser("watch-guest",help="Already-running enrolled WSL; no guest startup by host")
    out=guest.add_mutually_exclusive_group(required=True)
    out.add_argument("--receipt-dir",type=Path);out.add_argument("--stdout",action="store_true")
    guest.add_argument("--once",action="store_true")
    guest.add_argument("--rfid-not-required",action="store_true",help="Explicit enrolled guest-only profile")
    ingest=sub.add_parser("ingest-guest",help="Receive existing private local guest pipe, no new transport")
    ingest.add_argument("--receipt-dir",required=True,type=Path)
    child=sub.add_parser("guest-once",help=argparse.SUPPRESS)
    child.add_argument("--rfid-not-required",action="store_true")
    sim=sub.add_parser("simulate",help="Synthetic only; private blank directory")
    sim.add_argument("--state-dir",required=True,type=Path)
    args=parser.parse_args(argv)
    if not args.command:
        parser.print_help();return 0
    try:
        if args.command=="watch-host":
            host_watch(args.state_dir,args.guest_dir,args.task_xml_sha256,once=args.once,maintenance=args.remote_maintenance)
        elif args.command=="watch-guest":
            if os.name!="posix" or os.environ.get("WSL_DISTRO_NAME")!=probe.DISTRO: raise OSError("installed_wsl_required")
            guest_watch(args.receipt_dir,args.rfid_not_required,once=args.once)
        elif args.command=="ingest-guest":
            ingest_guest(args.receipt_dir,sys.stdin.buffer)
        elif args.command=="guest-once":
            print(json.dumps(guest_snapshot(args.rfid_not_required),separators=(",",":"),allow_nan=False))
        elif args.command=="simulate": demo(args.state_dir)
        return 0
    except KeyboardInterrupt:return 0
    except (OSError,ValueError,RuntimeError,KeyError,AttributeError,RecursionError):
        # Never output paths, exception raw content, credentials, IDs or HTTP bodies.
        print("Healer observation unavailable; no recovery action executed.",file=sys.stderr)
        return 2


if __name__=="__main__": raise SystemExit(main())
