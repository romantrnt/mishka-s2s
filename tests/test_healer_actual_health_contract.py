"""Actual Clinical USB synthetic physical fixture -> authenticated ASGI health.

No live stand, no network/USB/audio-device use; PTY belongs to the test.
"""
import json
import pytest
import httpx
from app.foundation import stand
from deploy.clinical import healer_probe as probe
from test_clinical_light_start import physical, eventually
from test_clinical_usb import rig, ports

@pytest.mark.asyncio
@pytest.mark.parametrize("rfid",["unapproved","approved_absent","present"])
async def test_real_guest_only_usb_health_owner_ready(rig,ports,monkeypatch,rfid):
    if rfid=="unapproved":
        rig.usb.approved.discard(rig.usb.roles["rfid"])
    elif rfid=="present":
        rig.parent("rfid",4,"03")
        rig.usb.inspect("rfid")
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,device):
        await eventually(lambda:owner.physical_hardware_ready() and api.state.lifecycle.admits_users())
        await owner._clinical_hardware_once()
        assert owner.physical_hardware_ready() and api.state.lifecycle.admits_users()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url="http://testserver",
                                     headers={"x-stand-token":"synthetic-test"}) as client:
            response=await client.get("/stand/health")
        assert response.status_code==200
        h=response.json()
        assert h["venue_context"]=="clinical" and h["hardware_mode"]=="physical"
        assert h["status"]=="ready" and h["physical_hardware_ready"] is True and h["phone_connected"] is True
        assert h["config"]["identity_mode"]=="guest_only"
        assert "software_runtime_usable" not in h and "identity" not in h
        assert h["usb_roles"]["hid"]==h["usb_roles"]["lighting"]==h["usb_roles"]["audio"]=="present"
        assert h["audio_input_ready"] is True and h["audio_output_ready"] is True
        assert h["audio"]["status"]=="available" and h["lighting"]["status"]=="available"
        assert h["hid"]["status"]=="active" and h["hid"]["physical_ready"] and h["hid"]["semantic_input_accepted"]
        projected=probe.project_health(h)
        # Only bounded synthetic enums, no diagnostic bodies or private values.
        print(json.dumps({"rfid_case":rfid,"actual_producer_status":h["status"],
                          "software_flag_present":"software_runtime_usable" in h,
                          "identity_flag_present":"identity" in h,"roles":projected["roles"],"projected_api":projected["api"]}))
        assert projected["api"]=="ready"
        assert projected["roles"]["rfid"]=="not_required"
        assert projected["active_visit"] is None


@pytest.mark.asyncio
async def test_real_guest_only_usb_status_still_rejects_runtime_warmup_and_port_loss(rig,ports,monkeypatch):
    rig.usb.approved.discard(rig.usb.roles["rfid"])
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,device):
        await eventually(lambda:owner.physical_hardware_ready() and api.state.lifecycle.admits_users())
        lifecycle=api.state.lifecycle
        async def sample():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url="http://testserver",
                                         headers={"x-stand-token":"synthetic-test"}) as client:
                response=await client.get("/stand/health")
            assert response.status_code==200
            return response.json()
        h=await sample()
        assert probe.project_health(h)["api"]=="ready"
        generation=await lifecycle.begin_recovery("test-only-warmup","synthetic")
        try:
            assert owner.physical_hardware_ready() and not lifecycle.admits_users()
            h=await sample()
            assert h["physical_hardware_ready"] is True and h["status"]=="degraded"
            assert "software_runtime_usable" not in h
            assert probe.project_health(h)["api"]=="degraded"
        finally:
            assert lifecycle.finish_recovery(generation,{"ok":True,"e2e":{"ok":True}})
        assert lifecycle.admits_users()
        assert probe.project_health(await sample())["api"]=="ready"
        (rig.dev/"snd/pcmC3D0c").unlink()
        h=await sample()
        assert h["status"]=="degraded" and h["physical_hardware_ready"] is False
        projected=probe.project_health(h)
        assert projected["api"]=="degraded" and projected["roles"]["capture"]=="failed"


def exact_guest(**patch):
    # Safe actual producer projection shape (not a synthetic authority over
    # the actual fixture above): intentionally no managed-Max-only fields.
    h={"venue_context":"clinical","hardware_mode":"physical","mode":"clinical","status":"ready",
       "phone_connected":True,"physical_hardware_ready":True,
       "config":{"identity_mode":"guest_only","mode":"clinical","hardware_mode":"physical"},
       "usb_roles":{"hid":"present","lighting":"present","audio":"present","rfid":"missing_or_unapproved"},
       "hid":{"status":"active","physical_ready":True,"semantic_input_accepted":True},
       "lighting":{"status":"available"},"audio":{"status":"available"},
       "audio_input_ready":True,"audio_output_ready":True,
       "session":{"active":False,"generation":2},"handset":"down","canonical_state":"idle"}
    return {**h,**patch}


