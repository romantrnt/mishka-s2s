"""Actual XML parser, private file transactions and sealed observer fixture.
No native task registration, live WSL, network or USB action.
"""
import base64
import configparser
import copy
import hashlib
import json
from pathlib import Path, PureWindowsPath
import sys
import xml.etree.ElementTree as ET
from types import SimpleNamespace
import pytest

from deploy.clinical import healer_windows_launch as w
from deploy.clinical import healer_supervisor as real_supervisor

ROOT=r"C:\Users\Synthetic User\.mishka-clinical-healer"
PROFILE=r"C:\Users\Synthetic User"
PYTHON=r"C:\Program Files\Python313\python.exe"
SID="S-1-5-21-1-2-3-1001"
BOOT_XML=b'''<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<Principals><Principal><UserId>synthetic</UserId><LogonType>S4U</LogonType></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy></Settings>
<Actions><Exec><Command>C:\\Windows\\System32\\wsl.exe</Command><Arguments>-d Ubuntu-24.04 -u server -- /home/server/mishka-clinical/.venv/bin/python -B /home/server/mishka-clinical/deploy/clinical/boot.py run</Arguments></Exec></Actions></Task>'''
BOOT_SHA=w.sha(BOOT_XML)
N={"t":w.NS}


class FS:
    def __init__(self,tmp):self.tmp=tmp;self.denied=set()
    def path(self,v):return self.tmp.joinpath(*PureWindowsPath(w.native_path(v)).parts[1:])
    def private(self,v,owner,native):
        p=self.path(v)
        return v not in self.denied and p.is_dir() and p.stat().st_mode&0o077==0 and native.acl(p,owner)
    def parent_anchor(self,v,owner,native,kind="profile"):
        p=self.tmp if kind=="drive_root" else self.path(v)
        return p.is_dir() and native.parent_anchor(p,owner,kind)
    def pinned_file(self,v,expected,owner,native,*,private=True,max_bytes=w.MAX):
        raw=w.read_bytes(self.path(v),max_bytes)
        return raw if w.sha(raw)==expected and native.native_sha(self.path(v))==expected and (not private or native.acl(self.path(v),owner)) else None


class Native:
    def __init__(self):
        self.calls=[];self.user=SID;self.nonadmin=True;self.userprofile=PROFILE
        self.boot=BOOT_XML;self.prior=("absent",None);self.acl_good=True;self.drives_good=True;self.anchor_good=True;self.ancestor_good=True;self.drive_anchor_good=True
    def identity(self):return self.user
    def limited(self):return self.nonadmin
    def profile(self):return self.userprofile
    def local_drive(self,v):return self.drives_good
    def acl(self,*_):return self.acl_good
    def parent_anchor(self,path,owner,kind="profile"):
        return {"profile":self.anchor_good,"ancestor":self.ancestor_good,"drive_root":self.drive_anchor_good}[kind]
    def native_sha(self,p):return w.sha(Path(p).read_bytes())
    def boot_xml(self):self.calls.append("query-boot");return self.boot
    def observer(self):self.calls.append("query-observer");return self.prior


@pytest.fixture
def fixture(tmp_path):
    fs=FS(tmp_path);native=Native()
    source=fs.path(w.child(ROOT,"source"));source.mkdir(parents=True,mode=0o700)
    fs.path(ROOT).chmod(0o700);fs.path(PROFILE).chmod(0o700)
    for name in ("state","guest","plan"):fs.path(w.child(ROOT,name)).mkdir(mode=0o700)
    current=Path(w.__file__).parent
    for name in (*w.FILES,w.LAUNCHER):
        p=source/name;p.write_bytes((current/name).read_bytes());p.chmod(0o600)
    python=fs.path(PYTHON);python.parent.mkdir(parents=True);python.write_bytes(b"synthetic pinned native Python executable")
    m=w.canonical_manifest(ROOT,PYTHON,SID,BOOT_SHA,w.sha((source/w.LAUNCHER).read_bytes()),w.sha(python.read_bytes()))
    yield m,native,fs
    # The real CLI plan/run are separate isolated processes; in-process
    # fixture explicitly drops only the three tested source module adapters.
    for name in ("healer_policy","healer_probe","healer_supervisor"):sys.modules.pop(name,None)


