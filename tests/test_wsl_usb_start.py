"""WSL bootstrap uses a fake usbipd CLI; never changes real USB attachments."""
import json
from pathlib import Path
import shlex
import socket
import subprocess
import sys

import pytest

from app.foundation import runtime_env
from test_start_profile import checkout, launch


def device(hardware_id="1234:abcd", *, bus="2-3", shared=True, attached=False):
    vendor, product = hardware_id.split(":")
    return {"BusId": bus, "InstanceId": f"USB\\VID_{vendor}&PID_{product}\\PRIVATE-SERIAL",
            "PersistedGuid": "synthetic-shared-guid" if shared else None,
            "ClientIPAddress": "172.20.0.2" if attached else None}


def fake_cli(monkeypatch, devices):
    monkeypatch.setenv("MISHKA_USB_IDS", "1234:abcd")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Current-Test-Distro")
    monkeypatch.setattr(runtime_env.shutil, "which", lambda name: "/fake Windows Tools/usbipd.exe")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs == {"capture_output": True, "check": True, "text": True,
                          "encoding": "utf-8", "errors": "replace", "timeout": 15}
        return subprocess.CompletedProcess(command, 0, json.dumps({"Devices": devices}), "")

    monkeypatch.setattr(runtime_env.subprocess, "run", run)
    return calls


def test_selects_unique_shared_device_for_current_distro_and_skips_attached(monkeypatch):
    calls = fake_cli(monkeypatch, [device(), device("5678:ef01", bus="4-5", attached=True),
                                  device("9999:9999", bus="6-7")])
    monkeypatch.setenv("MISHKA_USB_IDS", "1234:ABCD,5678:ef01")
    runtime_env.attach_wsl_usb()
    assert calls == [["/fake Windows Tools/usbipd.exe", "state"],
                     ["/fake Windows Tools/usbipd.exe", "attach", "--wsl", "Current-Test-Distro",
                      "--busid", "2-3"]]


def test_all_attached_devices_need_no_attach(monkeypatch):
    calls = fake_cli(monkeypatch, [device(attached=True)])
    runtime_env.attach_wsl_usb()
    assert calls == [["/fake Windows Tools/usbipd.exe", "state"]]


@pytest.mark.parametrize("invalid", ["1234:abcd,1234:ABCD", "1234:abcd,", "--help", "1234:ghij"])
def test_invalid_or_duplicate_ids_fail_before_cli(monkeypatch, invalid):
    calls = fake_cli(monkeypatch, [device()])
    monkeypatch.setenv("MISHKA_USB_IDS", invalid)
    with pytest.raises(RuntimeError, match="unique comma-separated VID:PID"):
        runtime_env.attach_wsl_usb()
    assert not calls


@pytest.mark.parametrize("devices,reason", [
    ([], "missing"),
    ([device("5678:ef01", bus=None)], "missing"),
    ([device("5678:ef01", bus="4-5"), device("5678:ef01", bus="6-7")], "ambiguous"),
    ([device("5678:ef01", bus="4-5", shared=False)], "not shared"),
])
def test_all_required_devices_are_validated_before_any_attachment(monkeypatch, devices, reason):
    calls = fake_cli(monkeypatch, [device(), *devices])
    monkeypatch.setenv("MISHKA_USB_IDS", "1234:abcd,5678:ef01")
    with pytest.raises(RuntimeError, match=reason) as error:
        runtime_env.attach_wsl_usb()
    assert "PRIVATE-SERIAL" not in str(error.value)
    assert calls == [["/fake Windows Tools/usbipd.exe", "state"]]


@pytest.mark.parametrize("ids,distro", [("", "Current-Test-Distro"), ("1234:abcd", "")])
def test_empty_config_or_non_wsl_is_a_noop(monkeypatch, ids, distro):
    monkeypatch.setenv("MISHKA_USB_IDS", ids)
    monkeypatch.setenv("WSL_DISTRO_NAME", distro)
    monkeypatch.setattr(runtime_env.shutil, "which", lambda name: pytest.fail("CLI lookup must be skipped"))
    runtime_env.attach_wsl_usb()


@pytest.mark.parametrize("failure", ["timeout", "command", "json"])
def test_cli_failure_has_bounded_diagnostics_without_private_output(monkeypatch, failure):
    fake_cli(monkeypatch, [device()])

    def run(command, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 15, output="PRIVATE-SERIAL")
        if failure == "command":
            raise subprocess.CalledProcessError(1, command, stderr="PRIVATE-SERIAL")
        return subprocess.CompletedProcess(command, 0, "PRIVATE-SERIAL", "")

    monkeypatch.setattr(runtime_env.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="USB auto-attach") as error:
        runtime_env.attach_wsl_usb()
    assert "PRIVATE-SERIAL" not in str(error.value)


