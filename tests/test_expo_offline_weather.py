from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from app.foundation.canonical_services import TypedInfoRenderer
from app.foundation.schedule_weather import (
    ScheduleWeatherProviderError,
    WeatherCacheStore,
    YandexWeatherProvider,
)


def _provider() -> YandexWeatherProvider:
    return YandexWeatherProvider(
        api_key="dummy-key",
        latitude=59.9343,
        longitude=30.3351,
        endpoint="https://api.weather.yandex.ru/v2/forecast",
    )


def test_offline_weather_cache_fresh_forecast_stale_and_expired(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MISHKA_OFFLINE_MODE", "true")
    provider = _provider()
    cache_path = tmp_path / "weather_cache.json"
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    store = WeatherCacheStore(cache_path=cache_path)
    store.bind_provider(provider)
    cfg = store._configuration_id()

    # 1. Missing cache -> weather_cache_unavailable
    with pytest.raises(ScheduleWeatherProviderError, match="weather_cache_unavailable"):
        store.read_weather(now_dt=now)

    # 2. Fresh current -> kind="current"
    cache_path.write_text(
        json.dumps({
            "configuration_id": cfg,
            "current": {
                "summary": "облачно, +2 °C",
                "temperature_c": 2,
                "condition": "cloudy",
                "source": "yandex_weather",
                "observed_at": (now - timedelta(minutes=30)).isoformat(),
                "fetched_at": (now - timedelta(minutes=30)).isoformat(),
            },
        }),
        encoding="utf-8",
    )
    store._data = None
    cur = store.read_weather(now_dt=now)
    assert cur["kind"] == "current"

    # 3. Today forecast when current is older than max_current_age_s -> kind="forecast"
    cache_path.write_text(
        json.dumps({
            "configuration_id": cfg,
            "current": {
                "summary": "облачно, +2 °C",
                "temperature_c": 2,
                "condition": "cloudy",
                "source": "yandex_weather",
                "observed_at": (now - timedelta(hours=10)).isoformat(),
            },
            "forecast": {
                "date": "2026-12-06",
                "summary": "небольшой снег, 0 °C",
                "temperature_c": 0,
                "condition": "light-snow",
                "source": "yandex_weather",
                "fetched_at": (now - timedelta(hours=10)).isoformat(),
            },
        }),
        encoding="utf-8",
    )
    store._data = None
    fc = store.read_weather(now_dt=now)
    assert fc["kind"] == "forecast"

    # 4. Yesterday forecast (<48h) -> kind="cached_stale" + honest wording
    stale_ts = (now - timedelta(hours=30)).isoformat()
    cache_path.write_text(
        json.dumps({
            "configuration_id": cfg,
            "forecast": {
                "date": "2026-12-05",
                "summary": "ясно, -1 °C",
                "temperature_c": -1,
                "condition": "clear",
                "source": "yandex_weather",
                "fetched_at": stale_ts,
            },
        }),
        encoding="utf-8",
    )
    store._data = None
    stale = store.read_weather(now_dt=now)
    assert stale["kind"] == "cached_stale"
    assert stale["cached_at"] == stale_ts
    spoken = TypedInfoRenderer._weather_text(stale)
    assert "По сохранённым данным погоды" in spoken
    assert "Без интернета" in spoken

    # 5. Expired (>48h) -> weather_cache_unavailable
    old_ts = (now - timedelta(hours=50)).isoformat()
    cache_path.write_text(
        json.dumps({
            "configuration_id": cfg,
            "current": {
                "summary": "ясно, -1 °C",
                "temperature_c": -1,
                "condition": "clear",
                "source": "yandex_weather",
                "observed_at": old_ts,
            },
        }),
        encoding="utf-8",
    )
    store._data = None
    with pytest.raises(ScheduleWeatherProviderError, match="weather_cache_unavailable"):
        store.read_weather(now_dt=now)

    # 6. Offline mode skips refresh_if_due and configured_city network calls
    async def _fail_fetch(*args, **kwargs):
        raise AssertionError("network fetch must not run in offline mode")

    monkeypatch.setattr(provider, "fetch_bundle", _fail_fetch)
    assert asyncio.run(store.refresh_if_due(provider, now_dt=now, force=True)) is False
    # Use a synthetic reverse-geocoder cache, never the stand's runtime files.
    import hashlib
    endpoint = "https://nominatim.openstreetmap.org/reverse"
    monkeypatch.setenv("MISHKA_WEATHER_GEOCODER_URL", endpoint)
    key = hashlib.sha256(json.dumps((endpoint, provider.latitude, provider.longitude)).encode()).hexdigest()
    provider._city_cache_path = tmp_path / "weather-city.json"
    provider._city_cache_path.write_text(json.dumps({key: {"city": "Санкт-Петербург"}}))
    assert asyncio.run(provider.configured_city(allow_network=True)) == "Санкт-Петербург"
    provider._city_cache = {}
    provider._city_cache_path = tmp_path / "missing_city.json"
    assert asyncio.run(provider.configured_city(allow_network=True)) is None