def test_actual_xml_parser_startup_identity_and_exact_command(fixture):
    m,_,_=fixture
    raw=w.task_xml(m);assert w.identical_plan(raw,m)
    tree=ET.fromstring(raw)
    assert tree.attrib=={"version":"1.2"}
    assert tree.findtext("t:RegistrationInfo/t:URI",namespaces=N)=="\\"+w.TASK
    triggers=tree.find("t:Triggers",N)
    assert [r.tag.split("}")[-1] for r in triggers]==["BootTrigger","LogonTrigger"]
    # The Microsoft XSD triggerBaseType has a separate default PT72H
    # ExecutionTimeLimit, before the trigger-specific extension fields.
    assert [c.tag.split("}")[-1] for c in triggers[0]]==["Enabled","ExecutionTimeLimit","Delay"]
    assert [c.tag.split("}")[-1] for c in triggers[1]]==["Enabled","ExecutionTimeLimit","UserId","Delay"]
    assert all(t.findtext("t:ExecutionTimeLimit",namespaces=N)=="PT0S" for t in triggers)
    assert triggers[0].findtext("t:Delay",namespaces=N)=="PT20S"
    assert triggers[1].findtext("t:UserId",namespaces=N)==SID
    assert len(tree.findall(".//t:Repetition",N))==0
    principal=tree.find("t:Principals/t:Principal",N)
    assert principal.findtext("t:LogonType",namespaces=N)=="S4U"
    assert principal.findtext("t:RunLevel",namespaces=N)=="LeastPrivilege"
    settings=tree.find("t:Settings",N)
    assert settings.findtext("t:MultipleInstancesPolicy",namespaces=N)=="IgnoreNew"
    assert settings.findtext("t:ExecutionTimeLimit",namespaces=N)=="PT0S"
    assert settings.findtext("t:RestartOnFailure/t:Count",namespaces=N)=="3"
    assert settings.findtext("t:RestartOnFailure/t:Interval",namespaces=N)=="PT1M"
    assert settings.findtext("t:RunOnlyIfNetworkAvailable",namespaces=N)=="false"
    assert settings.findtext("t:WakeToRun",namespaces=N)=="false"
    action=tree.find("t:Actions/t:Exec",N)
    assert action.findtext("t:Command",namespaces=N)==PYTHON
    args=action.findtext("t:Arguments",namespaces=N)
    assert args.startswith('-I -B "') and " run --manifest " in args
    assert args.endswith(w.sha(w.manifest_bytes(m)))
    assert all(x not in args for x in (" --exec ","/Create","--install","--token","--password"))
    assert action.findtext("t:WorkingDirectory",namespaces=N)==m["source_dir"]


@pytest.mark.parametrize("old,new",[
 ("LeastPrivilege","HighestAvailable"),("S4U","Password"),("IgnoreNew","Parallel"),
 ("PT0S","PT1H"),("PT1M","PT1S"),("<Count>3</Count>","<Count>99</Count>"),
 ("<BootTrigger>","<TimeTrigger>"),("<LogonTrigger>","<SessionStateChangeTrigger>"),
 ("<Enabled>true</Enabled>","<Enabled>false</Enabled>"),("HealerObserver","OtherObserver"),
 ("MISHKA Clinical outer","Other outer"),("python.exe","cmd.exe"),(" -B "," -E "),
 ("run --manifest","install --manifest"),("MISHKA-Clinical-Healer-Observe","MISHKA-Clinical-Boot")
])
def test_altered_native_task_is_not_owned(fixture,old,new):
    m,_,_=fixture
    txt=w.task_xml(m).decode("utf-16")
    assert old in txt
    changed=txt.replace(old,new,1).encode("utf-16")
    assert not w.identical_plan(changed,m)


