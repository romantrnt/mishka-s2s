"""Offline guardian fixtures. No host issuer, windows operation or hardware."""
import asyncio
import hashlib
import hmac
import json
import os
import time
from dataclasses import replace
import pytest

from app.foundation import runtime_env, stand
from app.foundation.guest_guardian import GuestGuardian, canonical_payload
from app.foundation.lighting import LightingCommand, PhysicalLightingOutput, SerialLightingAdapter, LightingFaultLatchedError
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_light_start import physical, eventually
from test_clinical_missing_hangup import SyncedReader
from test_clinical_usb import rig, ports

KEY=b"x"*32
BRANCH="a"*64
NONCE="d"*32


def signed(gate, phase, generation, seq, *, now=None, epoch="host-a", **changes):
    now=gate._wall_ms() if now is None else now
    payload={"v":1,"host_epoch":epoch,"incident_id":"synthetic-incident",
             "generation":generation,"seq":seq,"branch_fingerprint":BRANCH,
             "guest_nonce":gate.guest_nonce,"issued_unix_ms":now,
             "expires_unix_ms":now+5000,"phase":phase,**changes}
    mac=hmac.new(KEY,canonical_payload(payload),hashlib.sha256).hexdigest()
    return json.dumps({"payload":payload,"mac":mac}).encode()


def gate_with_clock():
    clock=[100000,10.]
    gate=GuestGuardian(branch_fingerprint=BRANCH,key=KEY,guest_nonce=NONCE,
                       wall_ms=lambda:clock[0],mono=lambda:clock[1])
    return gate,clock


def prepare(gate):
    assert not gate.ingest(signed(gate,"closed",1,1))
    assert gate.ingest(signed(gate,"rebind-dark",2,2))
    key=gate.owner_key()
    assert key and gate.permits_wire(key,dark=True) and not gate.permit_open(key)
    return key


def test_expiry_revokes_generation_and_same_receipt_never_extends():
    gate,clock=gate_with_clock()
    assert gate.owner_key() is None
    key=prepare(gate)
    open_receipt=signed(gate,"open",2,3)
    assert gate.ingest(open_receipt)
    assert not gate.permit_open(key)
    assert gate.confirm_local_open(key) and gate.permit_open(key)
    clock[0]+=4900;clock[1]+=4.9
    assert gate.ingest(open_receipt) and gate.permit_open(key)
    clock[0]+=200;clock[1]+=.2
    assert not gate.permit_open(key) and not gate.permits_wire(key,dark=True)
    assert not gate.ingest(signed(gate,"open",2,4))
    assert not gate.ingest(signed(gate,"rebind-dark",3,5))
    assert not gate.ingest(signed(gate,"closed",3,6))
    assert gate.ingest(signed(gate,"rebind-dark",4,7))
    newer=gate.owner_key()
    assert newer!=key and not gate.permits_wire(key,dark=True)
    assert gate.permits_wire(newer,dark=True) and not gate.permit_open(newer)


@pytest.mark.parametrize("kind",["wrong-branch","wrong-guest","bad-mac","duplicate","oversize","future","clock","new-epoch"])
def test_untrusted_or_discontinuous_permit_revokes_current_generation(kind):
    gate,clock=gate_with_clock()
    key=prepare(gate)
    assert gate.ingest(signed(gate,"open",2,3))
    assert gate.confirm_local_open(key)
    if kind=="wrong-branch": raw=signed(gate,"open",2,4,branch_fingerprint="b"*64)
    elif kind=="wrong-guest": raw=signed(gate,"open",2,4,guest_nonce="e"*32)
    elif kind=="bad-mac":
        value=json.loads(signed(gate,"open",2,4));value["mac"]="0"*64;raw=json.dumps(value).encode()
    elif kind=="duplicate": raw=b'{"payload":{},"payload":{},"mac":"x"}'
    elif kind=="oversize": raw=b"x"*8192
    elif kind=="future": raw=signed(gate,"open",2,4,now=clock[0]+1)
    elif kind=="clock":
        clock[1]+=2.;raw=signed(gate,"open",2,4)
    elif kind=="new-epoch": raw=signed(gate,"open",2,4,epoch="host-b")
    assert not gate.ingest(raw)
    assert gate.owner_key() is None and not gate.permit_open(key)
    assert not gate.ingest(signed(gate,"open",2,5))


