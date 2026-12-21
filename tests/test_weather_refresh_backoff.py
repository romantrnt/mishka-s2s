"""Primary weather refresh failures must back off instead of hammering every minute."""
from datetime import datetime, timezone

import pytest

from app.foundation import schedule_weather
from app.foundation.schedule_weather import (
    ScheduleWeatherProviderError,
    WeatherCacheStore,
    YandexWeatherProvider,
)


def _provider():
    return YandexWeatherProvider(
        api_key="test-key",
        latitude=59.9343,
        longitude=30.3351,
        endpoint="https://weather.example.invalid/v2/forecast",
        timeout_s=1.0,
    )


@pytest.mark.asyncio
async def test_primary_weather_failure_backs_off_background_polls_but_allows_forced_retry(
    tmp_path, monkeypatch,
):
    clock = [1000.0]
    monkeypatch.setattr(schedule_weather.time, "monotonic", lambda: clock[0])
    now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    provider = _provider()
    store = WeatherCacheStore(tmp_path / "weather.json", now_fn=lambda: now)

    async def no_open_meteo(*args, **kwargs):
        raise TimeoutError("open_meteo_timeout")

    calls: list[str] = []

    async def flaky_primary():
        calls.append("primary")
        if len(calls) <= 2:
            raise ScheduleWeatherProviderError("primary_timeout")
        return {
            "current": {
                "summary": "облачно, -1 °C",
                "temperature_c": -1,
                "condition": "cloudy",
                "source": "yandex_weather",
                "observed_at": now.isoformat(),
                "city": "Санкт-Петербург",
            },
            "forecast": None,
        }

    monkeypatch.setattr(schedule_weather, "fetch_open_meteo_7day", no_open_meteo)
    monkeypatch.setattr(provider, "fetch_bundle", flaky_primary)

    # First background poll attempts primary and fails -> arms PRIMARY_RETRY_S backoff.
    assert await store.refresh_if_due(provider, now_dt=now, force=False) is False
    assert calls == ["primary"]

    # Subsequent 60-second background polls inside the backoff window must not hammer primary.
    clock[0] += 60.0
    assert await store.refresh_if_due(provider, now_dt=now, force=False) is False
    clock[0] += 120.0
    assert await store.refresh_if_due(provider, now_dt=now, force=False) is False
    assert calls == ["primary"]

    # Explicit force=True (e.g. child asks for weather) still tries immediately.
    assert await store.refresh_if_due(provider, now_dt=now, force=True) is False
    assert calls == ["primary", "primary"]

    # After the backoff window expires, background refresh recovers and clears backoff.
    clock[0] += store.PRIMARY_RETRY_S + 1.0
    assert await store.refresh_if_due(provider, now_dt=now, force=False) is True
    assert calls == ["primary", "primary", "primary"]
    assert store._primary_retry_at == 0.0
    assert store.read_weather(now_dt=now)["source"] == "yandex_weather"


@pytest.mark.asyncio
async def test_rebinding_provider_clears_primary_backoff_and_respects_longer_rate_limit(
    tmp_path, monkeypatch,
):
    clock = [2000.0]
    monkeypatch.setattr(schedule_weather.time, "monotonic", lambda: clock[0])
    now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    first = _provider()
    second = _provider()
    store = WeatherCacheStore(tmp_path / "weather.json", now_fn=lambda: now)

    async def no_open_meteo(*args, **kwargs):
        raise TimeoutError("open_meteo_timeout")

    first_calls = 0
    second_calls = 0

    async def rate_limited():
        nonlocal first_calls
        first_calls += 1
        first._retry_after_monotonic = clock[0] + 1800.0
        raise ScheduleWeatherProviderError("yandex_weather_rate_limited")

    async def second_ok():
        nonlocal second_calls
        second_calls += 1
        return {
            "current": {
                "summary": "ясно, -2 °C",
                "temperature_c": -2,
                "condition": "clear",
                "source": "yandex_weather",
                "observed_at": now.isoformat(),
                "city": "Санкт-Петербург",
            },
            "forecast": None,
        }

    monkeypatch.setattr(schedule_weather, "fetch_open_meteo_7day", no_open_meteo)
    monkeypatch.setattr(first, "fetch_bundle", rate_limited)
    monkeypatch.setattr(second, "fetch_bundle", second_ok)

    assert await store.refresh_if_due(first, now_dt=now, force=False) is False
    assert first_calls == 1
    # Still inside the 1800s Retry-After even after 300s PRIMARY_RETRY_S.
    clock[0] += store.PRIMARY_RETRY_S + 10.0
    assert await store.refresh_if_due(first, now_dt=now, force=False) is False
    assert first_calls == 1

    # Rebinding a new provider clears store backoff immediately.
    assert await store.refresh_if_due(second, now_dt=now, force=False) is True
    assert second_calls == 1