def test_extra_action_trigger_or_elevation_field_rejected(fixture):
    m,_,_=fixture
    for path,tag,value in (("t:Actions","Exec",None),("t:Triggers","BootTrigger",None),
                           ("t:Principals/t:Principal","RequiredPrivileges",None),
                           ("t:Settings","UseUnifiedSchedulingEngine","true")):
        tree=ET.fromstring(w.task_xml(m));node=tree.find(path,N)
        child=ET.SubElement(node,"{"+w.NS+"}"+tag);child.text=value
        if tag=="Exec":ET.SubElement(child,"{"+w.NS+"}Command").text="cmd.exe"
        assert not w.identical_plan(ET.tostring(tree,encoding="utf-16"),m)
    assert not w.identical_plan(b'<!DOCTYPE Task [<!ENTITY x "x">]><Task>&x;</Task>',m)


@pytest.mark.parametrize("path",[
 r"\\server\share\folder",r"C:relative",r"C:\Users\Synthetic\..\x",r"C:\x\folder.",
 r"C:\x\CON",r"C:\Users\a%TEMP%",r"C:\x:stream",r"C:/Users/test","C:\\x\\",
 r"\\?\C:\Users\x",r"C:\x\bad\..\y",r"C:\x\nul.txt"
])
def test_noncanonical_path_denied(path):
    with pytest.raises(ValueError):w.native_path(path)


@pytest.mark.parametrize("changes",[
 {"mode":"simulate"},{"task":w.BOOT},{"boot_task":w.TASK},{"source_dir":r"C:\evil"},
 {"guest_dir":r"C:\Users\Synthetic User\Documents"},{"root":r"C:\Users\Other\.mishka-clinical-healer"},
 {"owner_sid":"S-1-5-18"},{"source_sha256":{}},{"python":r"C:\Program Files\WindowsApps\python.exe"},
 {"remote_maintenance":"true"},{"unknown_field":7},
])
def test_manifest_cannot_change_observer_scope(fixture,changes):
    m,_,_=fixture
    assert not w.valid_manifest({**m,**changes})


def test_real_source_plan_writes_only_exact_artifacts_and_matches_fake_scheduler(fixture):
    m,n,fs=fixture
    result=w.plan(m,n,fs)
    assert result["plan_generated"] and not result["task_installed"] and not result["live_recovery_available"]
    assert n.calls==["query-boot","query-observer"]
    plan=fs.path(m["plan_dir"])
    assert {p.name for p in plan.iterdir()}=={w.MANIFEST,w.XML}
    assert w.sha((plan/w.MANIFEST).read_bytes())==result["manifest_sha256"]
    assert w.sha((plan/w.XML).read_bytes())==result["xml_sha256"]
    assert w.identical_plan((plan/w.XML).read_bytes(),m)
    assert not list(fs.path(m["state_dir"]).iterdir())
    # Mimic a native scheduler's exact import/export without registration.
    n.prior=("present",(plan/w.XML).read_bytes())
    for name in ("healer_policy","healer_probe","healer_supervisor"):sys.modules.pop(name,None)
    again=w.plan(m,n,fs)
    assert again["existing_task"]=="present" and again["xml_sha256"]==result["xml_sha256"]


@pytest.mark.parametrize("fault",["wrong_sid","elevated","wrong_profile","bad_acl","bad_profile_anchor","bad_ancestor_anchor","bad_drive_anchor","mapped_drive","bad_private_dir","changed_source","bad_python","boot_changed","foreign_observer","observer_unknown"])
def test_bad_enrollment_never_writes_plan(fixture,fault):
    m,n,fs=fixture
    if fault=="wrong_sid":n.user=SID+"1"
    if fault=="elevated":n.nonadmin=False
    if fault=="wrong_profile":n.userprofile=r"C:\Users\Other"
    if fault=="bad_acl":n.acl_good=False
    if fault=="bad_profile_anchor":n.anchor_good=False
    if fault=="bad_ancestor_anchor":n.ancestor_good=False
    if fault=="bad_drive_anchor":n.drive_anchor_good=False
    if fault=="mapped_drive":n.drives_good=False
    if fault=="bad_private_dir":fs.denied.add(m["guest_dir"])
    if fault=="changed_source":fs.path(w.child(m["source_dir"],"healer_policy.py")).write_bytes(b"tampered")
    if fault=="bad_python":fs.path(m["python"]).write_bytes(b"changed")
    if fault=="boot_changed":n.boot=BOOT_XML.replace(b"boot.py run",b"boot.py verify")
    if fault=="foreign_observer":n.prior=("present",b"<Task/>")
    if fault=="observer_unknown":n.prior=("unknown",None)
    with pytest.raises(ValueError):w.plan(m,n,fs)
    assert not list(fs.path(m["plan_dir"]).iterdir())
    assert not list(fs.path(m["state_dir"]).iterdir())


