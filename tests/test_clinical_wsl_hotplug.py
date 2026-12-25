"""No live USB, Windows, network or audio. A synthetic hub and local PTY."""
import asyncio
import pytest

from app.foundation import runtime_env
from test_clinical_light_start import physical
from test_clinical_usb import ports, rig


@pytest.mark.asyncio
async def test_unapproved_optional_reader_does_not_poll_windows(rig, ports, monkeypatch):
    visits = []
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    async with physical(rig, monkeypatch, late=False, monitor=False) as (_, owner, _):
        assert owner.physical_hardware_ready()
        monkeypatch.setenv("WSL_DISTRO_NAME", "Synthetic")
        def usbip(**kw):
            visits.append(kw)
            return {}
        monkeypatch.setattr(runtime_env, "attach_wsl_usb", usbip)
        for _ in range(3):
            await owner._clinical_hardware_once()
            if owner._usb_attach_task:
                await owner._usb_attach_task
        assert visits == []


def test_runtime_cli_only_targets_current_missing_unique_shared_identity(monkeypatch):
    from test_wsl_usb_start import device, fake_cli
    calls = fake_cli(monkeypatch, [
        device("1234:abcd"), device("5678:ef01", bus="2-1"),
        device("beef:1001", shared=False), device("beef:2001", attached=True),
        device("beef:3001", bus="3-4"), device("beef:3001", bus="3-5"),
    ])
    monkeypatch.setenv("MISHKA_USB_IDS","1234:abcd,5678:ef01,beef:1001,beef:2001,beef:3001")
    report = runtime_env.attach_wsl_usb(best_effort=True, only_ids=(
        "1234:abcd","beef:1001","beef:2001","beef:3001","dead:0000"))
    assert [c[1:] for c in calls] == [
        ["state"], ["attach","--wsl","Current-Test-Distro","--hardware-id","1234:abcd"]]
    assert report["not_shared"] == ["beef:1001"]
    assert report["already_attached"] == ["beef:2001"]
    assert report["ambiguous"] == ["beef:3001"]
    calls.clear()
    runtime_env.attach_wsl_usb(best_effort=True, only_ids=("dead:0000",))
    assert not calls


def synthetic_roles():
    from types import SimpleNamespace
    roles = {"hid":"aaaa:0001", "lighting":"aaaa:0002", "audio":"aaaa:0003", "rfid":"aaaa:0004"}
    return SimpleNamespace(roles=roles, approved=set(roles.values()),
                           status={r:"missing_or_unapproved" for r in roles})


@pytest.mark.asyncio
async def test_backoff_bounded_and_new_role_loss_does_not_wait(monkeypatch):
    from app.foundation.usb_host_recovery import HostAttachRecovery
    clock = [0.]
    host = HostAttachRecovery(lambda:clock[0])
    usb = synthetic_roles()
    calls = []
    def query(*,best_effort,only_ids):
        calls.append(only_ids)
        return {"missing":list(only_ids), "error":"ignored/private/host/value"}
    monkeypatch.setenv("WSL_DISTRO_NAME","test")
    monkeypatch.setattr(runtime_env,"attach_wsl_usb",query)
    for n, (at, delay) in enumerate([(0,5),(5,10),(15,20),(35,30),(65,30)], start=1):
        clock[0] = at
        host.observe(usb,["rfid"])
        await host.task
        observed = host.snapshot()
        attention = observed.pop("attention", None)
        assert observed == {"state":"retry","roles":{"rfid":"missing"},
                            "attempt":n,"retry_in_s":delay}
        assert attention == (None if n < 3 else {"rfid": {
            "reason":"approved_role_unrecovered","consecutive":n,
            "required":False,"age_s":at}})
        clock[0] += 1
        host.observe(usb,["rfid"])
        assert len(calls) == n
    host.observe(usb,["hid","rfid"])
    await host.task
    assert calls[-1] == (usb.roles["hid"],usb.roles["rfid"])
    assert host.snapshot()["attempt"] == 1
    host.observe(usb,[])
    assert host.snapshot() == {"state":"idle","roles":{},"attempt":0,"retry_in_s":0}


@pytest.mark.asyncio
async def test_one_outstanding_request_cannot_replace_new_recovered_state(monkeypatch):
    import threading
    from app.foundation.usb_host_recovery import HostAttachRecovery
    host = HostAttachRecovery()
    usb = synthetic_roles()
    entered, release = threading.Event(), threading.Event()
    calls = []
    def delayed(**kw):
        calls.append(kw)
        entered.set()
        if not release.wait(2):
            raise AssertionError("mock not released")
        raise OSError("private host path and serial must never leave the worker")
    monkeypatch.setenv("WSL_DISTRO_NAME","synthetic")
    monkeypatch.setattr(runtime_env,"attach_wsl_usb",delayed)
    host.observe(usb,["audio"])
    try:
        # Other event loop work can progress while Windows is responding.
        assert await asyncio.to_thread(entered.wait,1)
        for _ in range(3):
            host.observe(usb,["audio"])
        assert len(calls) == 1 and host.snapshot()["state"] == "checking"
        host.observe(usb,[])
    finally:
        release.set()
        await host.task
    assert host.snapshot() == {"state":"idle","roles":{},"attempt":0,"retry_in_s":0}


@pytest.mark.asyncio
async def test_host_attach_report_does_not_reopen_gate_before_linux_audio(rig,ports,monkeypatch):
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,_):
        monkeypatch.setenv("WSL_DISTRO_NAME","Synthetic")
        calls = []
        def attach(*,best_effort,only_ids):
            calls.append(only_ids)
            return {"attached":only_ids}
        monkeypatch.setattr(runtime_env,"attach_wsl_usb",attach)
        p = rig.parents["audio"]
        (p/"idProduct").rename(p/"gone")
        assert not api.state.lifecycle.admits_users()
        await owner._clinical_hardware_once()
        await owner._usb_attach_task
        assert calls == [(rig.usb.roles["audio"],)]
        assert owner.health_snapshot()["usb_host_recovery"]["roles"] == {"audio":"attached"}
        assert not owner.physical_hardware_ready() and not api.state.lifecycle.admits_users()
        (p/"gone").rename(p/"idProduct")
        # New USB incarnation, no restart and no WSL ownership inference.
        (p/"devnum").write_text("60")
        await owner._clinical_hardware_once()
        assert owner.physical_hardware_ready() and api.state.lifecycle.admits_users()
        assert owner.health_snapshot()["usb_host_recovery"]["state"] == "idle"
