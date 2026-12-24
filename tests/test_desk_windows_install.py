"""Portable acceptance of native launcher plan; no real scheduler mutations in tests."""
from pathlib import Path
import hashlib
from types import SimpleNamespace
import pytest
from deploy.clinical import desk_windows as m

def test_task_ownership_migration_requires_single_same_user_logon():
    user=r"HOST\Users";sid="S-1-5-21-19";exe=r"C:\Windows\pyw.exe"
    old=r"C:\Users\Users\AppData\Local\MishkaServerDesk\desk_windows.py"
    new=r"C:\Users\Users\.mishka-server-desk\desk_windows.py"
    task=m.task_xml(user,exe,m.watcher_args(exe,old)).encode("utf-16")
    assert m.owned_task(task,{user,sid},exe,new,old)
    assert m.owned_task(m.task_xml(sid,exe,m.watcher_args(exe,new)),{user,sid},exe,new,old)
    for change in (
        lambda x:x.replace(m.DESCRIPTION,"unrelated task"),
        lambda x:x.replace("InteractiveToken","S4U"),
        lambda x:x.replace("LeastPrivilege","HighestAvailable"),
        lambda x:x.replace(user,r"HOST\Other"),
        lambda x:x.replace(exe,r"C:\Windows\other.exe"),
        lambda x:x.replace("</Actions>","<Exec><Command>other.exe</Command></Exec></Actions>"),
        lambda x:x.replace("</Triggers>","<BootTrigger/></Triggers>"),
        lambda x:x.replace(old,r"C:\tmp\foreign.py"),
    ):
        text=task.decode("utf-16")
        assert not m.owned_task(change(text),{user,sid},exe,new,old)

def prepare(tmp_path,monkeypatch):
    user=tmp_path/"real-user";user.mkdir()
    virtual=tmp_path/"store-virtual";virtual.mkdir()
    windows=tmp_path/"windows";windows.mkdir();(windows/"pyw.exe").touch()
    for k,v in {"USERPROFILE":str(user),"LOCALAPPDATA":str(virtual),"WINDIR":str(windows),"USERDOMAIN":"WORKGROUP","USERNAME":"users"}.items():
        monkeypatch.setenv(k,v)
    monkeypatch.setattr(m.shutil,"which",lambda _:None)
    monkeypatch.setattr(m,"native_identity",lambda :(r"HOST\Users","S-1-5-21-19"))
    monkeypatch.setattr(m,"native_digest",lambda p:hashlib.sha256(p.read_bytes()).hexdigest())
    calls=[]
    def run(command,**kwargs):
        calls.append(command)
        if "/Query" in command:return SimpleNamespace(returncode=1,stdout=b"not found")
        if "/Create" in command:
            spec=Path(command[command.index("/XML")+1])
            assert spec.parent==user/".mishka-server-desk" and spec.exists()
            assert m.owned_task(spec.read_bytes(),{"S-1-5-21-19"},windows/"pyw.exe",spec.with_suffix(".py"),virtual/"MishkaServerDesk"/"desk_windows.py")
            assert "WORKGROUP" not in spec.read_text(encoding="utf-16")
            assert spec.read_text(encoding="utf-16").count("<UserId>S-1-5-21-19</UserId>")==2
        return SimpleNamespace(returncode=0,stdout=b"")
    monkeypatch.setattr(m.subprocess,"run",run)
    return user,virtual,windows,calls

def test_store_native_files_under_real_profile_not_redirected_appdata(tmp_path,monkeypatch):
    user,virtual,_,calls=prepare(tmp_path,monkeypatch)
    m.install()
    folder=user/".mishka-server-desk"
    assert (folder/"desk_windows.py").read_bytes().startswith(m.SIGNATURE)
    assert (folder/"desk_windows.xml").is_file()
    assert not list(virtual.iterdir())
    assert [a[1] for a in calls]==["/Query","/Create","/Run"]
    assert all(m.BOOT not in a for a in calls)

def test_native_visibility_failure_never_registers_task(tmp_path,monkeypatch):
    _,_,_,calls=prepare(tmp_path,monkeypatch)
    monkeypatch.setattr(m,"native_digest",lambda _:None)
    with pytest.raises(SystemExit,match="not visible"):
        m.install()
    assert [a[1] for a in calls]==["/Query"]