def write_manifest(m,fs):
    path=w.child(m["plan_dir"],w.MANIFEST);raw=w.manifest_bytes(m)
    fs.path(path).write_bytes(raw);fs.path(path).chmod(0o600);return path,w.sha(raw)


def test_real_supervisor_loop_enters_and_escalates_missing_guest_with_no_boot_gate(fixture,monkeypatch):
    m,n,fs=fixture;path,digest=write_manifest(m,fs)
    n.boot=None # Core task/guest channel unavailable; launcher must still run.
    ts=[1000];counter=[0]
    def fake_sleep(_):
        counter[0]+=1
        if counter[0]>=3:raise KeyboardInterrupt
        ts[0]+=30000
    monkeypatch.setattr(real_supervisor.probe,"clock_mono",lambda:ts[0])
    monkeypatch.setattr(real_supervisor.probe,"clock_wall",lambda:1_800_000_000_000+ts[0])
    monkeypatch.setattr(real_supervisor.time,"sleep",fake_sleep)
    host=SimpleNamespace(read=lambda:dict(task="unknown",wsl="unknown",boot_target_fingerprint=None))
    def loader(raw,source):
        assert set(raw)=={*w.FILES,w.LAUNCHER}
        return SimpleNamespace(host_watch=lambda state,guest,sha,**kw:real_supervisor.host_watch(state,guest,sha,host=host,**kw)),None
    w.run_manifest(m,digest,path,n,fs,load=loader)
    status=real_supervisor.read_json(fs.path(m["state_dir"])/real_supervisor.STATUS)
    assert status["phase"]=="escalated" and status["reason"]=="probe_stale"
    assert status["checks"]["api"]=="unknown"
    assert status["incident"]["attempts"]==0 and status["mode"]=="observe"
    launch=w.unique_json((fs.path(m["state_dir"])/w.LAUNCH_STATE).read_bytes())
    assert launch["phase"]=="exited" and w._valid_launch_receipt(launch)
    assert n.calls==[] # runtime does not make Boot availability a launch gate


def test_actual_corrupted_supervisor_journal_stays_closed_and_launcher_reports(fixture):
    m,n,fs=fixture;path,digest=write_manifest(m,fs)
    state=fs.path(m["state_dir"]);bad=b'{"v":1,"v":1}'
    p=state/real_supervisor.JOURNAL;p.write_bytes(bad);p.chmod(0o600)
    host=SimpleNamespace(read=lambda:dict(task="unknown",wsl="unknown",boot_target_fingerprint=None))
    def loader(*_):return SimpleNamespace(host_watch=lambda state,guest,sha,**kw:real_supervisor.host_watch(state,guest,sha,host=host,**kw)),None
    with pytest.raises(ValueError):w.run_manifest(m,digest,path,n,fs,load=loader,once=True)
    assert p.read_bytes()==bad
    launch=w.unique_json((state/w.LAUNCH_STATE).read_bytes())
    assert launch["phase"]=="blocked" and launch["reason"]=="observer_unavailable"
    assert not (state/real_supervisor.STATUS).exists()


def test_runtime_tampered_manifest_and_source_denied_before_load(fixture):
    m,n,fs=fixture;path,digest=write_manifest(m,fs)
    def forbidden(*_):pytest.fail("loaded unverified source")
    for bad in ("a"*64,"not-a-digest"):
        with pytest.raises(ValueError):w.run_manifest(m,bad,path,n,fs,load=forbidden,once=True)
    fs.path(w.child(m["source_dir"],"healer_probe.py")).write_bytes(b"changed")
    with pytest.raises(ValueError):w.run_manifest(m,digest,path,n,fs,load=forbidden,once=True)
    assert not list(fs.path(m["state_dir"]).iterdir())