def install_cli(root, env, devices):
    executable = root / "fake Windows Tools/usbipd.exe"
    executable.parent.mkdir()
    calls = root / "usb-calls.jsonl"
    helper = root / "fake Windows Tools/usbipd_helper.py"
    helper.write_text(
        "import json,sys\nfrom pathlib import Path\n"
        f"with Path({str(calls)!r}).open('a') as output:output.write(json.dumps(sys.argv[1:])+'\\n')\n"
        f"if sys.argv[1:]==['state']:print({json.dumps({'Devices': devices})!r})\n"
    )
    # Use a POSIX sh wrapper so spaces in sys.executable (e.g. "Mishka Clinical") never break shebang parsing.
    executable.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} \"$@\"\n")
    executable.chmod(0o700)
    env["PATH"] = str(executable.parent) + ":" + env.get("PATH", "")
    env["WSL_DISTRO_NAME"] = "Current-Test-Distro"
    return calls


def test_plain_start_loads_usb_profile_and_attaches_before_app(checkout):
    root, env = checkout
    calls = install_cli(root, env, [device()])
    with (root / ".env").open("a") as profile:
        profile.write("MISHKA_USB_IDS=1234:abcd\n")
    result = launch(root, env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["MISHKA_ROOT"] == str(root)
    assert [json.loads(line) for line in calls.read_text().splitlines()] == [
        ["state"], ["attach", "--wsl", "Current-Test-Distro", "--busid", "2-3"]]


@pytest.mark.parametrize("blocked_by", ["owner", "port"])
def test_existing_owner_or_port_prevents_even_usb_state_call(checkout, blocked_by):
    root, env = checkout
    calls = install_cli(root, env, [device()])
    owner = None
    occupied = None
    pid = None
    try:
        if blocked_by == "owner":
            owner_env = {**env, "HOLD_TEST_OWNER": "1"}
            owner = subprocess.Popen(["./start.sh"], cwd=root, env=owner_env, text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert json.loads(owner.stdout.readline())["MISHKA_ROOT"] == str(root)
            pid = (root / "physical.pid").read_text()
        else:
            values = runtime_env._parse_env_file(root / ".env")
            occupied = socket.socket()
            occupied.bind(("127.0.0.1", int(values["MISHKA_PORT"])))
            occupied.listen()
        env["MISHKA_USB_IDS"] = "1234:abcd"
        result = launch(root, env)
        assert result.returncode != 0 and "already running" in result.stderr
        assert not calls.exists()
        assert ((root / "physical.pid").read_text() == pid if pid else not (root / "physical.pid").exists())
    finally:
        if occupied is not None:
            occupied.close()
        if owner is not None:
            owner.terminate()
            owner.communicate(timeout=5)


def test_missing_required_usb_fails_before_pid_or_app(checkout):
    root, env = checkout
    install_cli(root, env, [])
    env["MISHKA_USB_IDS"] = "1234:abcd"
    result = launch(root, env)
    assert result.returncode != 0 and "Required USB device 1234:abcd is missing" in result.stderr
    assert not result.stdout and not (root / "physical.pid").exists()


def test_clinical_missing_usb_starts_application_in_best_effort(checkout):
    root, env = checkout
    calls = install_cli(root, env, [])
    env.update(MISHKA_USB_IDS="0d8c:0014", MISHKA_USB_BEST_EFFORT="true")
    result = launch(root, env)
    assert result.returncode == 0 and json.loads(result.stdout)["MISHKA_ROOT"] == str(root)
    assert "0d8c:0014" in result.stderr
    assert [json.loads(line) for line in calls.read_text().splitlines()] == [["state"]]


def test_guardian_required_plain_boot_never_runs_usbipd_even_when_shared(checkout):
    root,env=checkout
    calls=install_cli(root,env,[device()])
    env.update(MISHKA_USB_IDS="1234:abcd",MISHKA_GUARDIAN_REQUIRED="1",MISHKA_USB_BEST_EFFORT="true")
    result=launch(root,env)
    assert result.returncode==0 and json.loads(result.stdout)["MISHKA_ROOT"]==str(root)
    assert "guardian_attach_owned" in result.stderr
    assert not calls.exists()
