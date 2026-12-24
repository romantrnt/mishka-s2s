"""Dry-run boot gates, process attribution and loopback readiness. No real launch."""
import json
import os
from types import SimpleNamespace
from pathlib import Path
import sys
import pytest
from deploy.clinical import boot


def install_checkout(home, monkeypatch, folder="mishka-clinical"):
    root = home / folder
    entry = root / "deploy/clinical/boot.py"
    entry.parent.mkdir(parents=True)
    entry.touch()
    monkeypatch.setattr(boot, "ROOT", root)
    monkeypatch.setattr(boot, "ENTRY", entry)
    monkeypatch.setattr(boot.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home)))
    return root


@pytest.mark.parametrize("account", ["server", "other-operator"])
@pytest.mark.parametrize("folder", ["mishka-clinical"])
def test_checkout_uses_effective_account_not_environment_home(tmp_path, monkeypatch, account, folder):
    root = install_checkout(tmp_path / account, monkeypatch, folder=folder)
    monkeypatch.setenv("HOME", str(tmp_path / "untrusted"))
    uid = os.geteuid()
    calls = []
    def lookup(actual_uid):
        calls.append(actual_uid)
        return SimpleNamespace(pw_dir=str(root.parent))
    monkeypatch.setattr(boot.pwd, "getpwuid", lookup)
    boot._check_checkout()
    assert calls == [uid]


def test_exclusive_rejects_sibling_clinical_checkout(tmp_path, monkeypatch):
    home = tmp_path / "server"
    clinical_root = install_checkout(home, monkeypatch, folder="mishka-clinical")
    sibling = home / "ag-mishka"
    sibling.mkdir(parents=True)
    fake_proc = tmp_path / "proc" / "4242"
    fake_proc.mkdir(parents=True)
    (fake_proc / "cwd").symlink_to(sibling)
    (fake_proc / "cmdline").write_bytes(b"python\0-u\0" + str(sibling / "scripts/run_stand.py").encode() + b"\0")
    real_path = boot.Path
    monkeypatch.setattr(boot, "Path", lambda p: tmp_path / "proc" if str(p) == "/proc" else real_path(p))
    with pytest.raises(RuntimeError, match="^existing_stand_or_guard$"):
        boot.exclusive()
    assert clinical_root.name == "mishka-clinical"


@pytest.mark.parametrize("fault", ["suffix", "archived-ag", "other-home", "relative-home", "missing-passwd", "wrong-owner", "symlink-root", "symlink-entry"])
def test_untrusted_checkout_rejected_before_env(tmp_path, monkeypatch, fault):
    home = tmp_path / "server"
    root = install_checkout(home, monkeypatch, folder="mishka-copy" if fault=="suffix" else "ag-mishka" if fault=="archived-ag" else "mishka-clinical")
    if fault in {"other-home", "relative-home"}:
        monkeypatch.setattr(boot.pwd, "getpwuid", lambda uid: SimpleNamespace(
            pw_dir=str(tmp_path / "other") if fault=="other-home" else "server"))
    elif fault == "missing-passwd":
        def absent(uid):
            raise KeyError(uid)
        monkeypatch.setattr(boot.pwd, "getpwuid", absent)
    elif fault == "wrong-owner":
        original_stat = Path.stat
        def foreign(path, *a, **k):
            original = original_stat(path, *a, **k)
            if path == root:
                return SimpleNamespace(st_uid=original.st_uid+1, st_mode=original.st_mode)
            return original
        monkeypatch.setattr(Path, "stat", foreign)
    elif fault == "symlink-root":
        alternate = root.with_name("alternate")
        root.rename(alternate)
        root.symlink_to(alternate, target_is_directory=True)
    elif fault == "symlink-entry":
        entry = boot.ENTRY
        alternate = entry.with_name("alternate.py")
        entry.rename(alternate)
        entry.symlink_to(alternate)
    before = list(sys.path)
    with pytest.raises(RuntimeError, match="^clinical_checkout_mismatch$"):
        boot.profile()
    assert sys.path == before


