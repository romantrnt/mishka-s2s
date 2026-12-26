"""Synthetic Linux topology, fake native ports, real Clinical admission/lifecycle."""
import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import sys
import numpy as np
import pytest

from app.foundation import stand, s2s, clinical_usb
from app.foundation.config import Settings
from app.foundation.lighting import FakeLightingOutput


class Rig:
    def __init__(self, root, monkeypatch):
        self.sys, self.dev = root/"sys", root/"dev"
        self.parents = {}
        self.links = dict(hid=self.dev/"input/by-id/phone-event-kbd",
                          lighting=self.dev/"serial/by-id/approved-controller")
        self.settings = replace(Settings(profile="mock", runtime_mode="clinical",
                                stand_access_token="synthetic-test", identity_mode="guest_only"),
                                hardware_mode="physical", usb_best_effort=True,
                                allow_degraded_hardware=True, hid_device=str(self.links["hid"]),
                                lighting_device=str(self.links["lighting"]))
        monkeypatch.setenv("MISHKA_USB_IDS", ",".join(clinical_usb.ClinicalUSB.ids.values()))
        monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
        for key in ("MISHKA_ALSA_CARD","ALSA_CONFIG_PATH"):
            monkeypatch.setenv(key,"synthetic")
        self.usb = clinical_usb.ClinicalUSB(self.settings, sys=self.sys, dev=self.dev)
        self.usb.inspect("audio")

    def parent(self, role, number, kind):
        parent = self.sys/"bus/usb/devices"/f"1-{number}"
        interface = parent/f"1-{number}:1.0"
        interface.mkdir(parents=True)
        vid,pid = self.usb.ids[role].split(":")
        for key, val in dict(idVendor=vid,idProduct=pid,busnum="1",devnum=str(number)).items():
            (parent/key).write_text(val)
        (interface/"bInterfaceClass").write_text(kind)
        self.parents[role] = parent
        return interface

    def node(self, role, number, name, kind):
        interface = self.parent(role,number,kind)
        folder = "input" if role=="hid" else "tty"
        target = interface/folder/name
        target.mkdir(parents=True)
        entry = self.sys/"class"/folder/name
        entry.parent.mkdir(parents=True,exist_ok=True)
        entry.symlink_to(target)
        node = (self.dev/"input" if role=="hid" else self.dev)/name
        link = self.links[role]
        link.parent.mkdir(parents=True,exist_ok=True)
        node.touch()
        link.symlink_to(node)
        return interface

    def audio(self, number=3):
        interface = self.parent("audio",number,"01")
        card = interface/"sound"/f"card{number}"
        card.mkdir(parents=True)
        (card/"id").write_text("USBTest")
        sound = self.sys/"class/sound"
        sound.mkdir(parents=True,exist_ok=True)
        (sound/card.name).symlink_to(card)
        (self.dev/"snd").mkdir(parents=True,exist_ok=True)
        for suffix in "cp":
            name=f"pcmC{number}D0{suffix}"
            (card/name).mkdir()
            (sound/name).symlink_to(card/name)
            (self.dev/"snd"/name).touch()


@pytest.fixture
def rig(tmp_path,monkeypatch):
    return Rig(tmp_path,monkeypatch)


@pytest.mark.parametrize("role",["hid","lighting","audio","rfid"])
def test_duplicate_or_wrong_interface_never_confers_authority(rig,role):
    usb = rig.usb
    assert usb.inspect(role) is None
    if role == "hid":
        interface = rig.node(role,1,"event5","03")
    elif role == "lighting":
        interface = rig.node(role,2,"ttyACM0","02")
    elif role == "audio":
        rig.audio()
        interface = rig.parents[role]/"1-3:1.0"
    else:
        interface = rig.parent(role,4,"03")
    usb.confirm(role,usb.require(role))
    assert usb.live(role)
    (interface.parent/"devnum").write_text("30")
    assert not usb.live(role)
    (interface/"bInterfaceClass").write_text("ff")
    assert usb.inspect(role) is None
    rig.parent(role,7,"03")
    assert usb.inspect(role) is None and usb.status[role]=="ambiguous"