def test_duplicate_launch_lock_and_bounded_receipt_no_readiness(fixture):
    m,_,fs=fixture;state=fs.path(m["state_dir"])
    with w.LauncherLock(state):
        with pytest.raises(OSError):
            with w.LauncherLock(state):pass
        for i in range(50):
            r=w.launch_receipt(state,"running","observe_loop_entered",now=lambda:1000+i)
    assert len(r["recent"])==8 and w._valid_launch_receipt(r)
    assert "ready" not in json.dumps(r) and "owner_sid" not in json.dumps(r)
    assert (state/w.LAUNCH_STATE).stat().st_size<2000


def test_manifest_remote_maintenance_exact_only(fixture):
    m,n,fs=fixture
    configured=w.canonical_manifest(ROOT,PYTHON,SID,BOOT_SHA,m["launcher_sha256"],m["python_sha256"],True)
    path,digest=write_manifest(configured,fs);seen=[]
    def loader(*_):
        return SimpleNamespace(host_watch=lambda *a,**kw:seen.append(kw)),None
    w.run_manifest(configured,digest,path,n,fs,load=loader,once=True)
    assert seen==[{"once":True,"maintenance":True}]


def test_native_readonly_command_adapter_with_exact_local_fake_scheduler(tmp_path):
    calls=[]
    def runner(argv,**kw):
        calls.append((argv,kw))
        if argv[0].endswith("whoami.exe"):return ('"workstation\\user","'+SID+'"\n').encode()
        if argv[0].endswith("schtasks.exe"):
            assert argv[1:]==["/query","/tn",w.BOOT,"/xml"];return BOOT_XML
        if argv[0].endswith("certutil.exe"):
            assert argv[1]=="-hashfile" and argv[-1]=="SHA256";return ("SHA256 hash\n"+"a"*64+"\n").encode()
        assert argv[0].endswith("powershell.exe")
        script=base64.b64decode(argv[-1]).decode("utf-16-le")
        if script==w.ACL_SCRIPT:
            assert kw["env"]["MISHKA_HEALER_ACL_SID"]==SID
            return b"private"
        if script==w.QUERY_SCRIPT:
            assert "GetFolder('\\')" in script and ".GetTask('MISHKA-Clinical-Healer-Observe')" in script
            return b"absent"
        if "GetFolderPath" in script:return PROFILE.encode()
        pytest.fail("unexpected native command")
    native=w.Native(run=runner,system32=tmp_path)
    assert native.identity()==SID and native.boot_xml()==BOOT_XML
    assert native.native_sha(tmp_path/"file")=="a"*64 and native.acl(tmp_path,SID)
    assert native.profile()==PROFILE and native.observer()==("absent",None)
    assert len(calls)==6 and all(not any(x.lower() in ("/create","/run","/end","/delete","--exec") for x in argv) for argv,_ in calls)


def test_guest_proposed_unit_is_independent_and_no_wsl_start():
    current=Path(w.__file__).parent
    config=configparser.ConfigParser(interpolation=None,strict=True)
    config.read(current/"healer-guest-observe.service.example")
    service=config["Service"];unit=config["Unit"]
    assert service["User"]=="server" and service["NoNewPrivileges"]=="true"
    assert "watch-guest --receipt-dir" in service["ExecStart"] and "wsl.exe" not in service["ExecStart"]
    assert unit["StartLimitBurst"]=="3" and service["Restart"]=="on-failure"
    assert service["StandardOutput"]==service["StandardError"]=="null"
    assert "MISHKA-Clinical-Boot" not in unit.get("After","")
    contract=json.loads((current/"healer_guest_observe_contract.json").read_text())
    assert not contract["installed"] and not contract["can_start_wsl"] and contract["source_sha256"]==w.FILES


