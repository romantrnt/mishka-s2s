"""Test-only host diagnostics prove all ingress shares the live-demo guard.

No device, audio, production model or TLS acceptance is simulated as evidence.
"""
from dataclasses import replace
from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from app.foundation.config import Settings
from app.foundation.lifecycle import RuntimeState, StartupLifecycle
from app.foundation.stand import create_stand_app

TOKEN = "synthetic-admission-test-only"
HEADERS = {"x-stand-token": TOKEN}


class Client:
    """Model the public vendor lifecycle, including global clear semantics."""
    def __init__(self):
        self.event = None
        self.clears = 0
        self.pending = deque()
        self.loaded = None
        self.allow_patient = False
        self.reads = 0

    def start(self): return True
    def poll(self):
        if self.event is not None:
            event, self.event = self.event, None
            return event
        if not self.pending:
            return None
        event, card = self.pending.popleft()
        self.loaded = card
        return event
    def patient(self):
        self.reads += 1
        if not self.allow_patient:
            raise AssertionError("unavailable runtime read patient")
        return deepcopy(self.loaded)
    def clear(self):
        self.clears += 1
        self.event = self.loaded = None
        self.pending.clear()
    def close(self): return True

    def scan(self, name, source):
        until = (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat()
        if source == "expo_phone":
            card = {"contract_version": "expo.phone.v1", "valid_until": until,
                    "patient_profile": {"name": name, "age_years": 6, "sex": "unknown", "schedule": []}}
        else:
            card = {"schema_version": 1, "identity": {"first_name": name},
                    "birth": {"age_years": 6, "birth_data_state": "complete"},
                    "record": {"state": "active"}, "rfid": {"state": "active", "valid_until": until},
                    "visit": {"status": "open"}, "acquaintance": {"kind": "first"},
                    "adaptation": {"wheelchair_access": False, "participation_mode": "standing"}}
        self.pending.extend([({"kind": "clear", "reason_code": "scan_started"}, None),
                             ({"kind": "patient_ready"}, card)])


@pytest_asyncio.fixture(params=["local_demo", "expo_phone"])
async def rig(monkeypatch, request):
    client = Client()
    api = create_stand_app(Settings(identity_mode="max_json", stand_access_token=TOKEN), phone_client=client)
    stand = api.state.stand
    # The test changes only DI diagnostics after constructing fake adapters.
    # Normal startup validates and opens real physical dependencies instead.
    status = dict(hid=True, level=True, lighting=True, playback=True, capture=True)
    try:
        with monkeypatch.context() as patch:
            settings = replace(stand.settings, max_client_source=request.param,
                               max_synthetic_data=request.param == "local_demo")
            patch.setattr(stand, "settings", settings)
            patch.setattr(stand.application, "settings", settings)
            patch.setattr(stand, "hardware_mode", "physical")
            patch.setattr(stand, "_hid_status", {"state": "active", "physical_ready": True})
            patch.setattr(stand, "input_adapter", SimpleNamespace(diagnostics=lambda: {
                "ready": status["hid"], "physical_ready": status["hid"] and status["level"],
            }))
            patch.setattr(stand, "lighting_serial", SimpleNamespace(diagnostics=lambda: {"ready": status["lighting"]}))
            patch.setattr(stand, "_lighting_status", {"state": "available"})
            patch.setattr(stand.playback, "readiness", lambda: {"ready": status["playback"]})
            patch.setattr(stand, "audio_input", SimpleNamespace(is_ready=lambda: status["capture"], diagnostics=lambda: {"ready": status["capture"]}))
            patch.setattr(stand, "_headless_audio_status", {"state": "active"})
            # Explicit unit-test seam, never used by normal run_stand.py.
            api.state.lifecycle._state = RuntimeState.READY
            yield api, stand, client, status
    finally:
        await stand.aclose()


def test_guard_is_dynamic_fail_closed_and_never_overrides_shutdown():
    state = {"ready": False}
    gate = StartupLifecycle(admission_guard=lambda: state["ready"])
    gate._state = RuntimeState.READY
    assert not gate.admits_users()
    state["ready"] = True
    assert gate.admits_users()
    gate.begin_shutdown()
    assert not gate.admits_users()
    def broken(): raise RuntimeError("diagnostics unavailable")
    gate = StartupLifecycle(admission_guard=broken)
    gate._state = RuntimeState.READY
    assert not gate.admits_users()


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency", ["hid", "level", "lighting", "playback", "capture"])
async def test_loss_recloses_hid_json_and_http_without_waiting_for_health_poll(rig, dependency):
    api, stand, client, status = rig
    assert stand.physical_hardware_ready()
    assert api.state.lifecycle.admits_users()
    status[dependency] = False
    assert not api.state.lifecycle.admits_users()
    assert not api.state.lifecycle.snapshot()["ready"]
    assert not stand.physical_hardware_ready()
    result = await stand.inject_physical({"type": "SpaceReleased"})
    assert result["reason"] == "runtime_unavailable"
    client.event = {"kind": "patient_ready"}
    boundary = stand.application._max_client_boundary
    assert (await boundary.step())["reason"] == "runtime_unavailable"
    assert client.clears == 0  # An automatic rejection cannot erase a concurrent Max scan.
    assert not stand.application._canonical_profiles
    assert not stand.application._identity_requests and boundary.facts is None
    assert await boundary.step() is None  # No silent reauthorization from Max's retained card.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as http:
        response = await http.post("/stand/handset", headers=HEADERS, json={"state": "up"})
        assert response.status_code == 503
        health = (await http.get("/health")).json()
        assert health["status"] == "degraded"
        if dependency in {"hid", "level"}:
            assert not health["hid"]["physical_ready"]
        assert not health["physical_hardware_ready"]
        assert not health["production_ready"]
        assert health["identity"]["source"] == stand.settings.max_client_source
        assert health["identity"]["synthetic"] is (stand.settings.max_client_source == "local_demo")
        ready = (await http.get("/ready")).json()
        assert not ready["ready"] and not ready["physical_hardware_ready"]
        assert not ready["production_ready"]
    # Cleanup is accepted even when new interactions are closed.
    assert (await stand.inject_physical({"type": "SpacePressed"})).get("reason") != "runtime_unavailable"
    status[dependency] = True
    assert api.state.lifecycle.admits_users()


@pytest.mark.asyncio
async def test_rearm_discards_ambiguous_source_fifo_without_erasing_vendor_and_accepts_fresh_scan(rig):
    api, stand, client, status = rig
    app = stand.application
    boundary = app._max_client_boundary
    status["lighting"] = False
    source = stand.settings.max_client_source
    client.scan("Старыйтест", source)
    assert (await boundary.step())["reason"] == "runtime_unavailable"
    denied_generation = boundary.generation
    status["lighting"] = True
    assert api.state.lifecycle.admits_users()
    # The source FIFO has no capture timestamps; this queued scan is not
    # proven newer than the denied episode's empty-queue rearm.
    client.scan("Очереднойтест", source)
    for _ in range(10):
        result = await boundary.step()
        if result is None:
            break
        assert result["reason"] != "profile_ready"
    else:
        raise AssertionError("source FIFO did not drain")
    assert client.clears == client.reads == 0
    assert client.loaded is not None
    assert not app._canonical_profiles and not app._identity_requests and boundary.facts is None
    assert not boundary._admission_rearm_pending and boundary._fresh_scan_required
    # A new ready without an observed fresh start is still ineligible.
    client.pending.append(({"kind": "patient_ready"}, client.loaded))
    assert (await boundary.step())["reason"] == "fresh_scan_required"
    assert client.clears == client.reads == 0
    assert not app._canonical_profiles
    client.scan("Свежийтест", source)
    client.allow_patient = True
    assert (await boundary.step())["reason"] == "rfid_scan_started"
    assert (await boundary.step())["reason"] == "profile_ready"
    state = app.canonical_runtime.sessions[boundary.session_id]
    assert state.profile_ref and app._identity_scope_live(boundary.session_id)
    current_generation = boundary.generation
    status["lighting"] = False
    # The earlier denied generation has no authority over this new card.
    assert not boundary._ready_current(denied_generation, {"kind": "patient_ready"})
    assert client.clears == 0 and client.loaded is not None
    assert boundary.generation == current_generation
    status["lighting"] = True
    assert app._identity_scope_live(boundary.session_id)


@pytest.mark.asyncio
async def test_reader_unavailable_does_not_disable_anonymous_admission(rig):
    api, stand, client, status = rig
    boundary = stand.application._max_client_boundary
    assert not boundary._reader_ready
    assert api.state.lifecycle.admits_users()
    assert stand.physical_hardware_ready()


@pytest.mark.asyncio
async def test_existing_generic_websocket_rechecks_hardware_before_each_message(rig, monkeypatch):
    api, stand, client, status = rig
    monkeypatch.setattr(stand, "remote_devices", None)
    with TestClient(api).websocket_connect("/ws/stand", headers=HEADERS) as socket:
        status["lighting"] = False
        socket.send_json({"type": "handset_up"})
        response = socket.receive_json()
        assert response["error"]["code"] == "runtime_unavailable"
        assert not stand.application._canonical_profiles


@pytest.mark.asyncio
async def test_panel_observer_remains_available_but_mutation_is_denied(rig):
    api, stand, client, status = rig
    status["lighting"] = False
    with TestClient(api).websocket_connect("/stand/ws", headers=HEADERS) as socket:
        assert socket.receive_json()["type"] == "stand_state"
        socket.send_json({"type": "handset", "state": "up"})
        assert socket.receive_json()["error"]["code"] == "runtime_unavailable"


@pytest.mark.asyncio
async def test_shared_lifecycle_denial_between_max_polls_requires_fresh_rearm(rig):
    api, stand, client, status = rig
    app = stand.application
    boundary = app._max_client_boundary
    assert api.state.lifecycle.admits_users()
    # Existing shared guard observes closure, without Max polling that episode.
    status["lighting"] = False
    assert not api.state.lifecycle.admits_users()
    client.scan("Старыйтест", stand.settings.max_client_source)
    status["lighting"] = True
    assert api.state.lifecycle.admits_users()
    client.allow_patient = True
    for _ in range(10):
        result = await boundary.step()
        if result is None:
            break
        assert result["reason"] != "profile_ready"
    else:
        raise AssertionError("source FIFO did not drain")
    assert client.reads == client.clears == 0
    assert not app._canonical_profiles and not app._identity_requests
    client.allow_patient = True
    client.scan("Свежийтест", stand.settings.max_client_source)
    assert (await boundary.step())["reason"] == "rfid_scan_started"
    assert (await boundary.step())["reason"] == "profile_ready"
    assert app._identity_scope_live(boundary.session_id)


def test_observed_denial_receipt_coalesces_without_extra_checks_or_startup_block():
    checks = []
    opened = True
    def guard():
        checks.append(True)
        return opened
    lifecycle = StartupLifecycle(admission_guard=guard)
    assert not lifecycle.admits_users()
    assert lifecycle.observed_admission_denial_epoch() == 0
    assert checks == []
    lifecycle._state = RuntimeState.READY
    assert lifecycle.admits_users()
    assert lifecycle.observed_admission_denial_epoch() == 0 and len(checks) == 1
    opened = False
    for _ in range(3):
        assert not lifecycle.admits_users()
        assert lifecycle.observed_admission_denial_epoch() == 1
    assert len(checks) == 4
    for _ in range(12):
        assert lifecycle.observed_admission_denial_epoch() == 1
    assert len(checks) == 4  # read-only receipt, no physical probe
    opened = True
    assert lifecycle.admits_users()
    opened = False
    assert not lifecycle.admits_users()
    assert lifecycle.observed_admission_denial_epoch() == 2


@pytest.mark.asyncio
async def test_idle_max_receipt_observes_no_unrequested_live_probe(rig, monkeypatch):
    api, stand, client, status = rig
    lifecycle = api.state.lifecycle
    boundary = stand.application._max_client_boundary
    guards = []
    def checked():
        guards.append(True)
        return True
    monkeypatch.setattr(lifecycle, "_admission_guard", checked)
    assert lifecycle.admits_users()
    for _ in range(5):
        assert await boundary.step() is None
    assert guards == [True]
    client.allow_patient = True
    client.scan("Первыйтест", stand.settings.max_client_source)
    assert (await boundary.step())["reason"] == "rfid_scan_started"
    assert (await boundary.step())["reason"] == "profile_ready"
    assert stand.application._identity_scope_live(boundary.session_id)