class Stream:
    def __init__(self,**kw):
        assert kw["device"] == 1
        self.callback = kw["callback"]
        self.active = False
    def frame(self):
        self.callback(np.zeros((512,1),dtype=np.float32),512,None,None)
    def start(self):
        self.active = True
        self.frame()
    def abort(self,ignore_errors=True):
        self.active = False
    def close(self,ignore_errors=True):
        self.active = False


class SD:
    def __init__(self):
        self.devices = [dict(name=name,hostapi=0,max_input_channels=2,max_output_channels=2)
                        for name in ("default","mishka_clinical","USB webcam","sysdefault")]
        self.opens = []
    def query_devices(self,index=None,*args):
        return self.devices if index is None else self.devices[index]
    def query_hostapis(self,index):
        return {"name":"ALSA"}
    def check_input_settings(self,**kw):
        assert kw["device"] == 1 and kw["samplerate"] == 16000
    def check_output_settings(self,**kw):
        assert kw["device"] == 1 and kw["samplerate"] == 24000
    def InputStream(self,**kw):
        stream = Stream(**kw)
        self.opens.append(stream)
        return stream
    def OutputStream(self,**kw):
        return SimpleNamespace(device=kw["device"],samplerate=kw["samplerate"],
                               channels=kw["channels"],dtype=kw["dtype"],
                               close=lambda ignore_errors=True:None)
    def _terminate(self):
        assert not any(s.active for s in self.opens)
    def _initialize(self):
        pass


def test_refuse_default_camera_and_ambiguous_alias(rig):
    rig.audio()
    sd=SD()
    sd.devices.append(sd.devices[1])
    with pytest.raises(RuntimeError):
        rig.usb.audio_devices(16000,sd=sd)
    sd.devices = [sd.devices[0],sd.devices[2],sd.devices[3]]
    with pytest.raises(RuntimeError):
        rig.usb.audio_devices(16000,sd=sd)


class Port:
    def __init__(self,*args,**kwargs):
        self.opened = False
    def open(self):
        self.opened = True
    def close(self):
        self.opened = False
    def is_ready(self):
        return self.opened
    def diagnostics(self):
        return dict(ready=self.opened, physical_ready=self.opened,
                    semantic_input_accepted=self.opened,initial_level_sync={"status":"ok"})


class Light(FakeLightingOutput):
    def __init__(self,*args,**kwargs):
        super().__init__()
    def diagnostics(self):
        return dict(output_ready=True)
    def close(self):
        pass

@pytest.fixture
def ports(monkeypatch,rig):
    sd = SD()
    sd.__spec__ = SimpleNamespace(name="sounddevice")
    monkeypatch.setitem(sys.modules,"sounddevice",sd)
    monkeypatch.setattr(s2s,"_ensure_sounddevice_ready",lambda *a,**kw: None)
    monkeypatch.setattr(clinical_usb,"ClinicalUSB",lambda _:rig.usb)
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",Port)
    monkeypatch.setattr(stand,"SerialLightingAdapter",Port)
    monkeypatch.setattr(stand,"PhysicalLightingOutput",Light)
    monkeypatch.setattr(stand,"_calibrate_usb_audio_mixer",lambda: {})
    rig.node("hid",1,"event3","03")
    rig.node("lighting",2,"ttyACM0","02")
    return sd


