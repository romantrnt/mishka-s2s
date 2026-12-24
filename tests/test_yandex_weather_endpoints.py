"""Configured Yandex endpoint contracts; synthetic HTTP, no credentials/network."""
import asyncio
import time
from datetime import datetime, timezone

import httpx
import pytest

from app.foundation.schedule_weather import (
    ScheduleWeatherProviderError, WeatherCacheStore, YandexWeatherProvider,
)
from app.foundation import schedule_weather
from test_weather_config import weather_http, weather_payload


@pytest.mark.parametrize('trailing_slash', [False, True])
def test_informers_uses_documented_query_and_current_fact(monkeypatch, trailing_slash):
    payload = weather_payload()
    payload['forecast'] = {'parts': []}
    del payload['forecasts']
    calls = []
    def handle(request):
        calls.append(request)
        assert dict(request.url.params) == {'lat': '1.25', 'lon': '-2.5', 'lang': 'ru_RU'}
        assert request.url.path.rstrip('/') == '/v2/informers'
        assert request.headers['X-Yandex-Weather-Key'] == 'synthetic-key'
        return httpx.Response(200, json=payload)
    weather_http(monkeypatch, handle)
    provider = YandexWeatherProvider('synthetic-key', 1.25, -2.5,
        endpoint='https://api.weather.yandex.ru/v2/informers' + ('/' if trailing_slash else ''))
    result = asyncio.run(provider.current({}, ''))
    assert len(calls) == 1 and result['source'] == 'yandex_weather'
    assert result['condition'] == 'rain' and result['temperature_c'] == 3
    assert set(result) == {'summary', 'temperature_c', 'condition', 'source', 'observed_at'}


@pytest.mark.parametrize('prediction', ['forecasts', 'forecast', None])
def test_unused_prediction_does_not_gate_valid_current_observation(prediction):
    payload = weather_payload()
    del payload['forecasts']
    if prediction is not None:
        payload[prediction] = [] if prediction == 'forecasts' else {}
    assert YandexWeatherProvider._normalize(payload)['condition'] == 'rain'


@pytest.mark.parametrize('condition,phrase', [
    ('drizzle', 'морось'), ('moderate-rain', 'умеренный дождь'),
    ('continuous-heavy-rain', 'сильный продолжительный дождь'),
])
def test_documented_additional_rain_conditions(condition, phrase):
    payload = weather_payload()
    payload['fact']['condition'] = condition
    assert YandexWeatherProvider._normalize(payload)['summary'] == phrase + ', +3 °C'


@pytest.mark.parametrize('prediction', ['forecast', 'forecasts'])
@pytest.mark.parametrize('failure', ['missing_fact', 'unknown_condition', 'stale', 'future', 'invalid_temperature'])
def test_neither_prediction_shape_substitutes_for_valid_current_fact(prediction, failure):
    payload = weather_payload()
    del payload['forecasts']
    payload[prediction] = [] if prediction == 'forecasts' else {}
    if failure == 'missing_fact': del payload['fact']
    elif failure == 'unknown_condition': payload['fact']['condition'] = 'synthetic-unknown'
    elif failure == 'stale': payload['fact']['obs_time'] = time.time() - 7201
    elif failure == 'future': payload['fact']['obs_time'] = time.time() + 301
    else: payload['fact']['temp'] = True
    with pytest.raises(ScheduleWeatherProviderError):
        YandexWeatherProvider._normalize(payload)


@pytest.mark.parametrize('endpoint', ['forecast', 'informers'])
@pytest.mark.parametrize('status', [302, 401, 403, 429, 500])
def test_http_denial_has_no_alternate_endpoint_or_demo_fallback(monkeypatch, endpoint, status):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(status, headers={'location': 'https://synthetic.invalid/'},
                             text='SYNTHETIC_PRIVATE_ERROR')
    weather_http(monkeypatch, handle)
    provider = YandexWeatherProvider('SYNTHETIC_PRIVATE_KEY', 1.25, -2.5,
        endpoint='https://api.weather.yandex.ru/v2/' + endpoint)
    before = time.monotonic()
    with pytest.raises(ScheduleWeatherProviderError) as caught:
        asyncio.run(provider.current({}, ''))
    assert len(calls) == 1 and calls[0].url.path == '/v2/' + endpoint
    assert calls[0].url.host == 'api.weather.yandex.ru' and calls[0].method == 'GET'
    if status == 429:
        # Rate limiting is still denial, with a specific safe error and retry deadline.
        assert str(caught.value) == 'yandex_weather_rate_limited'
        assert before + 1800 <= provider._retry_after_monotonic <= time.monotonic() + 1800
    else:
        assert str(caught.value) == 'yandex_weather_network_failure'
        assert not hasattr(provider, '_retry_after_monotonic')
    assert 'SYNTHETIC_PRIVATE' not in str(caught.value)


