"""Local API/security and real configuration ownership; no providers or devices run."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio

from app.foundation.config import Settings
from app.foundation.remote_access import PrivateStandGateway
from app.foundation.runtime_settings import MAX_FILE_BYTES, RuntimeSettingsError
from app.foundation.runtime_settings_control import RuntimeSettingsControl, install_runtime_settings
from app.foundation.s2s import (BoundedConversationEngine, MockPlaybackController, MockTTSProvider,
                                OllamaLLMProvider, RetryingLLMProvider, RVCProvider, S2SConfig)

TOKEN = "synthetic_settings_token_" + "a" * 48
ORIGIN = "http://stand.test"


class Playback:
    def __init__(self):
        self.output_volume_percent = self.applied_output_volume_percent = 100

    def configure_output_volume(self, value):
        self.output_volume_percent = value

    def start_next(self):
        self.applied_output_volume_percent = self.output_volume_percent


def make_stand(tmp_path):
    settings = Settings(history_db=str(tmp_path / "history.sqlite3"), stand_access_token=TOKEN)
    llm = OllamaLLMProvider("http://unused.invalid", "synthetic", 1, temperature=.2, max_tokens=96)
    engine = BoundedConversationEngine(RetryingLLMProvider(llm), MockTTSProvider(), RVCProvider(),
                                       MockPlaybackController(), S2SConfig(), settings=settings)
    app = SimpleNamespace(bounded_s2s=engine, s2s_audio=SimpleNamespace(ingress={}, pending_tasks={}),
                          runtime_manager=None, maintenance_busy=lambda: False)
    return SimpleNamespace(settings=settings, application=app, playback=Playback(),
                           audio_input=SimpleNamespace(gain=1.))


def rows(snapshot):
    return {row["key"]: row for row in snapshot["parameters"]}


async def save(manager, changes):
    revision = manager.store.revision
    return await manager.update(revision, changes, expected_etag='"' + revision + '"')


def test_defaults_and_unsupported_capabilities_are_honest(tmp_path):
    stand = make_stand(tmp_path)
    stand.playback = SimpleNamespace()
    stand.audio_input = None
    stand.application.bounded_s2s.llm = SimpleNamespace()
    manager = RuntimeSettingsControl(stand)
    result = manager.snapshot()
    values = rows(result)
    assert values["audio.output_volume_percent"]["supported"] is False
    assert values["audio.microphone_gain"]["supported"] is False
    assert values["llm.temperature"]["supported"] is False
    assert values["dialogue.max_response_chars"]["applied_value"] == 320
    assert values["lighting.menu_wave_stage_ms"]["applied_value"] is None
    assert all(values[key]["status"] == "unsupported" for key in ("voice.pitch", "voice.rate", "lighting.brightness"))
    assert result["restart"]["supported"] is False
    assert not manager.store.path.exists()
    public = json.dumps(result)
    assert TOKEN not in public and str(tmp_path) not in public


@pytest.mark.asyncio
async def test_real_engine_payload_chunk_parser_history_and_persistence(tmp_path):
    stand = make_stand(tmp_path)
    manager = RuntimeSettingsControl(stand)
    original_config = stand.application.bounded_s2s.config
    result = await save(manager, {"llm.temperature": .5, "llm.max_tokens": 128,
                                 "dialogue.max_response_chars": 480, "tts.max_chunk_chars": 320,
                                 "tts.first_chunk_chars": 160, "dialogue.history_entries": 4,
                                 "dialogue.history_chars": 1024, "audio.microphone_gain": 1.5})
    engine = stand.application.bounded_s2s
    payload = engine.llm.delegate._payload([], False)
    assert payload["options"]["temperature"] == .5 and payload["options"]["num_predict"] == 128
    assert engine.config is not original_config and original_config.max_response_chars == 320
    assert engine.config.max_chunk_chars == 320 and engine.config.first_chunk_chars == 160
    assert engine.consumer.max_chars == 1920
    assert len(engine._bound_history([(f"child-{i}", f"bear-{i}") for i in range(10)])) <= 4
    assert stand.audio_input.gain == 1.5
    assert all(rows(result)[key]["status"] == "applied" for key in ("llm.temperature", "tts.max_chunk_chars", "audio.microphone_gain"))
    await manager.aclose()
    restarted = RuntimeSettingsControl(make_stand(tmp_path))
    assert restarted.engine.config.max_response_chars == 480
    assert restarted.llm.max_tokens == 128 and restarted.capture.gain == 1.5
    assert restarted.store.revision == result["revision"]
    await restarted.aclose()


@pytest.mark.asyncio
async def test_next_playback_and_effect_report_actual_snapshot(tmp_path):
    stand = make_stand(tmp_path)
    manager = RuntimeSettingsControl(stand)
    assert manager.effect_value("lighting.menu_wave_stage_ms", 120) == 120
    result = await save(manager, {"audio.output_volume_percent": 40, "lighting.menu_wave_stage_ms": 240})
    values = rows(result)
    assert stand.playback.output_volume_percent == 40
    assert values["audio.output_volume_percent"]["applied_value"] == 100
    assert values["audio.output_volume_percent"]["status"] == "pending_next_action"
    assert values["lighting.menu_wave_stage_ms"]["applied_value"] == 120
    assert values["lighting.menu_wave_stage_ms"]["status"] == "pending_next_action"
    stand.playback.start_next()
    assert manager.effect_value("lighting.menu_wave_stage_ms", 120) == 240
    assert rows(manager.snapshot())["audio.output_volume_percent"]["status"] == "applied"
    assert rows(manager.snapshot())["lighting.menu_wave_stage_ms"]["status"] == "applied"
    assert manager._task is None
    await manager.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("busy_owner", ["ingress", "safety", "audio", "queue", "turn", "retiring", "vad", "native", "physical", "story", "game_safety", "frames", "collection", "recovery"])
async def test_active_work_defers_atomic_config_until_quiet(tmp_path, busy_owner):
    stand = make_stand(tmp_path)
    manager = RuntimeSettingsControl(stand)
    gate = asyncio.get_running_loop().create_future()
    app = stand.application
    if busy_owner == "ingress": app._runtime_ingress = {gate: object()}
    elif busy_owner == "safety": app._engagement_ingress = {"synthetic": 1}
    elif busy_owner == "audio": app._active_audio = {"synthetic": object()}
    elif busy_owner == "queue": app.bounded_s2s.active_queues = {"synthetic": object()}
    elif busy_owner == "turn": app.bounded_s2s.active_tasks = {"synthetic": gate}
    elif busy_owner == "retiring": app.bounded_s2s.retiring_tasks = {gate: "synthetic"}
    elif busy_owner == "vad": app.s2s_audio.ingress = {"synthetic": SimpleNamespace(active=True)}
    elif busy_owner == "native": app.runtime_manager = SimpleNamespace(tts=SimpleNamespace(native_worker_snapshot=lambda: {"active_jobs": 1}))
    elif busy_owner == "physical": stand._physical_pending_count = 1
    elif busy_owner == "story": app._personal_story_jobs = {gate}
    elif busy_owner == "game_safety": app._game_speech_checks = {gate: object()}
    elif busy_owner == "frames":
        stand._headless_audio_queue = asyncio.Queue()
        stand._headless_audio_queue.put_nowait(object())
    elif busy_owner == "collection": stand._audio_collection_leases = {"synthetic": object()}
    elif busy_owner == "recovery": app.runtime_manager = SimpleNamespace(_recovery_running=True)
    old_config = manager.engine.config
    result = await save(manager, {"dialogue.max_response_chars": 480, "llm.temperature": .6})
    assert manager.engine.config is old_config and manager.llm.temperature == .2
    assert rows(result)["dialogue.max_response_chars"]["status"] == "pending_next_action"
    app._runtime_ingress = app._engagement_ingress = app._active_audio = {}
    app.bounded_s2s.active_tasks = app.bounded_s2s.active_queues = app.bounded_s2s.retiring_tasks = {}
    app.s2s_audio.ingress = {}
    app.runtime_manager = None
    app._personal_story_jobs = set()
    app._game_speech_checks = {}
    stand._physical_pending_count = 0
    stand._headless_audio_queue = None
    stand._audio_collection_leases = {}
    # The visit may remain open: only the completed work boundary matters for a new turn.
    app.maintenance_busy = lambda: True
    async with asyncio.timeout(1):
        while manager.engine.config.max_response_chars != 480:
            await asyncio.sleep(.01)
    assert manager.llm.temperature == .6 and manager.engine.consumer.max_chars == 1920
    assert not gate.done()
    gate.cancel()
    await manager.aclose()


@pytest.mark.asyncio
async def test_microphone_waits_for_visit_end_and_shutdown_stops_pending(tmp_path):
    stand = make_stand(tmp_path)
    manager = RuntimeSettingsControl(stand)
    stand.application.maintenance_busy = lambda: True
    result = await save(manager, {"audio.microphone_gain": 2.})
    assert stand.audio_input.gain == 1.
    assert rows(result)["audio.microphone_gain"]["status"] == "pending_next_action"
    assert manager._task is not None
    stand.application.maintenance_busy = lambda: False
    async with asyncio.timeout(1):
        while stand.audio_input.gain != 2.:
            await asyncio.sleep(.01)
    stand.application.maintenance_busy = lambda: True
    await save(manager, {"audio.microphone_gain": 2.5})
    task = manager._task
    await manager.aclose()
    assert task.done() and stand.audio_input.gain == 2.


@pytest_asyncio.fixture
async def api_client(tmp_path):
    stand = make_stand(tmp_path)
    api = FastAPI()
    manager = install_runtime_settings(api, stand)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url=ORIGIN,
                                 headers={"x-stand-token": TOKEN}) as client:
        yield client, manager
    await manager.aclose()


async def headers(client):
    response = await client.get("/stand/operator/settings")
    assert response.status_code == 200 and set(response.headers["cache-control"].split(", ")) == {"no-store"}
    snapshot = response.json()
    return snapshot, {"x-operator-csrf": snapshot["csrf_token"], "if-match": snapshot["revision"], "origin": ORIGIN}


@pytest.mark.asyncio
async def test_api_round_trip_conflict_replay_and_reset(api_client):
    client, manager = api_client
    snapshot, proof = await headers(client)
    body = {"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 200}}
    first = await client.patch("/stand/operator/settings", json=body, headers=proof)
    assert first.status_code == 200
    assert first.headers["etag"] == '"' + first.json()["revision"] + '"'
    for _ in range(2):
        replay = await client.patch("/stand/operator/settings", json=body, headers=proof)
        assert replay.status_code == 409 and replay.json()["error"]["code"] == "revision_conflict"
    updated, proof = await headers(client)
    proof["if-match"] = '"' + updated["revision"] + '"'
    reset = await client.patch("/stand/operator/settings", json={"revision": updated["revision"], "changes": {"lighting.menu_wave_stage_ms": 120}}, headers=proof)
    assert reset.status_code == 200 and manager.store.values()["lighting.menu_wave_stage_ms"] == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("fault,status", [("no_auth", 401), ("bad_auth", 401), ("csrf", 403), ("no_csrf", 403),
                                        ("origin", 403), ("null_origin", 403), ("fetch_site", 403),
                                        ("no_match", 428), ("wrong_match", 409), ("media_type", 422)])
async def test_api_fails_closed_before_mutation(api_client, fault, status):
    client, manager = api_client
    snapshot, proof = await headers(client)
    original = manager.store.revision
    if fault == "no_auth": client.headers.pop("x-stand-token")
    elif fault == "bad_auth": client.headers["x-stand-token"] = "wrong"
    elif fault == "csrf": proof["x-operator-csrf"] = "wrong"
    elif fault == "no_csrf": proof.pop("x-operator-csrf")
    elif fault == "origin": proof["origin"] = "https://foreign.invalid"
    elif fault == "null_origin": proof["origin"] = "null"
    elif fault == "fetch_site": proof["sec-fetch-site"] = "cross-site"
    elif fault == "no_match": proof.pop("if-match")
    elif fault == "wrong_match": proof["if-match"] = "wrong"
    elif fault == "media_type": proof["content-type"] = "text/plain"
    response = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 200}}, headers=proof)
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    assert manager.store.revision == original and not manager.store.path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["[]", "{}", '{"revision":"X","changes":{},"extra":1}',
                                 '{"revision":"X","changes":{},"revision":"X"}',
                                 '{"revision":"X","changes":{"llm.temperature":NaN}}',
                                 '{"revision":"X","changes":{"lighting.menu_wave_stage_ms":180,"lighting.menu_wave_stage_ms":200}}',
                                 " " * (MAX_FILE_BYTES + 1), '{"revision":"X","changes":{"lighting.menu_wave_stage_ms":true}}',
                                 '{"revision":"X","changes":{"patient_name":"synthetic"}}'])
async def test_strict_closed_bounded_json(api_client, raw):
    client, manager = api_client
    snapshot, proof = await headers(client)
    response = await client.patch("/stand/operator/settings", content=raw.replace('"X"', '"'+snapshot["revision"]+'"'),
                                  headers={**proof, "content-type": "application/json"})
    assert response.status_code == 422 and not manager.store.path.exists()


@pytest.mark.asyncio
async def test_inner_cookie_writes_need_origin_but_machine_header_may_omit_it(api_client):
    client, manager = api_client
    snapshot, proof = await headers(client)
    proof.pop("origin")
    body = {"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 200}}
    client.headers.pop("x-stand-token")
    client.cookies.set("stand_token", TOKEN)
    denied = await client.patch("/stand/operator/settings", json=body, headers=proof)
    assert denied.status_code == 403
    accepted = await client.patch("/stand/operator/settings", json=body, headers={**proof, "origin": ORIGIN})
    assert accepted.status_code == 200
    snapshot, proof = await headers(client)
    proof.pop("origin")
    client.cookies.clear()
    client.headers["x-stand-token"] = TOKEN
    response = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 240}}, headers=proof)
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_gateway_verified_external_origin_cookie_and_forged_forwarded_headers(tmp_path):
    stand = make_stand(tmp_path)
    api = FastAPI()
    manager = install_runtime_settings(api, stand)
    gateway = PrivateStandGateway(api, token=TOKEN, allowed_origins=["https://external.test"], secure_cookie=False, allow_api_token=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url=ORIGIN,
                                 auth=("mishka", TOKEN)) as client:
        snapshot, proof = await headers(client)
        proof["origin"] = "https://external.test"
        client.auth = None
        accepted = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 200}}, headers=proof)
        assert accepted.status_code == 200
        assert client.cookies.get("stand_session")
        snapshot, proof = await headers(client)
        proof.pop("origin")
        denied = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 240}}, headers={**proof, "x-forwarded-host": "external.test", "x-forwarded-proto": "https", "operator-origin-verified": "true"})
        assert denied.status_code == 403
    await manager.aclose()


@pytest.mark.asyncio
async def test_bad_store_disables_optional_panel_without_overwriting(tmp_path):
    directory = tmp_path / "operator-settings"
    directory.mkdir(mode=0o700)
    path = directory / "settings.json"
    path.write_text("corrupt synthetic content")
    path.chmod(0o600)
    stand = make_stand(tmp_path)
    api = FastAPI()
    manager = install_runtime_settings(api, stand)
    assert manager.store is None and stand.application.bounded_s2s.config.max_response_chars == 320
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url=ORIGIN, headers={"x-stand-token": TOKEN}) as client:
        response = await client.get("/stand/operator/settings")
        assert response.status_code == 503
        assert str(path) not in response.text
    assert path.read_text() == "corrupt synthetic content"
    await manager.aclose()


@pytest.mark.asyncio
async def test_persistence_failure_does_not_apply_partial_runtime(api_client, monkeypatch):
    client, manager = api_client
    snapshot, proof = await headers(client)
    def fail(*args, **kwargs):
        raise RuntimeSettingsError("persistence_failed")
    monkeypatch.setattr(manager.store, "update", fail)
    response = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"dialogue.max_response_chars": 480, "llm.temperature": .5}}, headers=proof)
    assert response.status_code == 503
    assert manager.engine.config.max_response_chars == 320 and manager.llm.temperature == .2


@pytest.mark.asyncio
async def test_real_stand_gateway_cookie_assets_and_settings_before_ready(tmp_path):
    from app.foundation.stand import create_stand_app
    api = create_stand_app(Settings(profile="mock", stand_access_token=TOKEN,
                                   history_db=str(tmp_path / "history.sqlite3"),
                                   dialogue_journal_dir=str(tmp_path / "journal"),
                                   story_archive_dir=str(tmp_path / "stories")))
    stand = api.state.stand
    gateway = PrivateStandGateway(api, token=TOKEN, allowed_origins=[ORIGIN], secure_cookie=False)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url=ORIGIN,
                                     auth=("mishka", TOKEN)) as client:
            op_doc = await client.get("/console/operator")
            assert op_doc.status_code == 200 and "operator-settings.js" not in op_doc.text
            document = await client.get("/console")
            assert document.status_code == 200 and "operator-settings.js" in document.text
            client.auth = None
            for path in ("/console/operator-settings.js", "/console/operator-settings.css"):
                assert (await client.get(path)).status_code == 200
            snapshot, proof = await headers(client)
            assert stand.runtime_controls is stand.application.runtime_controls
            assert rows(snapshot)["audio.output_volume_percent"]["supported"] is False
            assert api.state.lifecycle.admits_users() is False
            response = await client.patch("/stand/operator/settings", json={"revision": snapshot["revision"], "changes": {"lighting.menu_wave_stage_ms": 200}}, headers=proof)
            assert response.status_code == 200
            assert stand.runtime_controls.effect_value("lighting.menu_wave_stage_ms", 120) == 200
            assert stand.runtime_controls.store.path == tmp_path / "operator-settings" / "settings.json"
    finally:
        await stand.aclose()
    assert stand.runtime_controls._closed is True