def test_unrecognized_destination_refuses_to_change(tmp_path,monkeypatch):
    user,_,_,calls=prepare(tmp_path,monkeypatch)
    folder=user/".mishka-server-desk";folder.mkdir();dest=folder/"desk_windows.py";dest.write_bytes(b"foreign")
    with pytest.raises(SystemExit,match="unrecognized"):
        m.install()
    assert dest.read_bytes()==b"foreign" and [a[1] for a in calls]==["/Query"]

def test_store_runtime_never_claims_virtual_terminal_profile(tmp_path,monkeypatch):
    _,virtual,_,_=prepare(tmp_path,monkeypatch)
    monkeypatch.setattr(m,"store_runtime",lambda:True)
    monkeypatch.setattr(m,"native_digest",lambda _:None)
    assert m.install_profile("wsl.exe") is False
    assert not list(virtual.iterdir())

def test_windows_sampler_uses_exact_repository_stdin_no_unc(tmp_path,monkeypatch):
    from scripts import desk_host as host
    import sys
    expected=(Path(host.__file__).resolve().parents[1]/"deploy"/"clinical"/"desk_windows.py").read_bytes()
    assert host.collector_source()==expected
    observer=host.WindowsHost()
    # Exercise the actual nonblocking relay with anonymous OS pipes. This
    # child captures bytes instead of executing Windows code or doing I/O
    # against real hardware. Keep the original invocation assertions.
    receipt=tmp_path/"stdin-receipt.bin"
    real_popen=host.subprocess.Popen;children=[];samples=[]
    marker='import sys,pathlib,json;pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read());print(json.dumps(dict(v=1,cpu=5)),flush=True)'
    def popen(cmd,**kwargs):
        assert cmd==[host.SHELL,"-3","-I","-u","-","collect"]
        assert kwargs["stdin"]==kwargs["stdout"]==host.subprocess.PIPE
        assert all("\\" not in x for x in cmd)
        assert not children, "a finished observation must not spawn a second child"
        proc=real_popen([sys.executable,"-u","-c",marker,str(receipt)],**kwargs)
        children.append(proc);return proc
    real_sample=observer._sample_line
    def accept(line):
        valid=real_sample(line)
        if valid:
            samples.append(observer.sample()[1][1])
            observer.closed.set()
        return valid
    monkeypatch.setattr(host.subprocess,"Popen",popen)
    monkeypatch.setattr(observer,"_sample_line",accept)
    monkeypatch.setattr(observer,"IDLE_TIMEOUT",3.)
    observer._run()
    assert receipt.read_bytes()==expected and samples==[{"v":1,"cpu":5}]
    assert len(children)==1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed
    assert observer.proc is None and observer.sample()==(1,None)


def test_old_failed_workgroup_xml_is_only_migrated_as_exact_own_file(tmp_path,monkeypatch):
    user,virtual,windows,calls=prepare(tmp_path,monkeypatch)
    folder=user/".mishka-server-desk";folder.mkdir()
    dest=folder/"desk_windows.py"
    spec=dest.with_suffix(".xml")
    spec.write_text(m.task_xml(r"WORKGROUP\users",windows/"pyw.exe",m.watcher_args(windows/"pyw.exe",dest)),encoding="utf-16")
    m.install()
    assert spec.read_text(encoding="utf-16").count("<UserId>S-1-5-21-19</UserId>")==2
    assert [a[1] for a in calls]==["/Query","/Create","/Run"]

def test_no_token_sid_refuses_before_files_or_scheduler(tmp_path,monkeypatch):
    user,_,_,calls=prepare(tmp_path,monkeypatch)
    monkeypatch.setattr(m,"native_identity",lambda:(None,None))
    with pytest.raises(SystemExit,match="token identity"):
        m.install()
    assert not calls and not (user/".mishka-server-desk").exists()

def test_existing_task_with_other_sid_is_not_replaced(tmp_path,monkeypatch):
    user,virtual,windows,calls=prepare(tmp_path,monkeypatch)
    exe=windows/"pyw.exe";dest=user/".mishka-server-desk"/"desk_windows.py"
    wrong=m.task_xml("S-1-5-21-999",exe,m.watcher_args(exe,dest)).encode("utf-16")
    def run(command,**kwargs):
        calls.append(command)
        assert "/Query" in command
        return SimpleNamespace(returncode=0,stdout=wrong)
    monkeypatch.setattr(m.subprocess,"run",run)
    with pytest.raises(SystemExit,match="Different existing task"):
        m.install()
    assert len(calls)==1 and not dest.parent.exists()

