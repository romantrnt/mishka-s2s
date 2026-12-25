"""Actual Clinical read-only probe adapters. No attach/start/stop/device commands.

Windows must not launch WSL to check it. A separately already-running guest
probe writes a bounded private receipt through an explicitly arranged transfer.
The receipt is diagnostic, NEVER a maintenance lease or device enrollment.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET

if __package__:
    from .healer_policy import DETAIL_ROLES, CHECKS, ROLE_VALUES, digest, integer, opaque
else:
    from healer_policy import DETAIL_ROLES, CHECKS, ROLE_VALUES, digest, integer, opaque

BOOT_TASK = "MISHKA-Clinical-Boot"
DISTRO = "Ubuntu-24.04"
ROOT = "/home/server/mishka-clinical"
MAX_BODY=2_000_000
MAX_NATIVE=256_000
GUEST_TTL_MS=45_000
GUEST_BUDGET_MS=12_000


def clock_wall(): return time.time_ns()//1_000_000
def clock_mono(): return time.monotonic_ns()//1_000_000


def _decode(raw):
    if raw.startswith((b"\xff\xfe",b"\xfe\xff")): return raw.decode("utf-16")
    if b"\0" in raw: return raw.decode("utf-16-le")
    try: return raw.decode("utf-8-sig")
    except UnicodeError: return raw.decode("oem")


def _run(argv,timeout=4):
    # All callers choose a fixed, absolute system executable + fixed read-only
    # arguments. No shell, no config interpolation into command strings.
    try:
        p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         timeout=timeout,check=False)
        return p.stdout if p.returncode==0 and len(p.stdout)<=MAX_NATIVE else None
    except (OSError,subprocess.SubprocessError):
        return None


def task_xml_identity(raw):
    """An enrollment digest is necessary but not sufficient: exact intended action."""
    try:
        if not isinstance(raw,bytes) or not 1<=len(raw)<=MAX_NATIVE: return None
        decoded=_decode(raw)
        if "<!DOCTYPE" in decoded.upper() or "<!ENTITY" in decoded.upper(): return None
        root=ET.fromstring(decoded)
        ns={"t":"http://schemas.microsoft.com/windows/2004/02/mit/task"}
        actions=root.find("t:Actions",ns)
        if actions is None or len(actions)!=1: return None
        exe=actions.find("t:Exec/t:Command",ns)
        args=actions.find("t:Exec/t:Arguments",ns)
        policy=root.find("t:Settings/t:MultipleInstancesPolicy",ns)
        if exe is None or args is None or policy is None: return None
        # The raw XML digest additionally pins the actual task principal and
        # every setting. This strict shape intentionally fails unknown wrappers.
        import ntpath
        if exe.text is None or ntpath.basename(exe.text.strip().strip('"')).lower()!="wsl.exe": return None
        if policy.text!="IgnoreNew": return None
        tokens=(args.text or "").split()
        valid=any(tokens==[dflag,DISTRO,uflag,"server",execflag,python,ROOT+"/deploy/clinical/boot.py","run"]
                  for dflag in ("-d","--distribution") for uflag in ("-u","--user")
                  for execflag in ("--exec","-e") for python in ("python3","/usr/bin/python3"))
        valid = valid or tokens==["-d",DISTRO,"-u","server","--",ROOT+"/.venv/bin/python","-B",ROOT+"/deploy/clinical/boot.py","run"]
        if not valid: return None
        principals=root.findall("t:Principals/t:Principal",ns)
        if len(principals)!=1 or principals[0].find("t:UserId",ns) is None: return None
        logon=principals[0].find("t:LogonType",ns)
        if logon is None or logon.text!="S4U": return None
        return hashlib.sha256(raw).hexdigest()
    except (ValueError,AttributeError,UnicodeError,LookupError,ET.ParseError):
        return None


def task_state(raw):
    try:
        if not isinstance(raw,bytes): return "unknown"
        rows=list(csv.reader(io.StringIO(_decode(raw))))
        found=[r for r in rows[1:] if len(r)>6 and r[1].lstrip("\\").casefold()==BOOT_TASK.casefold()]
        if len(found)!=1: return "unknown"
        value=found[0][3].strip().casefold()
        for result,labels in {"running":{"running","выполняется","работает"},
                              "ready":{"ready","готово","готов"},
                              "disabled":{"disabled","отключено","отключена"}}.items():
            if value in labels: return result
    except (UnicodeError,LookupError,ValueError,csv.Error):
        pass
    return "unknown"


def wsl_state(raw):
    try:
        if not isinstance(raw,bytes): return "unknown"
        lines=[l.strip() for l in _decode(raw).splitlines() if l.strip()]
        if DISTRO in lines: return "running" if lines.count(DISTRO)==1 else "unknown"
        if not lines or all(re.fullmatch(r"[a-zA-Z0-9._-]{1,128}",x) for x in lines): return "stopped"
        if lines in (["Windows Subsystem for Linux has no running distributions."],):
            return "stopped"
    except (UnicodeError,LookupError):
        pass
    return "unknown"


class NativeWindows:
    def __init__(self,task_sha,*,run=_run,system32=None):
        if not digest(task_sha): raise ValueError("missing_task_enrollment")
        self.enrolled=task_sha
        self.run=run
        # Actual CLI uses Windows itself, test injects a synthetic command seam.
        if system32 is None:
            if os.name!="nt": raise OSError("windows_required")
            system32=Path(os.environ["WINDIR"])/"System32"
        self.system32=Path(system32)
        if not self.system32.is_absolute(): raise ValueError("native_path_required")

    def read(self):
        sch=str(self.system32/"schtasks.exe"); wsl=str(self.system32/"wsl.exe")
        xml=self.run([sch,"/query","/tn",BOOT_TASK,"/xml"])
        sha=task_xml_identity(xml)
        if xml is None: task="unknown"
        elif sha!=self.enrolled: task="mismatch"
        else: task=task_state(self.run([sch,"/query","/tn",BOOT_TASK,"/fo","csv","/v"]))
        # Re-read complete task identity once after the state observation.
        if task in ("running","ready","disabled") and task_xml_identity(
                self.run([sch,"/query","/tn",BOOT_TASK,"/xml"]))!=self.enrolled:
            task="mismatch"
        state=wsl_state(self.run([wsl,"--list","--running","--quiet"]))
        return dict(task=task,wsl=state,boot_target_fingerprint=sha if task in ("running","ready","disabled") else None)


class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None


def local_get(path,token):
    if path not in ("/live","/stand/health"): raise ValueError("path_not_allowed")
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),LocalOnly)
    request=urllib.request.Request("http://127.0.0.1:18025"+path,headers={"x-stand-token":token})
    try:
        with client.open(request,timeout=2) as res:
            if res.status!=200: return "unreachable",None
            body=res.read(MAX_BODY+1)
            if len(body)>MAX_BODY: return "unreachable",None
            value=json.loads(body)
            return ("ok",value) if isinstance(value,dict) else ("unreachable",None)
    except urllib.error.HTTPError as error:
        with error:
            return ("auth_failed" if error.code in (401,403) else "unreachable"),None
    except (OSError,ValueError,RecursionError):
        return "unreachable",None


def _obj(value): return value if isinstance(value,dict) else {}
def _flag(value): return "ready" if value is True else "failed" if value is False else "unknown"


def project_health(h,rfid_optional=False):
    """Safe health projection only, no raw payload, IDs, strings, or logs."""
    if not isinstance(h,dict) or h.get("venue_context")!="clinical" or h.get("hardware_mode")!="physical":
        return None
    usb=_obj(h.get("usb_roles")); hid=_obj(h.get("hid")); light=_obj(h.get("lighting"))
    identity=_obj(h.get("identity")); session=_obj(h.get("session"))
    config=_obj(h.get("config"))
    # In the actual Clinical USB producer, the two extra managed-Max fields
    # are absent for guest-only configuration. The authenticated operational
    # config, NOT an absent/unknown RFID field or a CLI hint, establishes that
    # the reader is not necessary for anonymous admission.
    guest_only=(config.get("identity_mode")=="guest_only"
                and config.get("hardware_mode")=="physical"
                and h.get("mode") in ("clinical","exhibition")
                and config.get("mode")==h["mode"] and "identity" not in h)
    def role(name,value):
        seen=usb.get(name)
        if seen in ("missing_or_unapproved","ambiguous","interface_mismatch","card_missing","input_missing","output_missing","endpoint_unavailable"):
            return "failed"
        return value if seen=="present" else "unknown"
    capture=role("audio",_flag(h.get("audio_input_ready")))
    playback=role("audio",_flag(h.get("audio_output_ready")))
    audio="ready" if capture==playback=="ready" else "failed" if "failed" in (capture,playback) else "unknown"
    hs="ready" if hid.get("status")=="active" and hid.get("physical_ready") is True and hid.get("semantic_input_accepted") is True else (
        "failed" if hid.get("physical_ready") is False or hid.get("semantic_input_accepted") is False or hid.get("status") in
        ("device_unavailable","initial_level_unavailable","device_disconnected","input_desynchronized","reader_exception","dispatch_failure","stopped") else "unknown")
    ls="ready" if light.get("status") in ("available","active","ready") else "failed" if light.get("status")=="unavailable" else "unknown"
    rfid=role("rfid",_flag(identity.get("reader_ready")))
    if guest_only and rfid!="ready" and usb.get("rfid") in (None,"missing_or_unapproved","present"):
        # A guest-only source may have a physical reader present without any
        # managed identity provider. Not-required is not physical readiness.
        # The legacy rfid_optional hint cannot override actual config or
        # obscure an ambiguous/interface/endpoint fault.
        rfid="not_required"
    roles={"hid":role("hid",hs),"lighting":role("lighting",ls),"audio":audio,
           "capture":capture,"playback":playback,"rfid":rfid}
    # Canonical idle/down is NOT verified physical on-hook. No positive
    # evidence of clearance, no unknown -> false coercion.
    protected= (session.get("active") is True or h.get("handset")=="up"
                or isinstance(h.get("canonical_state"),str) and h["canonical_state"]!="idle")
    required_ready=all(roles[k]=="ready" for k in ("hid","lighting","audio","capture","playback"))
    # health_snapshot sets status=degraded on !runtime_admitted for the
    # physical USB branch, including guest-only (where software_runtime_usable
    # is intentionally omitted). Accept that exact producer contract, not
    # arbitrary old/malformed responses. Explicit False/null/non-bool denies.
    guest_usb_admitted=(guest_only and "software_runtime_usable" not in h
                        and h.get("phone_connected") is True
                        and all(usb.get(k)=="present" for k in ("hid","lighting","audio"))
                        and _obj(h.get("audio")).get("status")=="available"
                        and hid.get("status")=="active"
                        and light.get("status")=="available"
                        and h.get("audio_input_ready") is True and h.get("audio_output_ready") is True)
    admitted=(h.get("software_runtime_usable") is True or guest_usb_admitted)
    ready=(h.get("status")=="ready" and h.get("physical_hardware_ready") is True
           and ("phone_connected" not in h or h["phone_connected"] is True)
           and required_ready and admitted)
    return dict(api="ready" if ready else "degraded",
                roles=roles,active_visit=True if protected else None,
                generation=session.get("generation") if integer(session.get("generation")) else None)


def process_absent(boot_module,proc=Path("/proc")):
    """Narrow diagnostic absence, not an external restart interlock."""
    try:
        try:
            raw=(boot_module.ROOT/"physical.pid").read_text()
            if len(raw)>32 or not raw.strip().isdigit(): return False
            pid=int(raw.strip())
            if pid<=1 or (proc/str(pid)).exists(): return False
        except FileNotFoundError: pass
        boot_module.exclusive()
        for table in ("tcp","tcp6"):
            with (proc/"self/net"/table).open() as f:
                if "local_address" not in next(f,"").split(): return False
                for row in f:
                    c=row.split()
                    if len(c)<10:return False
                    if c[3]=="0A" and int(c[1].split(":")[1],16)==18025:return False
        return True
    except (OSError,ValueError,RuntimeError,IndexError,AttributeError):
        return False


def guest_probe(*,boot_module=None,get=local_get,rfid_optional=False,wall=clock_wall,mono=clock_mono):
    """One already-running WSL check. No /ready (it can change lifecycle)."""
    if boot_module is None:
        if os.name!="posix" or os.environ.get("WSL_DISTRO_NAME")!=DISTRO:
            raise OSError("installed_wsl_required")
        if __package__:
            from . import boot as boot_module
        else:
            import boot as boot_module
    neutral=dict(process="foreign_or_unproven",api="unknown",roles={k:"unknown" for k in DETAIL_ROLES},
                 owner_key=None,generation=None,active_visit=None)
    try:
        values=boot_module.profile()
        try: owner=boot_module._story_owner_id()
        except (RuntimeError,FileNotFoundError):
            return dict(neutral,process="absent") if process_absent(boot_module) else neutral
        # Digest of attested process start/network/listener, not a raw PID.
        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if not re.fullmatch(r"[a-f0-9-]{36}",boot_id): return neutral
        key=hashlib.sha256(json.dumps((boot_id,owner),separators=(",",":")).encode("ascii")).hexdigest()
    except (OSError,ValueError,RuntimeError,IndexError,KeyError,AttributeError):
        return neutral
    neutral.update(process="owned",owner_key=key)
    started=mono()
    try:
        verdict,live=get("/live",values["STAND_ACCESS_TOKEN"])
        if boot_module._story_owner_id()!=owner: return dict(neutral,process="foreign_or_unproven",owner_key=None)
        if verdict!="ok" or live.get("live") is not True:
            return dict(neutral,api=verdict if verdict in ("auth_failed","unreachable") else "unreachable")
        if mono()-started>GUEST_BUDGET_MS:
            return dict(neutral,api="unreachable")
        verdict,health=get("/stand/health",values["STAND_ACCESS_TOKEN"])
        if boot_module._story_owner_id()!=owner: return dict(neutral,process="foreign_or_unproven",owner_key=None)
        if verdict!="ok": return dict(neutral,api=verdict if verdict in ("auth_failed","unreachable") else "unknown")
        if mono()-started>GUEST_BUDGET_MS: return dict(neutral,api="unreachable")
        projected=project_health(health,rfid_optional)
        if projected is None: return dict(neutral,process="foreign_or_unproven",owner_key=None)
        return {**neutral,**projected}
    except (OSError,ValueError,RuntimeError,IndexError,KeyError,AttributeError,TypeError):
        return dict(neutral,process="foreign_or_unproven",api="unknown",owner_key=None)


def make_guest_receipt(result,epoch,seq,wall_ms,elapsed_ms):
    return dict(v=1,publisher_epoch=epoch,sequence=seq,sampled_wall_ms=wall_ms,
                elapsed_ms=elapsed_ms,**result)


def valid_guest(r,now_wall):
    if not isinstance(r,dict) or set(r)!={"v","publisher_epoch","sequence","sampled_wall_ms","elapsed_ms",
        "process","api","roles","owner_key","generation","active_visit"}: return False
    return (r["v"]==1 and opaque(r["publisher_epoch"]) and integer(r["sequence"],1)
            and integer(r["sampled_wall_ms"],1) and 0<=now_wall-r["sampled_wall_ms"]<=GUEST_TTL_MS
            and integer(r["elapsed_ms"],0,GUEST_BUDGET_MS)
            and r["process"] in CHECKS["process"] and r["api"] in CHECKS["api"]
            and isinstance(r["roles"],dict) and set(r["roles"])==set(DETAIL_ROLES)
            and all(x in ROLE_VALUES for x in r["roles"].values())
            and all(r["roles"][k]!="not_required" for k in DETAIL_ROLES if k!="rfid")
            and (digest(r["owner_key"]) if r["process"]=="owned" else r["owner_key"] is None)
            and (r["generation"] is None or integer(r["generation"]))
            and (r["active_visit"] is None or r["active_visit"] is True))