def test_actual_observer_crash_then_restart_never_reuses_previous_ready(fixture,monkeypatch):
    m,n,fs=fixture;path,digest=write_manifest(m,fs);state=fs.path(m["state_dir"])
    guest=fs.path(m["guest_dir"]);counter=[0];clock=[1000]
    monkeypatch.setattr(real_supervisor.probe,"clock_mono",lambda:clock[0])
    monkeypatch.setattr(real_supervisor.probe,"clock_wall",lambda:1_800_000_000_000+clock[0])
    # The first owner dies after one real status write; no retry or state reset.
    host=SimpleNamespace(read=lambda:dict(task="running",wsl="running",boot_target_fingerprint=BOOT_SHA))
    def sleep_then_crash(_):raise OSError("synthetic loop failure")
    monkeypatch.setattr(real_supervisor.time,"sleep",sleep_then_crash)
    def loader(*_):return SimpleNamespace(host_watch=lambda state,guest,sha,**kw:real_supervisor.host_watch(state,guest,sha,host=host,**kw)),None
    with pytest.raises(OSError):w.run_manifest(m,digest,path,n,fs,load=loader)
    old=real_supervisor.read_json(state/real_supervisor.STATUS)
    assert old["mode"]=="observe" and old["phase"]=="unknown"
    assert w.unique_json((state/w.LAUNCH_STATE).read_bytes())["phase"]=="blocked"
    clock[0]+=30000
    w.run_manifest(m,digest,path,n,fs,load=loader,once=True)
    after=real_supervisor.read_json(state/real_supervisor.STATUS)
    assert after["supervisor_epoch"]!=old["supervisor_epoch"]
    assert after["reason"]=="clock_changed" and after["phase"]=="unknown"
    assert after["incident"]["attempts"]==0 and after["sequence"]>old["sequence"]
    assert after["checks"]["api"]=="unknown"


def parent_acl(**kw):
    return {"v":1,"kind":"profile","owner_trusted":True,"directory":True,"reparse":False,"dacl_present":True,
            "rules":[{"trusted":True,"access":"allow","flags":0,"mask":0x1f01ff},
                     {"trusted":False,"access":"allow","flags":0,"mask":0x100020}],**kw}


def test_trusted_system_owned_existing_profile_allows_outsider_traverse_but_not_private_child_override(fixture):
    # Native owner may be SYSTEM/Administrators/current SID; native script
    # returns only trusted boolean, never raw owner identities.
    m,n,fs=fixture
    assert w.parent_anchor_report_valid(parent_acl())
    # A successfully verified parent does not weaken dedicated child checks.
    n.anchor_good=True;n.acl_good=False
    with pytest.raises(ValueError,match="private_directory_unverified"):w.verify_files(m,n,fs)


@pytest.mark.parametrize("mask",[0x2,0x4,0x10,0x40,0x100,0x10000,0x40000,0x80000,
                                     0x40000000,0x10000000,0x20000000,0x80000000,0x1f01ff,0x02000000])
@pytest.mark.parametrize("flags",[0,16,1,2,17,18])
def test_parent_outsider_applicable_mutation_generic_or_unknown_denied(mask,flags):
    h=parent_acl();h["rules"][1]["mask"]=mask|0x100020;h["rules"][1]["flags"]=flags
    assert not w.parent_anchor_report_valid(h)


def test_parent_inherit_only_not_applicable_but_direct_inherited_read_ok():
    h=parent_acl();h["rules"][1]["flags"]=8|1;h["rules"][1]["mask"]=0x40000000
    assert w.parent_anchor_report_valid(h)
    h["rules"][1]["flags"]=16;h["rules"][1]["mask"]=w.ANCHOR_READ_MASK
    assert w.parent_anchor_report_valid(h)
    h["rules"][1]["flags"]=8 # invalid inherit-only without inheritance target
    assert not w.parent_anchor_report_valid(h)


@pytest.mark.parametrize("changes",[{"owner_trusted":False},{"owner_trusted":None},{"directory":False},
    {"reparse":True},{"dacl_present":False},{"rules":[]},{"rules":None},{"v":2},
    {"rules":[{"trusted":False,"access":"unknown","flags":0,"mask":0}]},
    {"rules":[{"trusted":False,"access":"allow","flags":128,"mask":0}]},
    {"rules":[{"trusted":False,"access":"allow","flags":0,"mask":-1}]},
    {"rules":[{"trusted":False,"access":"allow","flags":0,"mask":True}]}])
