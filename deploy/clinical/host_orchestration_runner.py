"""Executable isolated observation replay and simulated fenced orchestration.

This runner deliberately cannot call a real native executor or enroll a
production guardian. It demonstrates atomic reservation, final independent
preflight, command result, verified handoff and crash reconciliation. Future
integration uses the existing single host dispatcher and its guardian, not a
second scheduled service.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys

if __package__:
    from . import host_orchestration as o, healer_supervisor as store
else:
    import host_orchestration as o
    import healer_supervisor as store

JOURNAL="host-orchestration-journal.json"
STATUS="host-orchestration-status.json"


class Journal:
    def __init__(self,path,mode):
        if mode not in ("observe","simulate"):raise ValueError("invalid_mode")
        self.path=store.private_dir(path);self.mode=mode;self.lock=None
    def __enter__(self):
        # Only isolated fixture directories. Never activate alongside the
        # existing installed healer/private ledger or duplicate its owner.
        if (self.path/store.JOURNAL).exists() or (self.path/store.STATUS).exists():raise ValueError("existing_healer_directory")
        self.lock=store.Ledger(self.path);self.lock.__enter__()
        return self
    def __exit__(self,*args):
        if self.lock:self.lock.__exit__(*args)
    def load(self):
        try:envelope=store.read_json(self.path/JOURNAL)
        except FileNotFoundError:
            if (self.path/STATUS).exists():raise ValueError("orchestration_journal_missing")
            return o.initial()
        if (not isinstance(envelope,dict) or set(envelope)!={"v","mode","state"} or envelope["v"]!=1
                or envelope["mode"]!=self.mode or not o.valid_state(envelope["state"])):
            raise ValueError("orchestration_journal_invalid")
        return envelope["state"]
    def persist(self,state,e):
        if not o.valid_state(state):raise ValueError("orchestration_journal_invalid")
        snapshot=o.status(state,e,self.mode)
        # Write-ahead reservation and action preflight before projecting.
        store.write_json(self.path,JOURNAL,dict(v=1,mode=self.mode,state=state))
        store.write_json(self.path,STATUS,snapshot)


class SimulatedExecutor:
    def __init__(self,outcomes):
        self.outcomes=list(outcomes);self.actions=[]
        if any(x not in ("simulated_native_ok","simulated_wsl_ok","simulated_failed","simulated_uncertain") for x in self.outcomes):
            raise ValueError("invalid_simulation_outcome")
    def execute(self,reservation):
        # Exact closed action token only, no arbitrary command/subprocess.
        action=reservation["action"]
        if action not in o.ACTIONS:raise ValueError("unsupported_action")
        self.actions.append(action)
        return self.outcomes.pop(0) if self.outcomes else "simulated_uncertain"


class Runner:
    def __init__(self,journal,enrollment=o.Enrollment(),key=None):
        self.journal=journal;self.mode=journal.mode;self.state=journal.load()
        if self.mode=="observe":
            if enrollment.enabled or key is not None:raise ValueError("observe_no_authority")
            self.enrollment=o.Enrollment();self.key=None
        elif not o._key_ok(enrollment,key):raise ValueError("simulation_key_required")
        else:self.enrollment=enrollment;self.key=key
        self.last=None
    def _save(self,state,e):
        self.journal.persist(state,e);self.state=state;self.last=e
    def observe(self,e,witness=None):
        s,p=o.step(self.state,e,self.enrollment,witness if self.mode=="simulate" else None,self.key)
        if s!=self.state:self._save(s,e)
        return p
    def attempt(self,plan,second,second_witness,third,third_witness,executor):
        if self.mode!="simulate" or type(executor) is not SimulatedExecutor:raise ValueError("real_execution_unavailable")
        s,reservation=o.reserve(self.state,plan,second,self.enrollment,second_witness,self.key)
        if s!=self.state:self._save(s,second)
        if not reservation:return None
        # Reservation is already persisted before the independent third proof.
        checked,ok=o.final_preflight(self.state,reservation,third,self.enrollment,third_witness,self.key)
        if ok:
            self._save(checked,third)
            try:result=executor.execute(reservation)
            except Exception:result="simulated_uncertain"
            finished=o.finish(self.state,reservation,third,result)
            if finished==self.state:
                # A simulator's wrong action outcome is uncertainty, not success.
                result="simulated_uncertain";finished=o.finish(self.state,reservation,third,result)
            self._save(finished,third)
            return result
        # Preserve a new valid protected/negative observation and don't replay
        # an already spent reservation. Invalid observation never refreshes status.
        if o.evidence_valid(third) and third.sample_seq>self.state["sample_seq"] and third.host_epoch==self.state["epoch"]:
            s,_=o.step(self.state,third,self.enrollment,None,self.key)
            self._save(s,third)
        current=self.last
        if current is None:raise ValueError("reservation_evidence_missing")
        finished=o.finish(self.state,reservation,current,"blocked_after_reservation")
        self._save(finished,current)
        return "blocked_after_reservation"


def demo(path):
    """Entirely synthetic isolated qualified hypothetical fence, not current stand."""
    epoch="1"*32;target="a"*64;owner="b"*64;fence="c"*64;key=b"s"*32
    en=o.Enrollment(target,"d"*64,hashlib.sha256(key).hexdigest(),True,True)
    base_wall=1_800_000_000_000
    def fact(value,ms):return o.Fact(value,ms)
    def evidence(seq,ms,*,returned=False):
        roles=tuple(o.RoleObservation(r,fact("present" if returned else "missing",ms),fact("unknown",ms),
                         1 if returned else 0,0,0,True,hashlib.sha256(r.encode()).hexdigest()) for r in o.CHAIN)
        branch=o.BranchObservation(ms,target,True,True,0 if returned else 1,0 if returned else 1,
                  None if returned else 43,True,True,0,0,0,returned,o.CHAIN,returned,returned)
        f=o.FenceObservation(ms,epoch,1,1,fence,owner,True,True,True,True,True,True,True,None,0)
        return o.HostEvidence(epoch,seq,ms,base_wall+ms,windows=fact("alive",ms),usbipd=fact("reachable",ms),
            wsl_listed=fact("running",ms),wsl_shell=fact("unresponsive",ms),guest=fact("timeout",ms),core=fact("unknown",ms),
            api=fact("timeout",ms),observer=fact("fresh",ms),power=fact("verified",ms),visit=fact("unknown",ms),
            boot_task=fact("running",ms),observer_task=fact("ready",ms),boot_retry_policy=fact("bounded_3x1m",ms),
            roles=roles,branch=branch,fence=f)
    def witness(seq,ms):
        lease=o.HostRecoveryLease("native_upstream_reenumerate",target,epoch,1,1,owner,"2"*32,ms,ms+5_000,seq,
            fence,True,True,True,True,True,True,False,True,True,None,None,False,False,None,None,True,True,True,True,False,True,None,0)
        return o.sign_host_lease(lease,key)
    with Journal(path,"simulate") as journal:
        runner=Runner(journal,en,key)
        if runner.state!=o.initial():raise ValueError("simulation_requires_new_directory")
        for seq,ms in enumerate((1000,16000,31000),1):runner.observe(evidence(seq,ms))
        plan=runner.observe(evidence(4,32000),witness(4,32000))
        if not plan:raise ValueError("simulation_plan_missing")
        outcome=runner.attempt(plan,evidence(5,33000),witness(5,33000),
                               evidence(6,34000),witness(6,34000),SimulatedExecutor(["simulated_native_ok"]))
        if outcome!="simulated_native_ok":raise ValueError("simulation_outcome")
        for seq,ms in ((7,36000),(8,41000)):runner.observe(evidence(seq,ms,returned=True))
        if runner.state["incident"]["native_enumeration"]!="observed":raise ValueError("simulation_enum_unverified")
        print("SIMULATION only: one exact native enumeration reservation, final fresh preflight, two native samples; WSL/guest still unavailable, no attach or admission.")


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action");p=sub.add_parser("simulate");p.add_argument("--state-dir",required=True,type=Path)
    a=parser.parse_args(argv)
    if a.action is None:parser.print_help();return 0
    try:demo(a.state_dir);return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        print("Host orchestration simulation unavailable; no native action executed.",file=sys.stderr);return 2


if __name__=="__main__":raise SystemExit(main())