@pytest.mark.parametrize('endpoint', ['forecast', 'informers'])
@pytest.mark.parametrize('method', ['current', 'fetch_bundle'])
@pytest.mark.parametrize('retry_after,expected_s', [('15', 60), ('900', 900), ('SYNTHETIC_PRIVATE_HEADER', 1800)])
def test_rate_limit_never_returns_valid_looking_denied_weather(monkeypatch, endpoint, method, retry_after, expected_s):
    calls = []
    payload = weather_payload()
    # Even a valid-looking current observation in the 429 response must never be accepted.
    assert YandexWeatherProvider._normalize(payload)['condition'] == 'rain'
    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={'Retry-After': retry_after,
                                           'location': 'https://synthetic.invalid/'}, json=payload)
    weather_http(monkeypatch, handle)
    provider = YandexWeatherProvider('SYNTHETIC_PRIVATE_KEY', 1.25, -2.5,
        endpoint='https://api.weather.yandex.ru/v2/' + endpoint)
    before = time.monotonic()
    with pytest.raises(ScheduleWeatherProviderError, match='^yandex_weather_rate_limited$') as caught:
        asyncio.run(provider.current({}, '') if method == 'current' else provider.fetch_bundle())
    assert len(calls) == 1 and calls[0].url.host == 'api.weather.yandex.ru'
    assert calls[0].url.path == '/v2/' + endpoint
    assert before + expected_s <= provider._retry_after_monotonic <= time.monotonic() + expected_s
    assert 'SYNTHETIC_PRIVATE' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', ['forecast', 'informers'])
async def test_real_rate_limit_deadline_parks_uncached_background_weather(monkeypatch, tmp_path, endpoint):
    # Existing independent supplemental source is absent here; no alternate API, network or demo.
    async def unavailable_supplement(*args, **kwargs):
        raise TimeoutError('synthetic unavailable')
    monkeypatch.setattr(schedule_weather, 'fetch_open_meteo_7day', unavailable_supplement)
    clock = [1000.0]
    monkeypatch.setattr(schedule_weather.time, 'monotonic', lambda: clock[0])
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={'Retry-After': '900'}, json=weather_payload())
    weather_http(monkeypatch, handle)
    provider = YandexWeatherProvider('synthetic-key', 1.25, -2.5,
        endpoint='https://api.weather.yandex.ru/v2/' + endpoint)
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    store = WeatherCacheStore(tmp_path / 'weather.json', now_fn=lambda: now)
    assert not await store.refresh_if_due(provider, now_dt=now, force=False)
    assert len(calls) == 1 and provider._retry_after_monotonic == 1900
    with pytest.raises(ScheduleWeatherProviderError, match='^weather_cache_unavailable$'):
        store.read_weather(now_dt=now)
    # The server-provided cooldown must still win once the ordinary primary failure delay has elapsed.
    clock[0] += store.PRIMARY_RETRY_S + 1
    assert clock[0] < provider._retry_after_monotonic
    assert not await store.refresh_if_due(provider, now_dt=now, force=False)
    assert len(calls) == 1
    clock[0] = 1901
    assert not await store.refresh_if_due(provider, now_dt=now, force=False)
    assert len(calls) == 2 and all(r.url.path == '/v2/' + endpoint and
                                  r.url.host == 'api.weather.yandex.ru' for r in calls)
    with pytest.raises(ScheduleWeatherProviderError, match='^weather_cache_unavailable$'):
        store.read_weather(now_dt=now)
