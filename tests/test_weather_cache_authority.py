"""Synthetic provider/cache failures reach the normal spoken weather input."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from clinical_weather_fixtures import isolated_reserve

from app.foundation.schedule_weather import (
    ProductionScheduleWeatherService, ScheduleWeatherProviderError,
    WeatherCacheStore, YandexWeatherProvider,
)
from test_contextual_game_flow import Harness
from test_scene_menu_runtime import Render


class Provider(YandexWeatherProvider):
    def __init__(self, clock, *, latitude=59.9, longitude=30.3, endpoint=None):
        super().__init__('synthetic-key', latitude, longitude, endpoint=endpoint,
                         now_fn=lambda: clock[0].timestamp())
        self.clock, self.calls, self.offline = clock, 0, False
        self.part = {'condition': 'clear', 'temp_min': -2, 'temp_max': 4, 'temp_avg': 2}
        self.city = 'Санкт-Петербург'
        self.observation_age = timedelta(minutes=5)

    async def _fetch_payload(self):
        self.calls += 1
        if self.offline:
            raise ScheduleWeatherProviderError('synthetic_offline')
        now = self.clock[0]
        return {'info': {}, 'geo_object': {'locality': {'name': self.city}},
                'fact': {'temp': 3, 'condition': 'cloudy',
                         'obs_time': (now - self.observation_age).timestamp()},
                'forecasts': [{'date': now.date().isoformat(), 'parts': {'day_short': self.part}}]}


async def spoken(service, question='Какая погода сегодня?'):
    # A failed or stale point may trigger the Expo on-demand refresh.
    # Test cache authority with the external network explicitly offline.
    patch = pytest.MonkeyPatch()
    patch.setenv("MISHKA_OFFLINE_MODE", "true")
    h, render = Harness(), Render()
    h.app.schedule_weather = service
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = render
    try:
        await h.send('SpeechReceived', text=question)
        assert not h.model.calls
        return h.state.active_audio_id, render.texts
    finally:
        patch.undo()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [
    {'temp_max': 99999, 'temp_avg': 99999}, {'temp_min': float('nan')},
    {'temp_avg': float('inf')}, {'temp_min': True}, {'temp_max': '4'},
    {'temp_min': 7, 'temp_max': 2}, {'temp_avg': -3},
])
async def test_invalid_forecast_never_reaches_normal_spoken_answer(tmp_path, bad):
    clock = [datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    provider = Provider(clock)
    provider.observation_age = timedelta(hours=3)
    provider.part.update(bad)
    service = ProductionScheduleWeatherService(provider,
        cache_store=WeatherCacheStore(tmp_path / 'weather.json', now_fn=lambda: clock[0]))
    assert not await service.refresh_weather_cache()
    audio, texts = await spoken(service)
    assert audio == 'PHRASE_100' and not texts
    assert provider.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    {'latitude': 55.7}, {'longitude': 37.6}, {'endpoint': 'https://weather.invalid/v2/forecast'},
])
async def test_old_point_cache_cannot_answer_after_configuration_change(tmp_path, change):
    clock = [datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    path = tmp_path / 'weather.json'
    first = ProductionScheduleWeatherService(Provider(clock),
        cache_store=WeatherCacheStore(path, now_fn=lambda: clock[0]))
    assert await first.refresh_weather_cache()
    provider = Provider(clock, **change)
    provider.offline = True
    second = ProductionScheduleWeatherService(provider,
        cache_store=WeatherCacheStore(path, now_fn=lambda: clock[0]))
    assert not await second.refresh_weather_cache()
    assert provider.calls == 1
    for query in ('Какая погода сегодня?', 'Какая погода в Санкт-Петербурге?'):
        audio, texts = await spoken(second, query)
        if "Санкт-Петербурге" in query:
            assert audio == "TYPED_WEATHER" and texts == ["Погоду в этом месте проверить не могу."]
        else:
            assert audio == "PHRASE_100" and not texts
    assert provider.calls == 1  # Speech never starts another external request.


@pytest.mark.asyncio
async def test_matching_point_survives_restart_key_rotation_and_offline_day(tmp_path):
    clock = [datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    path = tmp_path / 'weather.json'
    first = ProductionScheduleWeatherService(Provider(clock),
        cache_store=WeatherCacheStore(path, now_fn=lambda: clock[0]))
    assert await first.refresh_weather_cache()
    provider = Provider(clock)
    provider.api_key, provider.offline = 'replacement-synthetic-key', True
    second = ProductionScheduleWeatherService(provider,
        cache_store=WeatherCacheStore(path, now_fn=lambda: clock[0]))
    assert not await second.refresh_weather_cache() and provider.calls == 0
    audio, texts = await spoken(second)
    assert audio == 'TYPED_WEATHER' and '+3 °C' in texts[-1]
    clock[0] += timedelta(hours=8)
    audio, texts = await spoken(second)
    assert audio == 'TYPED_WEATHER' and 'По прогнозу на сегодня:' in texts[-1]
    assert 'от -2 до +4 °C' in texts[-1] and provider.calls == 0
    clock[0] = clock[0].replace(day=5, hour=0)
    audio, texts = await spoken(second)
    assert audio == 'TYPED_WEATHER' and provider.calls == 0
    assert texts[-1].startswith("По сохранённым данным погоды") and "свежую погоду сейчас не обновить" in texts[-1]
    clock[0] += timedelta(days=2)
    audio, texts = await spoken(second)
    assert audio == "PHRASE_100" and not texts and provider.calls == 0
    serialized = path.read_text()
    assert 'synthetic-key' not in serialized and '59.9' not in serialized and '30.3' not in serialized


@pytest.mark.asyncio
async def test_unbound_legacy_cache_needs_one_successful_refresh(tmp_path):
    clock = [datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    path = tmp_path / 'weather.json'
    provider = Provider(clock)
    bundle = await provider.fetch_bundle()
    path.write_text(json.dumps({key: {**value, 'fetched_at': clock[0].isoformat()}
                               for key, value in bundle.items() if isinstance(value, dict)}))
    provider.offline = True
    service = ProductionScheduleWeatherService(provider,
        cache_store=WeatherCacheStore(path, now_fn=lambda: clock[0]))
    audio, texts = await spoken(service)
    assert audio == 'PHRASE_100' and not texts
    provider.offline = False
    assert await service.refresh_weather_cache()
    assert (await spoken(service))[0] == 'TYPED_WEATHER'


@pytest.mark.asyncio
async def test_mutated_provider_cannot_relabel_in_memory_weather(tmp_path):
    clock = [datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    provider = Provider(clock)
    store = WeatherCacheStore(tmp_path / 'weather.json', now_fn=lambda: clock[0])
    service = ProductionScheduleWeatherService(provider, cache_store=store)
    assert await service.refresh_weather_cache()
    provider.latitude = 55.7
    with pytest.raises(ScheduleWeatherProviderError, match='weather_cache_unavailable'):
        store.read_weather()  # The public audio warmer reads this same store directly.
    assert (await spoken(service))[0] == 'PHRASE_100'