@pytest.fixture
def checkout(tmp_path,monkeypatch):
    tmp_path = install_checkout(tmp_path, monkeypatch)
    monkeypatch.setattr(sys,"path",list(sys.path))
    (tmp_path/".env").write_text(
        "MISHKA_HARDWARE_MODE=physical\nMISHKA_PORT=18025\nMISHKA_VENUE_CONTEXT=clinical\n"
        "MISHKA_USB_BEST_EFFORT=true\nMISHKA_ALLOW_DEGRADED_HARDWARE=true\n"
        "MISHKA_ALLOW_NONCANONICAL_PORT=1\n"
        "STAND_ACCESS_TOKEN=test-only-synthetic\n")
    (tmp_path/".env").chmod(0o600)
    return tmp_path


@pytest.mark.parametrize("override", ["MISHKA_ALLOW_NONCANONICAL_PORT=0", "MISHKA_PROFILE=production_candidate"])
def test_plan_rejects_unlaunchable_port_profile(checkout, override):
    with (checkout/".env").open("a") as stream:
        stream.write(override + "\n")
    with pytest.raises(RuntimeError, match="clinical_profile_mismatch"):
        boot.profile()


def test_plan_cannot_open_stand_or_network(checkout,monkeypatch):
    def forbidden(*a,**kw):
        pytest.fail("unexpected operation")
    monkeypatch.setattr(boot,"exclusive",forbidden)
    monkeypatch.setattr(boot.os,"execve",forbidden)
    monkeypatch.setattr(boot.urllib.request,"build_opener",forbidden)
    monkeypatch.setattr(sys,"argv",["boot.py"])
    assert boot.main()==0
    (checkout/".env").chmod(0o644)
    with pytest.raises(RuntimeError):
        boot.main()


def test_owner_checks_cwd_command_and_exact_listening_inode(checkout):
    proc=checkout/"proc"
    proc.mkdir()
    (proc/"cwd").symlink_to(checkout)
    (proc/"cmdline").write_bytes(b"python\0-u\0"+str(checkout/"scripts/run_stand.py").encode()+b"\0")
    assert boot.owner(proc,checkout)
    assert not boot.owner(proc,checkout/"expo")
    (proc/"cmdline").write_bytes(b"other\0")
    assert not boot.owner(proc,checkout)
    (proc/"fd").mkdir()
    (proc/"fd/1").symlink_to("socket:[1234]")
    (proc/"net").mkdir()
    (proc/"net/tcp").write_text("header\n0: 00000000:4669 remote 0A x x x x x 1234\n")
    (proc/"net/tcp6").write_text("header\n")
    assert boot.listens(proc,18025)
    assert not boot.listens(proc,18026)
    (proc/"fd/1").unlink()
    assert not boot.listens(proc,18025)


@pytest.mark.parametrize("scenario",["degraded","ready","recovering","error_status","foreign_owner","changed_owner"])
def test_verify_never_credits_expo_or_loses_local_token(checkout,monkeypatch,capsys,scenario):
    from io import BytesIO
    (checkout/"physical.pid").write_text("1234")
    owners = iter([1234, 1235 if scenario == "changed_owner" else 1234, 1234])
    def owner_id():
        if scenario == "foreign_owner":
            raise RuntimeError("clinical_listener_not_proven")
        return (next(owners), 123, (1, 2), (0, 3))
    monkeypatch.setattr(boot, "_story_owner_id", owner_id)
    requests=[]
    class Client:
        def open(self,req,**kwargs):
            assert req.host=="127.0.0.1:18025"
            assert req.get_header("X-stand-token")=="test-only-synthetic"
            requests.append(req.selector)
            if req.selector=="/stand/health":
                h=dict(hardware_mode="physical",venue_context="clinical",status="degraded" if scenario=="degraded" else "ready",
                       physical_hardware_ready=scenario!="degraded")
            else:
                h=dict(software_runtime_usable=scenario!="degraded", ready=scenario not in {"degraded","recovering"})
            result=BytesIO(json.dumps(h).encode())
            result.status=503 if req.selector=="/ready" and scenario in {"recovering","error_status"} else 200
            return result
    monkeypatch.setattr(boot.urllib.request,"build_opener",lambda *_:Client())
    if scenario.endswith("owner"):
        with pytest.raises(RuntimeError):
            boot.verify(boot.profile())
        if scenario=="foreign_owner":
            assert not requests
        return
    assert boot.verify(boot.profile())==(0 if scenario=="ready" else 3)
    report=capsys.readouterr().out
    assert "test-only-synthetic" not in report
    assert not json.loads(report)["clinical_production_accepted"]
    assert requests==["/stand/health","/ready"]


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_profile_refuses_other_checkout_dotenv_alias(checkout, kind):
    # Both files are synthetic; the other profile must not be used by this boot.
    target = checkout.parent / "other-private-profile"
    (checkout / ".env").rename(target)
    alias = checkout / ".env"
    if kind == "symlink":
        alias.symlink_to(target)
    else:
        os.link(target, alias)
    with pytest.raises(RuntimeError, match="clinical_profile_mismatch"):
        boot.profile()