@pytest.mark.asyncio
@pytest.mark.parametrize("fault",["c","p","heartbeat","inactive","callback","output_error","worker","urgent"])
async def test_guest_cold_start_loss_rebind_and_old_frames(rig,ports,fault):
    api=stand.create_stand_app(rig.settings)
    owner=api.state.stand
    owner.background_scheduler=False
    # Isolate the USB gate from model loading. Production requires real E2E.
    async def synthetic_warmup():
        return {"ok": True, "e2e": {"ok": True}}
    owner.application.runtime_manager.warmup=synthetic_warmup
    async with api.router.lifespan_context(api):
        await asyncio.sleep(.05)
        assert not ports.opens
        assert owner.health_snapshot()["status"]=="degraded"
        assert not api.state.lifecycle.admits_users()
        assert (await owner.inject_physical({"type":"SpaceReleased"}))["reason"]=="runtime_unavailable"
        rig.audio()
        await owner._clinical_hardware_once()
        await asyncio.sleep(.01)
        old=ports.opens[-1]
        assert owner.physical_hardware_ready(),owner.health_snapshot()
        assert api.state.lifecycle.admits_users(), (api.state.lifecycle.snapshot()["state"],api.state.lifecycle.snapshot().get("reason"))
        await owner.inject_physical({"type":"SpaceReleased"})
        session=owner.application.canonical_runtime.sessions[owner.active_session_id]
        assert session.handset=="up"
        reader=owner.input_adapter
        if fault=="urgent":
            from app.foundation.domain import Event
            result=await owner.application.receive_async(Event("SpeechReceived",owner.active_session_id,1,1.0,
                "fixture",{},"help-from-fixture"),"Позови взрослого")
            assert result["reason"]=="help_requested"
            assert owner.panel_snapshot()["canonical_state"]["support_alert"]["kind"]=="help_requested"
            old.active=False
        elif fault in ("p","c"):
            node=rig.dev/"snd"/("pcmC3D0"+fault)
            node.unlink()
        elif fault=="heartbeat":
            owner.audio_input._heartbeat-=4
        elif fault=="inactive":
            old.active=False
        elif fault=="callback":
            old.callback(object(),512,None,None)
        elif fault=="output_error":
            owner.playback.output_failed=True
        elif fault=="worker":
            owner._headless_audio_task.cancel()
            await asyncio.gather(owner._headless_audio_task,return_exceptions=True)
        assert not api.state.lifecycle.admits_users()
        await owner._clinical_hardware_once()
        assert not old.active
        if fault in ("p","c"):
            assert not ports.opens[-1].active and not owner.physical_hardware_ready()
            node.touch()
            await owner._clinical_hardware_once()
        assert owner.input_adapter is reader
        assert owner.physical_hardware_ready()
        assert ports.opens[-1] is not old
        frames=owner.audio_input._frames
        old.frame()
        assert owner.audio_input._frames==frames
        assert not owner.application._active_audio
        assert owner.application.canonical_runtime.sessions[owner.active_session_id].mode=="safety_stop"
        if fault=="urgent":
            alert=owner.panel_snapshot()["canonical_state"]["support_alert"]
            assert alert["kind"]=="help_requested" and not alert["adult_acknowledged"]
        await owner.inject_physical({"type":"SpacePressed"})
        assert "support_alert" not in owner.panel_snapshot()["canonical_state"]
        assert not owner.application._active_audio
        assert owner.active_session_id not in owner.application.canonical_runtime.sessions
        await owner.inject_physical({"type":"SpaceReleased"})
        fresh = owner.application.canonical_runtime.sessions[owner.active_session_id]
        assert fresh.handset=="up" and fresh is not session


@pytest.mark.asyncio
@pytest.mark.parametrize("role",["lighting","hid","rfid"])
async def test_late_role_recovery_and_ambiguity(rig,ports,role):
    rig.audio()
    if role=="rfid":
        rig.parent("rfid",4,"03")
    original=rig.parents[role]
    api=stand.create_stand_app(rig.settings)
    owner=api.state.stand
    owner.background_scheduler=False
    # Isolate the USB gate from model loading. Production requires real E2E.
    async def synthetic_warmup():
        return {"ok": True, "e2e": {"ok": True}}
    owner.application.runtime_manager.warmup=synthetic_warmup
    async with api.router.lifespan_context(api):
        await asyncio.sleep(.03)
        assert owner.physical_hardware_ready()
        rig.parent(role,8,"03")
        await owner._clinical_hardware_once()
        assert owner._usb.status[role]=="ambiguous"
        assert owner.physical_hardware_ready()==(role=="rfid")
        (rig.parents[role]/"idProduct").write_text("bbbb")
        (original/"devnum").write_text("34")
        await owner._clinical_hardware_once()
        assert owner.physical_hardware_ready()
        assert not owner.application._active_audio


