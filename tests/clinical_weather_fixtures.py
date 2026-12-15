"""Offline provider isolation for legacy current-weather contracts."""
import pytest


@pytest.fixture(autouse=True)
def isolated_reserve(monkeypatch):
    """This suite isolates the primary. Clinical reserve tests supply their own data."""
    from app.foundation import schedule_weather as weather
    async def no_city(*args, **kwargs):
        return None
    async def no_forecast(*args, **kwargs):
        raise weather.ScheduleWeatherProviderError("synthetic_reserve_down")
    monkeypatch.setattr(weather, "lookup_city_weather_open_meteo", no_city)
    monkeypatch.setattr(weather, "fetch_open_meteo_7day", no_forecast)
