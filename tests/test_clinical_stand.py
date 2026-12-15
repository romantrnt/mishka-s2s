"""Clinical venue on the existing exhibition policy. Synthetic data only."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.foundation import max_client_runtime as mx, schedule_weather as w
from app.foundation.canonical_services import TypedInfoRenderer, weather_request_scope
from app.foundation.config import Settings, SettingsError
from app.foundation.lighting import ExhibitionLightingEngine, FakeLightingOutput
from app.foundation.stand import create_stand_app
from app.foundation.system_prompt import build_system_prompt


@pytest.fixture(autouse=True)
def clinic(monkeypatch):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "clinical")


def test_venue_locked_even_for_stale_operator_and_simulator(monkeypatch):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "exhibition")
    monkeypatch.setenv("MISHKA_PROFILE", "mock")
    monkeypatch.setenv("MISHKA_HARDWARE_MODE", "simulator")
    monkeypatch.setenv("STAND_ACCESS_TOKEN", "synthetic-clinic-token")
    settings = Settings.from_env()
    assert settings.venue_context == "clinical"
    assert settings.runtime_mode == "exhibition"
    with pytest.raises(SettingsError, match="exhibition session policy"):
        replace(settings, runtime_mode="clinical", identity_mode="max_json").validate()
    prompt = build_system_prompt(profile=None, venue_context=settings.venue_context)
    assert "«Наше Здоровье» в Санкт-Петербурге" in prompt and "Крокус" not in prompt
    with TestClient(create_stand_app(settings)) as client:
        headers = {"x-stand-token": "synthetic-clinic-token"}
        for _ in range(2):
            assert client.get("/stand/health", headers=headers).json()["venue_context"] == "clinical"
            blocked = client.post("/stand/operator/venue-context", headers=headers,
                                  json={"venue_context": "exhibition"})
            assert blocked.status_code == 422


def test_idle_dark_after_boot_rfid_cancel_error_and_reconnect():
    output = FakeLightingOutput()
    engine = ExhibitionLightingEngine(output, background_scheduler=False)
    def dark(now):
        assert engine.effect == "idle"
        assert len(output.snapshot()) == 18 and not any(output.snapshot().values())
        count = len(output.commands)
        engine.advance(now + 10.)
        assert len(output.commands) == count
    engine.start_standby(now=0.)
    dark(0.)
    engine.start_rfid_reading(now=12.)
    assert any(output.snapshot().values())
    engine.start_rfid_accepted(now=13.)
    engine.advance(14.)
    assert engine.breathing_phase == "rfid_standby" and any(output.snapshot().values())
    engine.reset_to_standby(now=15.)
    dark(15.)
    for i, method in enumerate([engine.start_rfid_rejected, engine.start_cancel_fade,
                                engine.start_error_return]):
        now = 30. + i * 20
        method(now=now, **({"to_standby": True} if i else {}))
        assert any(output.snapshot().values())
        engine.advance(now + 1.)
        dark(now + 1.)


def test_recovery_only_for_synthetic_exhibition_never_renew_clinical(monkeypatch):
    values = dict(runtime_mode="exhibition", venue_context="clinical", max_synthetic_data=True,
                  max_client_source="local_demo", identity_mode="max_json")
    settings = SimpleNamespace(**values)
    assert mx._synthetic_demo_recovery_enabled(settings)
    assert not mx._synthetic_expo_renew_enabled(settings)
    def unavailable(_):
        raise mx.MaxClientStartupError("max_demo_state_unavailable")
    monkeypatch.setattr(mx, "open_configured_client", unavailable)
    assert isinstance(mx._client_for_startup(settings), mx._LocalDemoRetryClient)
    for change in (dict(runtime_mode="clinical"), dict(max_synthetic_data=False),
                   dict(max_client_source="expo_phone")):
        with pytest.raises(mx.MaxClientStartupError):
            mx._client_for_startup(SimpleNamespace(**(values | change)))


def test_offline_petersburg_without_city_name_and_explicit_city(monkeypatch, tmp_path):
    monkeypatch.setenv("MISHKA_OFFLINE_MODE", "false")
    now = datetime.now(timezone.utc)
    point = (59.9343, 30.3351)
    cache = tmp_path / "weather_cache.json"
    provider = w.YandexWeatherProvider("synthetic", *point, city_cache_path=tmp_path / "city.json")
    calls = []

    async def primary():
        calls.append(("primary", provider.latitude, provider.longitude))
        raise OSError("synthetic outage")

    async def reserve(lat, lon, **kwargs):
        calls.append(("reserve", lat, lon))
        days = [(now.date() + timedelta(days=i)).isoformat() for i in range(7)]
        return {"lat": lat, "lon": lon, "fetched_at": now.isoformat(),
                "daily": {d: {"date": d, "summary": "ясно, +7 °C", "temperature_c": 7,
                              "condition": "clear", "source": "open_meteo"} for d in days}}

    monkeypatch.setattr(provider, "fetch_bundle", primary)
    monkeypatch.setattr(w, "fetch_open_meteo_7day", reserve)
    store = w.WeatherCacheStore(cache)
    assert asyncio.run(store.refresh_if_due(provider, now_dt=now))
    assert calls == [("reserve", *point), ("primary", *point)]
    monkeypatch.setenv("MISHKA_OFFLINE_MODE", "true")
    service = w.ProductionScheduleWeatherService(provider, cache_store=w.WeatherCacheStore(cache))
    renderer = TypedInfoRenderer(service, None, None)
    def answer(place):
        q = "Какая погода " + place + "?"
        return asyncio.run(renderer.render("weather", weather_scope=weather_request_scope(q), weather_query=q))
    for where in ("", "у нас", "в клинике", "в Питере", "в Петербурге", "в Санкт-Петербурге", "в СПб"):
        assert answer(where).get("source") == "open_meteo", where
    assert "нет интернета" in answer("в Москве")["text"]
    assert "source" not in answer("у нас завтра")
    wrong = w.WeatherCacheStore(cache)
    wrong.bind_provider(w.YandexWeatherProvider("synthetic", 55.824582, 37.388286))
    with pytest.raises(w.ScheduleWeatherProviderError):
        wrong.read_weather(now_dt=now)

    async def named(city, **kwargs):
        assert city in {"самаре", "москве"}
        return {"source": "open_meteo", "city": {"самаре": "Самара", "москве": "Москва"}[city], "summary": "пасмурно"}
    monkeypatch.setenv("MISHKA_OFFLINE_MODE", "false")
    monkeypatch.setattr(w, "lookup_city_weather_open_meteo", named)
    assert "Самара" in answer("в Самаре")["text"]
    assert "Москва" in answer("в Москве")["text"]
    assert answer("у нас").get("source") == "open_meteo"