def test_guardian_required_start_and_hotplug_share_no_direct_usbip(monkeypatch):
    monkeypatch.setenv("MISHKA_GUARDIAN_REQUIRED","1")
    monkeypatch.setenv("MISHKA_USB_IDS","aaaa:0001")
    monkeypatch.setenv("WSL_DISTRO_NAME","Synthetic")
    monkeypatch.setattr(runtime_env.shutil,"which",lambda *_:pytest.fail("direct usbipd"))
    for kwargs in ({},{"only_ids":("aaaa:0001",),"best_effort":True}):
        report=runtime_env.attach_wsl_usb(**kwargs)
        assert report["error"]=="guardian_attach_owned" and not report["attached"]


def test_required_key_and_receipt_file_must_be_private_regular(tmp_path,monkeypatch):
    key, permit=tmp_path/"key",tmp_path/"permit"
    key.write_bytes(KEY);key.chmod(0o644)
    monkeypatch.setenv("MISHKA_GUARDIAN_REQUIRED","1")
    monkeypatch.setenv("MISHKA_GUARDIAN_KEY_FILE",str(key))
    monkeypatch.setenv("MISHKA_GUARDIAN_PERMIT_FILE",str(permit))
    monkeypatch.setenv("MISHKA_GUARDIAN_BRANCH_SHA256",BRANCH)
    gate=GuestGuardian.from_env()
    permit.write_bytes(signed(gate,"closed",1,1))
    assert not gate.refresh() and gate.snapshot()["reason"]=="enrollment_unavailable"
    key.chmod(0o600)
    gate=GuestGuardian.from_env()
    permit.write_bytes(signed(gate,"closed",1,1));assert not gate.refresh()
    permit.write_bytes(signed(gate,"rebind-dark",2,2));assert gate.refresh()
    k=gate.owner_key()
    alias=tmp_path/"alias";alias.symlink_to(permit)
    gate.permit_path=str(alias)
    assert not gate.refresh() and not gate.permits_wire(k,dark=True)


@pytest.mark.parametrize("protocol",["legacy","fill_color"])
def test_wire_rebind_dark_only_and_old_generation_cannot_write_after_revocation(protocol):
    gate,_=gate_with_clock()
    first=prepare(gate)
    tty=NativeTTY();serial=SerialLightingAdapter(tty.path,digit_mode=protocol);serial.open()
    output=PhysicalLightingOutput(serial,require_initial_dark=True,
                   write_permitted=lambda dark:gate.permits_wire(first,dark=dark))
    new_out=new_serial=None
    try:
        with pytest.raises(LightingFaultLatchedError): output.set_element(8,1)
        output.clear_all();output.flush();tty.receive()
        assert len(tty.lines)==18 and not any(tty.state.values())
        assert not output.diagnostics()["initial_dark_pending"]
        assert gate.ingest(signed(gate,"open",2,3))
        with pytest.raises(LightingFaultLatchedError): output.set_element(8,1)
        assert gate.confirm_local_open(first)
        output.set_element(8,1);output.flush();tty.receive()
        assert tty.state[8]==1
        native_before=len(tty.lines)
        assert not gate.ingest(signed(gate,"closed",3,4))
        with pytest.raises(LightingFaultLatchedError): output.set_element(10,1)
        output.clear_all();output.flush();tty.receive()
        assert len(tty.lines)==native_before and tty.state[8]==1  # desired dark != native light
        assert not output.diagnostics()["output_ready"] and not output.diagnostics()["firmware_acknowledged"]
        assert gate.ingest(signed(gate,"rebind-dark",4,5))
        with pytest.raises(LightingFaultLatchedError): output.set_element(10,1)
        output.close();serial.close()
        key=gate.owner_key()
        new_serial=SerialLightingAdapter(tty.path,digit_mode=protocol);new_serial.open()
        new_out=PhysicalLightingOutput(new_serial,require_initial_dark=True,
                             write_permitted=lambda dark:gate.permits_wire(key,dark=dark))
        new_out.clear_all();new_out.flush();tty.receive()
        assert len(tty.lines)==native_before+18 and not any(tty.state.values())
        assert not new_out.diagnostics()["initial_dark_pending"] and not new_out.diagnostics()["firmware_acknowledged"]
    finally:
        if new_out is not None:new_out.close()
        if new_serial is not None:new_serial.close()
        output.close();serial.close();tty.close()