@pytest.mark.asyncio
async def test_reader_loss_retires_authority_requires_fresh_event(rig):
    from test_profile_onboarding import Harness, card
    h = Harness(card())
    b = h.boundary
    b._reader_endpoint=lambda: rig.usb.inspect("rfid")
    try:
        assert (await h.ready())["reason"]=="reader_unavailable"
        assert not b.facts
        rig.parent("rfid",4,"03")
        assert (await h.ready())["reason"]=="reader_changed"
        assert not b.facts
        h.client.value=card()
        await h.ready()
        assert b.facts and h.state.profile_ref
        rig.parent("rfid",8,"03")
        b._next_reader_check=0
        assert (await b.step())["reason"]=="reader_changed"
        assert not b.facts and not h.state.profile_ref
        assert (await h.ready())["reason"]=="reader_unavailable"
        (rig.parents["rfid"]/"idProduct").write_text("ffff")
        b._next_reader_check=0
        assert (await b.step())["reason"]=="reader_changed"
        assert not b.facts
        h.client.value=card()
        await h.ready()
        assert b.facts and h.state.profile_ref
    finally:
        await b.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources(b.session_id)


@pytest.mark.parametrize("role", ["hid","lighting"])
def test_no_reader_or_termios_before_descriptor_check(rig,role,monkeypatch):
    from app.foundation.hardware import PosixSerialTransport
    from app.foundation.input_adapters import KeyboardHIDInputAdapter
    import tty
    name,kind = ("event9","03") if role=="hid" else ("ttyACM8","02")
    rig.node(role,9,name,kind)
    target=rig.usb.require(role)
    rig.links[role].unlink()
    other=rig.dev/"reused"
    other.touch()
    rig.links[role].symlink_to(other)
    port=(KeyboardHIDInputAdapter(str(rig.links[role]),lambda e: pytest.fail("unexpected event"))
          if role=="hid" else PosixSerialTransport(str(rig.links[role])))
    port.verify_fd=lambda fd: rig.usb.check_fd(role,target,fd)
    monkeypatch.setattr(tty,"setraw",lambda *a,**kw: pytest.fail("termios before USB proof"))
    with pytest.raises((RuntimeError,OSError)):
        port.open()
    assert getattr(port,"_fd",getattr(port,"fd",None)) is None


@pytest.mark.parametrize("fault", ["converted", "wrong_rate", "wrong_index", "unrelated_error"])
def test_alsa_plug_preflight_requires_exact_stream(rig, fault):
    rig.audio()
    sd = SD()
    closed = []

    class Reject(Exception):
        pass

    def reject(**options):
        raise Reject("format", -9997 if fault == "unrelated_error" else -9993)

    def probe(**options):
        rate = options["samplerate"]
        return SimpleNamespace(device=0 if fault == "wrong_index" else options["device"],
                               samplerate=48000 if fault == "wrong_rate" else rate,
                               channels=options["channels"],dtype=options["dtype"],
                               close=lambda ignore_errors=True: closed.append(rate))

    sd.PortAudioError = Reject
    sd.check_input_settings = sd.check_output_settings = reject
    sd.InputStream = sd.OutputStream = probe
    if fault == "converted":
        assert rig.usb.audio_devices(16000, sd=sd) == 1
        assert closed == [16000, 24000] and rig.usb.live("audio")
    else:
        with pytest.raises(Reject if fault == "unrelated_error" else RuntimeError):
            rig.usb.audio_devices(16000, sd=sd)
        assert closed == ([] if fault == "unrelated_error" else [16000])
        assert not rig.usb.live("audio")