def test_parent_unknown_owner_reparse_dacl_and_acl_schema_fail_closed(changes):
    assert not w.parent_anchor_report_valid(parent_acl(**changes))


def test_native_parent_anchor_is_read_only_sanitized_raw_dacl_query(tmp_path):
    captured=[]
    def runner(argv,**kw):
        captured.append((argv,kw))
        script=base64.b64decode(argv[-1]).decode("utf-16-le")
        assert script==w.ANCHOR_ACL_SCRIPT and "RawSecurityDescriptor" in script and "CommonAce" in script
        assert "Get-Acl" in script and "Set-Acl" not in script
        assert kw["env"]["MISHKA_HEALER_ACL_SID"]==SID
        return json.dumps(parent_acl()).encode()
    native=w.Native(run=runner,system32=tmp_path)
    assert native.parent_anchor(tmp_path,SID)
    assert len(captured)==1 and captured[0][0][1:4]==["-NoProfile","-NonInteractive","-EncodedCommand"]


def test_drive_root_specific_sibling_directory_creation_is_not_existing_path_mutation():
    h=parent_acl(kind="drive_root");h["rules"][1]["mask"]=w.ANCHOR_READ_MASK|0x4
    assert w.parent_anchor_report_valid(h,"drive_root")
    assert not w.parent_anchor_report_valid(h,"profile")
    h["kind"]="ancestor"
    assert not w.parent_anchor_report_valid(h,"ancestor")
    h["kind"]="drive_root"
    for forbidden in (0x2,0x10,0x40,0x100,0x10000,0x40000,0x80000,0x40000000,0x10000000):
        h["rules"][1]["mask"]=w.ANCHOR_READ_MASK|0x4|forbidden
        assert not w.parent_anchor_report_valid(h,"drive_root")
    h["owner_trusted"]=False
    assert not w.parent_anchor_report_valid(h,"drive_root")


def test_native_anchor_drive_root_has_separate_trusted_installer_scope(tmp_path):
    captured=[]
    def runner(argv,**kw):
        script=base64.b64decode(argv[-1]).decode("utf-16-le")
        assert script==w.ANCHOR_ACL_SCRIPT and "TrustedInstaller" in script
        assert kw["env"]["MISHKA_HEALER_ANCHOR_KIND"]=="drive_root"
        h=parent_acl(kind="drive_root");h["rules"][1]["mask"]|=4
        captured.append(1)
        return json.dumps(h).encode()
    native=w.Native(run=runner,system32=tmp_path)
    assert native.parent_anchor(tmp_path,SID,"drive_root") and captured==[1]


@pytest.mark.parametrize("scope",["BootTrigger","LogonTrigger","Settings"])
@pytest.mark.parametrize("mutate",["missing","finite_default","finite_short","empty","duplicate"])
def test_each_execution_limit_is_explicit_zero_or_plan_rejected(fixture,scope,mutate):
    m,_,_=fixture
    tree=ET.fromstring(w.task_xml(m))
    path="t:Settings" if scope=="Settings" else "t:Triggers/t:"+scope
    node=tree.find(path,N)
    limit=node.find("t:ExecutionTimeLimit",N)
    assert limit is not None and limit.text=="PT0S"
    if mutate=="missing":node.remove(limit)
    elif mutate=="finite_default":limit.text="PT72H"
    elif mutate=="finite_short":limit.text="PT1H"
    elif mutate=="empty":limit.text=None
    else:ET.SubElement(node,"{"+w.NS+"}ExecutionTimeLimit").text="PT0S"
    assert not w.identical_plan(ET.tostring(tree,encoding="utf-16"),m)


@pytest.mark.parametrize("scope",["BootTrigger","LogonTrigger"])
def test_execution_limit_after_extension_is_not_valid_trigger_order(fixture,scope):
    m,_,_=fixture
    tree=ET.fromstring(w.task_xml(m));node=tree.find("t:Triggers/t:"+scope,N)
    limit=node.find("t:ExecutionTimeLimit",N)
    assert limit is not None
    node.remove(limit);node.append(limit)
    assert not w.identical_plan(ET.tostring(tree,encoding="utf-16"),m)
