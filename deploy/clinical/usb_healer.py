#!/usr/bin/env python3
"""Clinical exact-role healer prototype; observation/fixture simulation only.

Run on the host's Python with the isolated Clinical source tree. No mode in
this script can access devices or run a real Windows command. The only future
mutator will need a reviewed, enrolled host guardian and current dispatcher
lease, not an operator-supplied JSON file or a permissive command line flag.
"""
import argparse
from dataclasses import fields
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app.foundation.usb_healer import (
    Enrollment, HostObservation, RecoveryLease, RebindReceipt, RoleHealer,
    SyntheticWindowsExecutor, Plan, integer,
)

MAX_FIXTURE=65_536


def _pairs(pairs):
    out={}
    for key,value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key]=value
    return out


def _object(kind,value):
    if type(value) is not dict or set(value)!={f.name for f in fields(kind)}:
        raise ValueError("invalid bounded fixture object")
    return kind(**value)


def _read_fixture(path):
    with path.open("rb") as f:
        raw=f.read(MAX_FIXTURE+1)
    if len(raw)>MAX_FIXTURE:
        raise ValueError("oversized fixture")
    data=json.loads(raw,object_pairs_hook=_pairs)
    if type(data) is not dict or not set(data)<={
            "synthetic","enrollment","lease","observed","rechecked","now_mono_ms",
            "simulated_outcome","rebind","rebind_now_mono_ms"}:
        raise ValueError("invalid fixture")
    return data


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture",type=Path,help="local bounded private fixture; no authority")
    parser.add_argument("--simulate",action="store_true",help="execute only synthetic fixture command")
    options=parser.parse_args()
    if options.fixture is None:
        print(json.dumps(Plan("blocked","enrollment_unavailable",None).receipt(),sort_keys=True))
        return 2 if options.simulate else 0
    try:
        data=_read_fixture(options.fixture)
        if not integer(data.get("now_mono_ms")):
            raise ValueError("clock missing")
        now=data["now_mono_ms"]
        enrollment=_object(Enrollment,data["enrollment"]) if data.get("enrollment") is not None else None
        lease=_object(RecoveryLease,data["lease"]) if data.get("lease") is not None else None
        observed=_object(HostObservation,data["observed"]) if data.get("observed") is not None else None
        healer=RoleHealer()
        proposed=healer.plan(enrollment,lease,observed,now)
        response={"observation":proposed.receipt(),"commands_executed":0}
        if options.simulate:
            if data.get("synthetic") is not True:
                print(json.dumps({"error":"simulation_requires_synthetic_fixture","live_execution":False}))
                return 2
            check=_object(HostObservation,data["rechecked"])
            fake=SyntheticWindowsExecutor(data.get("simulated_outcome","completed"))
            result=healer.dispatch_simulated(enrollment,lease,observed,check,now,fake)
            response["synthetic_result"]=result.receipt()
            response["commands_executed"]=len(fake.calls)
            if data.get("rebind") is not None:
                if not integer(data.get("rebind_now_mono_ms")):
                    raise ValueError("rebind clock missing")
                receipt=_object(RebindReceipt,data["rebind"])
                response["synthetic_rebind"]=healer.complete_rebind(receipt,data["rebind_now_mono_ms"]).receipt()
            response["state"]=healer.status(getattr(enrollment,"role",None),
                                            data.get("rebind_now_mono_ms",now))
        # Never output instance, owner/claim, raw fixture, token, argv or host IP.
        print(json.dumps(response,sort_keys=True))
        return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        print(json.dumps({"error":"invalid_fixture","live_execution":False,"ready":False}))
        return 2

if __name__=="__main__":
    sys.exit(main())