@pytest.mark.asyncio
@pytest.mark.parametrize("event,connected", [
    ({"kind": "reader_state", "state": "connected"}, True),
    ({"kind": "reader_state", "state": "disconnected"}, False),
    ({"kind": "patient_ready"}, False),
])
async def test_replug_first_event_is_metadata_only(rig, event, connected):
    from test_profile_onboarding import Harness, card
    h = Harness(card())
    b = h.boundary
    b._reader_endpoint = lambda: rig.usb.inspect("rfid")
    try:
        assert (await h.ready())["reason"] == "reader_unavailable"
        rig.parent("rfid", 4, "03")
        h.client.events[:] = [event]
        assert (await b.step())["reason"] == "reader_changed"
        assert b._reader_ready is connected
        assert b._healthy is connected
        assert not b.facts and b.session_id not in h.app.canonical_runtime.sessions
    finally:
        await b.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources(b.session_id)


@pytest.mark.parametrize(
    "override,listed,kind,duplicate,expected",
    [
        (None, True, "03", False, True),
        ("AbCd:0123", True, "03", False, True),
        ("abcd:0123", False, "03", False, False),
        ("abcd:0123", True, "02", False, False),
        ("abcd:0123", True, "03", True, False),
        (" abcd:0123", True, "03", False, False),
        ("", True, "03", False, False),
        ("abcd:0123,0000:0001", True, "03", False, False),
        ("abcd:0123", True, "03", None, False),
    ],
)
def test_rfid_role_override_preserves_reader_authority(rig, monkeypatch, override, listed, kind, duplicate, expected):
    default = clinical_usb.ClinicalUSB.ids["rfid"]
    alternative = "abcd:0123"
    if override is None:
        monkeypatch.delenv("MISHKA_CLINICAL_RFID_ID", raising=False)
    else:
        monkeypatch.setenv("MISHKA_CLINICAL_RFID_ID", override)
    if listed:
        monkeypatch.setenv("MISHKA_USB_IDS", default + "," + alternative)
    if duplicate is None:
        monkeypatch.setenv("MISHKA_CLINICAL_HID_ID", alternative)
    usb = clinical_usb.ClinicalUSB(rig.settings, sys=rig.sys, dev=rig.dev)
    stock = rig.parent("rfid", 4, "03").parent
    if override is not None and override.lower() == alternative:
        parent = rig.parent("rfid", 5, kind).parent
        (parent/"idVendor").write_text("abcd")
        (parent/"idProduct").write_text("0123")
        if duplicate:
            collision = rig.parent("rfid", 6, kind).parent
            (collision/"idVendor").write_text("abcd")
            (collision/"idProduct").write_text("0123")
    else:
        parent = stock
    endpoint = usb.inspect("rfid")
    assert (endpoint is not None) == expected
    if endpoint:
        assert endpoint.parent == parent

def test_observer_cached_usb_age_and_exact_rebind_without_probe(rig, monkeypatch):
    from app.foundation.desk_telemetry import usb_roles_snapshot
    usb=rig.usb; now=[100.]
    usb.clock=lambda:now[0]
    interface=rig.node("hid",1,"event5","03")
    usb.confirm("hid",usb.require("hid"))
    first=usb_roles_snapshot(usb,101.)["hid"]
    assert first=={"observed":"present","bound":True,"age_s":1.0,"fresh":True}
    # Re-enumeration on same node with a different native generation.
    now[0]=102.;(interface.parent/"devnum").write_text("30")
    assert usb.inspect("hid") is not None
    newer=usb_roles_snapshot(usb,102.)["hid"]
    assert newer["observed"]=="present" and newer["fresh"] and not newer["bound"]
    usb.confirm("hid",usb.require("hid"))
    assert usb_roles_snapshot(usb,102.)["hid"]["bound"] is True
    now[0]=103.;rig.links["hid"].unlink()
    assert usb.inspect("hid") is None
    missing=usb_roles_snapshot(usb,103.)["hid"]
    assert missing["fresh"] and missing["bound"] is False
    # The monitor must not perform an inspection even as old data expires.
    monkeypatch.setattr(usb,"inspect",lambda *_:pytest.fail("observer probed hardware"))
    stale=usb_roles_snapshot(usb,116.)["hid"]
    assert stale["observed"]==missing["observed"] and not stale["fresh"] and stale["bound"] is None
    assert stale["age_s"]==13.