@pytest.mark.parametrize("protocol",["legacy","fill_color"])
def test_wire_guard_rechecked_after_inflight_native_line(protocol,monkeypatch):
    gate,_=gate_with_clock();key=prepare(gate)
    assert gate.ingest(signed(gate,"open",2,3)) and gate.confirm_local_open(key)
    tty=NativeTTY();serial=SerialLightingAdapter(tty.path,digit_mode=protocol);serial.open()
    output=PhysicalLightingOutput(serial,write_permitted=lambda dark:gate.permits_wire(key,dark=dark))
    native=os.write;fd=serial.transport.fd;written=[]
    def write(selected,payload):
        value=native(selected,payload)
        if selected==fd:
            written.append(bytes(payload))
            if len(written)==1:
                assert not gate.ingest(signed(gate,"closed",3,4))
        return value
    try:
        monkeypatch.setattr(os,"write",write)
        output.set_elements(tuple(LightingCommand(channel,1) for channel in (8,10,12)))
        output.flush();tty.receive()
        assert len(written)==1 and len(tty.lines)==1
        assert output.diagnostics()["dropped_batches"]==1
        assert not output.diagnostics()["output_ready"]
    finally:
        monkeypatch.setattr(os,"write",native);output.close();serial.close();tty.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol",["legacy","fill_color"])