@pytest.mark.parametrize("patch",[
    {"software_runtime_usable":False},{"software_runtime_usable":None},{"software_runtime_usable":1},
    {"software_runtime_usable":"true"},{"identity":None},{"identity":{}},{"status":"degraded"},
    {"physical_hardware_ready":False},{"physical_hardware_ready":1},{"phone_connected":False},
    {"phone_connected":None},{"config":{}},{"config":None},{"config":{"identity_mode":"guest_only"}},
    {"config":{"identity_mode":"max_json","mode":"clinical","hardware_mode":"physical"}},
    {"config":{"identity_mode":"guest_only","mode":"exhibition","hardware_mode":"physical"}},
    {"config":{"identity_mode":"guest_only","mode":"clinical","hardware_mode":"simulator"}},
    {"mode":"unknown"},{"usb_roles":{}},{"usb_roles":{"hid":"present","lighting":"present"}},
    {"usb_roles":{"hid":"present","lighting":"ambiguous","audio":"present"}},
    {"hid":{"status":"active","physical_ready":True,"semantic_input_accepted":False}},
    {"hid":{"status":"reader_exception","physical_ready":True,"semantic_input_accepted":True}},
    {"lighting":{"status":"ready"}},{"audio":{"status":"unavailable"}},{"audio":None},
    {"audio_input_ready":False},{"audio_output_ready":None},{"audio_input_ready":1},
])
def test_legacy_absence_is_not_generic_ready_bypass(patch):
    assert probe.project_health(exact_guest(**patch))["api"]=="degraded"


@pytest.mark.parametrize("rfid",["present","missing_or_unapproved",None])
def test_explicit_guest_config_not_required_no_fake_identity(rfid):
    h=exact_guest()
    if rfid is None:del h["usb_roles"]["rfid"]
    else:h["usb_roles"]["rfid"]=rfid
    for hint in (False,True):
        p=probe.project_health(h,rfid_optional=hint)
        assert p["api"]=="ready" and p["roles"]["rfid"]=="not_required"


@pytest.mark.parametrize("rfid",["ambiguous","interface_mismatch","endpoint_unavailable","other_unverified"])
def test_guest_rfid_real_fault_or_unknown_not_hidden(rfid):
    h=exact_guest();h["usb_roles"]["rfid"]=rfid
    p=probe.project_health(h,rfid_optional=True)
    assert p["roles"]["rfid"]==("unknown" if rfid=="other_unverified" else "failed")


def test_managed_reader_explicit_failed_not_masked_by_optional_hint():
    h=exact_guest(mode="exhibition",software_runtime_usable=True,identity={"reader_ready":False},
                  config={"identity_mode":"max_json","mode":"exhibition","hardware_mode":"physical"})
    got=probe.project_health(h,rfid_optional=True)
    assert got["api"]=="ready" and got["roles"]["rfid"]=="failed"
    from deploy.clinical import healer_policy as policy
    state=policy.initial()
    for i,mono in enumerate((1000,16000,31000),1):
        e=policy.Evidence("a"*32,i,mono,1_800_000_000_000+mono,task="running",
            wsl="running",process="owned",api=got["api"],roles=got["roles"],
            sampled_age_ms=0,guest_epoch="b"*32,guest_seq=i,owner_key="c"*64,generation=2)
        state,plan=policy.step(state,e)
        assert plan is None
    assert state["phase"]=="escalated" and state["reason"]=="role_fault"
    h["usb_roles"]["rfid"]="present";h["identity"]["reader_ready"]=True
    assert probe.project_health(h,rfid_optional=True)["roles"]["rfid"]=="ready"
    h["software_runtime_usable"]=False
    assert probe.project_health(h,rfid_optional=True)["api"]=="degraded"


def test_explicit_runtime_true_still_requires_required_roles():
    h=exact_guest(software_runtime_usable=True)
    assert probe.project_health(h)["api"]=="ready"
    h["audio_output_ready"]=False
    assert probe.project_health(h)["api"]=="degraded"


def test_actual_guest_only_with_unknown_config_never_uses_cli_hint():
    h=exact_guest(config={})
    assert probe.project_health(h,rfid_optional=True)["roles"]["rfid"]=="failed"
    assert probe.project_health(h,rfid_optional=True)["api"]=="degraded"


def test_unproven_max_json_flag_and_reader_never_guest_only_compat():
    h=exact_guest(mode="exhibition",config={"identity_mode":"max_json","mode":"exhibition","hardware_mode":"physical"})
    h["usb_roles"]["rfid"]="present"
    got=probe.project_health(h,rfid_optional=True)
    assert got["api"]=="degraded" and got["roles"]["rfid"]=="unknown"
    h["software_runtime_usable"]=True
    got=probe.project_health(h,rfid_optional=True)
    assert got["api"]=="ready" and got["roles"]["rfid"]=="unknown"
    # Runtime API readiness is not overall RFID/service-production proof.
