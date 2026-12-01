"""Offline local clock and persistent 1h/6h weather cache tests."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.foundation.canonical_services import TypedInfoRenderer
from app.foundation.schedule_weather import (
    ProductionScheduleWeatherService,
    ScheduleWeatherProviderError,
    WeatherCacheStore,
    YandexWeatherProvider,
)


def _bundle_payload(obs_dt: datetime, forecast_date: str, temp: float = 4.0,
                    condition: str = "cloudy", fc_min: float = 1.0, fc_max: float = 6.0):
    return {
        "info": {"lat": 59.9343, "lon": 30.3351},
        "geo_object": {"locality": {"name": "Санкт-Петербург"}},
        "fact": {
            "temp": temp,
            "condition": condition,
            "obs_time": int(obs_dt.timestamp()),
        },
        "forecasts": [
            {
                "date": forecast_date,
                "parts": {
                    "day_short": {
                        "condition": "light-rain",
                        "temp_min": fc_min,
                        "temp_max": fc_max,
                        "temp": fc_max,
                    }
                },
            }
        ],
    }


@pytest.mark.asyncio
async def test_weather_cache_serves_repeated_questions_without_api_and_survives_restart(tmp_path):
    tz = ZoneInfo("Europe/Moscow")
    clock = [datetime(2026, 12, 1, 14, 0, tzinfo=tz)]
    calls = 0
    offline = [False]

    class FakeProvider(YandexWeatherProvider):
        async def _fetch_payload(self):
            nonlocal calls
            calls += 1
            if offline[0]:
                raise ScheduleWeatherProviderError("yandex_weather_network_failure")
            return _bundle_payload(clock[0] - timedelta(minutes=10), clock[0].date().isoformat(), temp=3.0)

    cache_path = tmp_path / "weather_cache.json"
    store = WeatherCacheStore(cache_path, now_fn=lambda: clock[0])
    provider = FakeProvider("synthetic-key", 59.93, 30.33, now_fn=lambda: clock[0].timestamp())
    service = ProductionScheduleWeatherService(provider, cache_store=store)

    # First scheduled refresh populates both current & forecast with 1 API call.
    assert await service.refresh_weather_cache() is True
    assert calls == 1

    # Multiple consecutive utterances hit cache only (0 API calls).
    renderer = TypedInfoRenderer(service, {}, None, now=lambda: clock[0])
    for _ in range(5):
        r = await renderer.render("weather", weather_scope="configured_point")
        assert r["text"].startswith("Прогноз погоды на сегодня: сейчас облачно, +3 °C.")
        assert calls == 1

    # Restart offline with existing disk cache: still answers immediately without network!
    offline[0] = True
    store2 = WeatherCacheStore(cache_path, now_fn=lambda: clock[0])
    service2 = ProductionScheduleWeatherService(FakeProvider("synthetic-key", 59.93, 30.33), cache_store=store2)
    assert await service2.refresh_weather_cache() is False  # Not due yet (0 calls)
    assert calls == 1
    r2 = await TypedInfoRenderer(service2, {}, None, now=lambda: clock[0]).render("weather", weather_scope="configured_point")
    assert "сейчас облачно, +3 °C" in r2["text"]


@pytest.mark.asyncio
async def test_weather_outage_distinguishes_stale_current_from_forecast_and_midnight_rollover(tmp_path):
    tz = ZoneInfo("Europe/Moscow")
    clock = [datetime(2026, 12, 1, 10, 0, tzinfo=tz)]
    offline = [False]

    class FakeProvider(YandexWeatherProvider):
        async def _fetch_payload(self):
            if offline[0]:
                raise ScheduleWeatherProviderError("yandex_weather_network_failure")
            return _bundle_payload(clock[0] - timedelta(minutes=5), clock[0].date().isoformat(),
                                   temp=2.0, fc_min=-1.0, fc_max=4.0)

    cache_path = tmp_path / "weather_cache.json"
    store = WeatherCacheStore(cache_path, now_fn=lambda: clock[0])
    provider = FakeProvider("synthetic-key", 59.93, 30.33, now_fn=lambda: clock[0].timestamp())
    service = ProductionScheduleWeatherService(provider, cache_store=store)
    assert await service.refresh_weather_cache() is True

    # Lose network for the rest of the day (> 90m): current becomes stale,
    # provider failure must NOT overwrite cache, and forecast for today is used explicitly!
    offline[0] = True
    clock[0] = datetime(2026, 12, 1, 13, 30, tzinfo=tz)
    assert await service.refresh_weather_cache() is False
    renderer = TypedInfoRenderer(service, {}, None, now=lambda: clock[0])
    fc_res = await renderer.render("weather", weather_scope="configured_point")
    assert fc_res["text"].startswith("По прогнозу на сегодня: небольшой дождь, от -1 до +4 °C.")
    assert "сейчас" not in fc_res["text"].lower()

    # After midnight without network: date rolls over offline, yesterday's forecast is NOT served.
    clock[0] = datetime(2026, 12, 2, 0, 15, tzinfo=tz)
    date_res = await renderer.render("date")
    assert "второе декабря" in date_res["text"]
    with pytest.raises(ScheduleWeatherProviderError, match="weather_cache_unavailable"):
        await renderer.render("weather", weather_scope="configured_point")

    # Network returns: scheduled refresh restores fresh current observation!
    offline[0] = False
    assert await service.refresh_weather_cache() is True
    rec_res = await renderer.render("weather", weather_scope="configured_point")
    assert rec_res["text"].startswith("Прогноз погоды на сегодня: сейчас облачно, +2 °C.")


@pytest.mark.asyncio
async def test_startup_offline_without_cache_fails_honestly(tmp_path):
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    class FailingProvider(YandexWeatherProvider):
        async def _fetch_payload(self):
            raise ScheduleWeatherProviderError("yandex_weather_network_failure")

    store = WeatherCacheStore(tmp_path / "missing.json", now_fn=lambda: now)
    service = ProductionScheduleWeatherService(FailingProvider("k", 59.93, 30.33), cache_store=store)
    assert await service.refresh_weather_cache() is False
    with pytest.raises(ScheduleWeatherProviderError, match="weather_cache_unavailable"):
        await TypedInfoRenderer(service, {}, None, now=lambda: now).render("weather", weather_scope="configured_point")