async def test_real_stand_guardian_requires_new_dark_hook_and_local_open(protocol,rig,ports,monkeypatch,tmp_path):
    rig.settings=replace(rig.settings,lighting_digit_mode=protocol)
    keyfile,permit=tmp_path/"key",tmp_path/"permit"
    keyfile.write_bytes(KEY);keyfile.chmod(0o600)
    monkeypatch.setenv("MISHKA_GUARDIAN_REQUIRED","1")
    monkeypatch.setenv("MISHKA_GUARDIAN_KEY_FILE",str(keyfile))
    monkeypatch.setenv("MISHKA_GUARDIAN_PERMIT_FILE",str(permit))
    monkeypatch.setenv("MISHKA_GUARDIAN_BRANCH_SHA256",BRANCH)
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",SyncedReader)
    monkeypatch.setattr(SyncedReader,"down",True);monkeypatch.setattr(SyncedReader,"verified",True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        gate=owner._guardian
        assert gate is not None and not owner.physical_hardware_ready()
        assert owner.lighting_serial is None and not ports.opens and owner.input_adapter is None
        assert not api.state.lifecycle.admits_users()
        key=prepare(gate)
        await owner._clinical_hardware_once()
        tty.receive()
        assert not any(tty.state.values()) and owner._lighting_diagnostics()["wire_targets_known"]==18
        assert owner._guardian_status()["native_rebind_candidate"]
        assert not api.state.lifecycle.admits_users() and not owner.playback.hardware_current()
        assert not owner._headless_audio_accepting() and not owner.application._active_audio
        assert (await owner.inject_physical({"type":"SpaceReleased"}))["reason"]=="runtime_unavailable"
        assert not owner.application.canonical_runtime.sessions
        monkeypatch.setattr(SyncedReader,"down",False)
        assert gate.ingest(signed(gate,"open",2,3))
        await owner._clinical_hardware_once()
        assert not api.state.lifecycle.admits_users() and not owner._guardian_status()["native_rebind_candidate"]
        monkeypatch.setattr(SyncedReader,"down",True)
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users() and owner._guardian_admission_permitted()
        old,reader,capture=owner.lighting_output,owner.input_adapter,ports.opens[-1]
        old.set_element(8,1);await asyncio.to_thread(old.flush);tty.receive();assert tty.state[8]==1
        assert not gate.ingest(signed(gate,"closed",3,4))
        assert not api.state.lifecycle.admits_users() and not owner.playback.hardware_current()
        with pytest.raises(LightingFaultLatchedError):old.set_element(10,1)
        await owner._clinical_hardware_once()
        assert old.diagnostics()["closed"] and not reader.is_ready() and not capture.active
        assert not owner.lighting_serial.is_ready()
        assert not api.state.lifecycle.admits_users()
        assert not owner._guardian_admission_permitted()
        tty.receive();assert tty.state[8]==1  # no false fail-dark on old guard revocation
        assert gate.ingest(signed(gate,"rebind-dark",4,5))
        await owner._clinical_hardware_once()
        tty.receive()
        assert owner.lighting_output is not old and not any(tty.state.values())
        assert not api.state.lifecycle.admits_users()
        assert gate.ingest(signed(gate,"open",4,6))
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users() and not owner.application._active_audio
        assert owner._guardian_lighting_key!=key


def test_partial_guardian_configuration_does_not_restore_direct_attach(monkeypatch):
    monkeypatch.delenv("MISHKA_GUARDIAN_REQUIRED",raising=False)
    monkeypatch.setenv("MISHKA_GUARDIAN_PERMIT_FILE","/unavailable/guardian-permit")
    monkeypatch.setenv("MISHKA_USB_IDS","aaaa:0001")
    monkeypatch.setenv("WSL_DISTRO_NAME","Synthetic")
    monkeypatch.setattr(runtime_env.shutil,"which",lambda *_:pytest.fail("direct usbipd"))
    assert runtime_env.attach_wsl_usb()["error"]=="guardian_attach_owned"
    assert GuestGuardian.from_env() is not None


def test_wall_clock_expiry_without_refresh_revokes_cached_native_owner():
    gate,clock=gate_with_clock();key=prepare(gate)
    assert gate.ingest(signed(gate,"open",2,3)) and gate.confirm_local_open(key)
    # Suspend-like discontinuity: wall advances while ordinary monotonic
    # does not. No reader refresh is needed to deny future wire writes.
    clock[0]+=5100
    assert not gate.permits_wire(key,dark=True) and not gate.permit_open(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol",["legacy","fill_color"])
async def test_actual_native_failure_requires_new_guardian_generation(protocol,rig,ports,monkeypatch,tmp_path):
    rig.settings=replace(rig.settings,lighting_digit_mode=protocol)
    keyfile,permit=tmp_path/"key",tmp_path/"permit"
    keyfile.write_bytes(KEY);keyfile.chmod(0o600)
    monkeypatch.setenv("MISHKA_GUARDIAN_REQUIRED","1")
    monkeypatch.setenv("MISHKA_GUARDIAN_KEY_FILE",str(keyfile))
    monkeypatch.setenv("MISHKA_GUARDIAN_PERMIT_FILE",str(permit))
    monkeypatch.setenv("MISHKA_GUARDIAN_BRANCH_SHA256",BRANCH)
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",SyncedReader)
    monkeypatch.setattr(SyncedReader,"down",True);monkeypatch.setattr(SyncedReader,"verified",True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        gate=owner._guardian
        key=prepare(gate)
        await owner._clinical_hardware_once()
        assert gate.ingest(signed(gate,"open",2,3))
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users()
        output=owner.lighting_output
        native, fd=os.write,owner.lighting_serial.transport.fd
        def fail(selected,payload):
            if selected==fd:
                raise TimeoutError("synthetic native CDC failure")
            return native(selected,payload)
        monkeypatch.setattr(os,"write",fail)
        try:
            output.set_element(8,1)
            with pytest.raises(ConnectionError):await asyncio.to_thread(output.flush)
            await eventually(lambda:owner._lighting_fault is not None)
            assert not gate.permit_open(key) and gate.owner_key() is None
            assert not gate.ingest(signed(gate,"open",2,4))
            assert not api.state.lifecycle.admits_users()
        finally:
            monkeypatch.setattr(os,"write",native)
        await owner._clinical_hardware_once()
        assert owner.lighting_output is output and output.diagnostics()["closed"]
        assert not api.state.lifecycle.admits_users()
        assert not gate.ingest(signed(gate,"closed",3,5))
        assert gate.ingest(signed(gate,"rebind-dark",4,6))
        await owner._clinical_hardware_once()
        tty.receive()
        assert owner.lighting_output is not output and not any(tty.state.values())
        assert not api.state.lifecycle.admits_users()
        assert gate.ingest(signed(gate,"open",4,7))
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users() and not owner.application._active_audio