@pytest.mark.parametrize("kind", ["hardlink", "symlink_directory", "insecure_mode", "already_owned"])
def test_boot_never_truncates_unverified_or_already_owned_log(checkout, monkeypatch, kind):
    import fcntl
    runtime = checkout / "runtime"
    target = checkout.parent / "synthetic-other-log"
    target.write_bytes(b"synthetic sentinel")
    target.chmod(0o600)
    log = runtime / "clinical-boot.log"
    lock = None
    if kind == "symlink_directory":
        actual = checkout.parent / "synthetic-other-runtime"
        actual.mkdir(mode=0o700)
        target.rename(actual / "clinical-boot.log")
        target = actual / "clinical-boot.log"
        runtime.symlink_to(actual, target_is_directory=True)
    else:
        runtime.mkdir(mode=0o700)
        if kind == "hardlink":
            os.link(target, log)
        else:
            target.rename(log)
            target = log
            if kind == "insecure_mode":
                log.chmod(0o644)
            else:
                lock = os.open(log, os.O_RDONLY)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Enter the real boot route but don't redirect our pytest streams or exec.
    monkeypatch.setattr(boot, "exclusive", lambda: None)
    monkeypatch.setattr(boot.os, "dup2", lambda *_: None)
    monkeypatch.setattr(boot.os, "execve", lambda *_: pytest.fail("unverified boot reached exec"))
    monkeypatch.setattr(sys, "argv", ["boot.py", "run"])
    monkeypatch.chdir(checkout)
    original_umask = os.umask(0o077)
    try:
        try:
            with pytest.raises(RuntimeError, match="clinical_boot_log_"):
                boot.main()
        finally:
            assert target.read_bytes() == b"synthetic sentinel"
    finally:
        os.umask(original_umask)
        if lock is not None:
            os.close(lock)


def test_boot_log_lease_retained_on_real_dup_and_released_after_close(checkout):
    import fcntl
    runtime = checkout / "runtime"
    runtime.mkdir(mode=0o700)
    path = runtime / "clinical-boot.log"
    path.write_bytes(b"old synthetic boot")
    path.chmod(0o600)
    owner = boot._open_boot_log()
    inherited = os.dup(owner)
    os.close(owner)
    try:
        os.write(inherited, b"current synthetic boot")
        with pytest.raises(RuntimeError, match="clinical_boot_log_busy"):
            boot._open_boot_log()
        assert path.read_bytes() == b"current synthetic boot"
        assert path.stat().st_mode & 0o777 == 0o600
    finally:
        os.close(inherited)
    successor = boot._open_boot_log()
    os.close(successor)
    assert path.read_bytes() == b""

@pytest.mark.parametrize("kind", ["symlink", "fifo", "writable_directory"])
def test_boot_log_refuses_nonregular_or_untrusted_parent(checkout, kind):
    runtime = checkout / "runtime"
    runtime.mkdir(mode=0o700)
    path = runtime / "clinical-boot.log"
    target = checkout.parent / "other-synthetic"
    target.write_bytes(b"untouched")
    target.chmod(0o600)
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    else:
        runtime.chmod(0o777)
    with pytest.raises(RuntimeError, match="clinical_boot_log_untrusted"):
        boot._open_boot_log()
    assert target.read_bytes() == b"untouched"