@pytest.mark.parametrize("legacy", [False, True])
def test_native_terminal_profile_migration_identity_not_execution_target(tmp_path, monkeypatch, legacy):
    import json
    from subprocess import list2cmdline
    path = tmp_path / "terminal.json"
    monkeypatch.setattr(m, "profile_path", lambda: path)
    monkeypatch.setattr(m, "native_digest", lambda p: hashlib.sha256(p.read_bytes()).hexdigest())
    monkeypatch.setattr(m, "store_runtime", lambda: False)
    monkeypatch.setattr(m, "choose_font", lambda: "Consolas")
    wsl = r"C:\Windows\System32\wsl.exe"
    source = "ag-mishka" if legacy else "mishka-clinical"
    cmd = list2cmdline([wsl,"-d","Ubuntu-24.04","-u","server","--exec","python3",
                "/home/server/"+source+"/scripts/stand_desk.py","--installed","--single"])
    row = {"guid":m.PROFILE,"name":"MISHKA Server Desk","commandline":cmd}
    path.write_text(json.dumps({"profiles":[row]}))
    assert m.usable_profile(wsl) is not legacy
    assert m.install_profile(wsl)
    assert m.usable_profile(wsl)
    assert "ag-mishka" not in path.read_text()
    row["commandline"] = "foreign.exe"
    path.write_text(json.dumps({"profiles":[row]}))
    original = path.read_bytes()
    assert not m.install_profile(wsl)
    assert path.read_bytes() == original


def test_native_show_and_terminal_target_only_clinical(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setenv("WINDIR",str(tmp_path))
    monkeypatch.setattr(m,"usable_profile",lambda:False)
    monkeypatch.setattr(m.shutil,"which",lambda _:None)
    monkeypatch.setattr(m.subprocess,"CREATE_NEW_CONSOLE",16,raising=False)
    monkeypatch.setattr(m.subprocess,"CREATE_NO_WINDOW",32,raising=False)
    monkeypatch.setattr(m.subprocess,"Popen",lambda args,**kw:calls.append(args))
    m.show();m.terminal()
    assert calls[0][-2:]==["/home/server/mishka-clinical/scripts/desk_web/broker.py","--installed"]
    assert calls[1][-3:]==["/home/server/mishka-clinical/scripts/stand_desk.py","--installed","--single"]

def test_native_xml_transport_and_omitted_default_require_exact_limited_receipt(tmp_path,monkeypatch):
    user,virtual,windows,calls=prepare(tmp_path,monkeypatch)
    exe=windows/"pyw.exe";dest=user/".mishka-server-desk"/"desk_windows.py";legacy=virtual/"MishkaServerDesk"/"desk_windows.py"
    sid="S-1-5-21-19";xml=m.task_xml(sid,exe,m.watcher_args(exe,dest))
    # Real schtasks emits bytes declaring UTF-16, but without a BOM and UTF-8 transport.
    assert m.owned_task(xml.encode("utf-8"),{sid},exe,dest,legacy)
    missing=xml.replace("<RunLevel>LeastPrivilege</RunLevel>","")
    raw=missing.encode("utf-8")
    assert not m.owned_task(raw,{sid},exe,dest,legacy)
    assert m.owned_task(raw,{sid},exe,dest,legacy,native_limited_default=True)
    for nope in (xml.replace("LeastPrivilege","HighestAvailable"),missing.replace(sid,"S-1-5-21-999"),missing.replace("</Principal>","<GroupId>foreign</GroupId></Principal>")):
        assert not m.owned_task(nope,{sid},exe,dest,legacy,native_limited_default=True)
    def run(command,**kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0,stdout=raw if "/Query" in command else b"")
    monkeypatch.setattr(m.subprocess,"run",run)
    monkeypatch.setattr(m,"_native_limited_task_xml",lambda:None)
    with pytest.raises(SystemExit,match="Cannot verify current limited"):
        m.install()
    assert [a[1] for a in calls]==["/Query"] and not dest.exists()
    calls.clear()
    monkeypatch.setattr(m,"_native_limited_task_xml",lambda:missing.replace(sid,"S-1-5-21-999"))
    with pytest.raises(SystemExit,match="Cannot verify current limited"):
        m.install()
    assert [a[1] for a in calls]==["/Query"] and not dest.exists()
    calls.clear()
    monkeypatch.setattr(m,"_native_limited_task_xml",lambda:missing)
    m.install()
    assert [a[1] for a in calls]==["/Query","/End","/Run"] and dest.is_file()
