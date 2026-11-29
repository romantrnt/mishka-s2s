"""Named weather requests use only trusted configured-point locality metadata."""
import time
import asyncio
import json

import httpx
import pytest

from app.foundation.canonical_services import TypedInfoRenderer, weather_request_scope
from app.foundation.schedule_weather import ProductionScheduleWeatherService, YandexWeatherProvider, weather_city_matches


def payload(city=None):
    value = {"info": {}, "fact": {"condition": "clear", "temp": 3, "obs_time": time.time()}}
    if city is not None:
        value["geo_object"] = {"locality": {"name": city}}
    return value


def service(city=None):
    provider = YandexWeatherProvider("synthetic-key", 1.25, -2.5)
    calls = []
    async def fetch():
        calls.append(True)
        return provider._normalize(payload(city))
    async def unknown_city():
        return None
    provider._fetch = fetch
    provider.configured_city = unknown_city
    return ProductionScheduleWeatherService(provider), calls


def test_real_adapter_retains_only_optional_locality_name_from_provider():
    data = payload("Санкт-Петербург")
    data["geo_object"]["province"] = {"name": "UNUSED_PROVINCE"}
    result = YandexWeatherProvider._normalize(data)
    assert result["city"] == "Санкт-Петербург"
    assert "UNUSED_PROVINCE" not in repr(result)
    assert "city" not in YandexWeatherProvider._normalize(payload())


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "Какая погода в Санкт-Петербурге?", "В Санкт-Петербурге какая сейчас погода?",
    "Мишка, какая сегодня погода в Санкт Петербурге?", "Какая погода в Питере?",
    "Какая погода в СПб?", "Какая погода для Санкт-Петербурга?",
])
async def test_actual_api_city_and_natural_aliases_share_the_configured_weather(question):
    weather, calls = service("Санкт-Петербург")
    result = await TypedInfoRenderer(weather, None, None).render("weather",
        weather_scope=weather_request_scope(question), weather_query=question)
    assert calls == [True]
    assert result["source"] == "yandex_weather" and "+3 °C" in result["text"]
    assert result["weather_scope"] == "configured_point"


@pytest.mark.asyncio
@pytest.mark.parametrize("city,question", [
    ("Москва", "Какая погода в Санкт-Петербурге?"),
    ("Санкт-Петербург", "Какая погода в Москве?"),
    (None, "Какая погода в Санкт-Петербурге?"),
    ("Ленинградская область", "Какая погода в Санкт-Петербурге?"),
])
async def test_other_or_unknown_city_never_receives_local_weather(city, question):
    weather, calls = service(city)
    result = await TypedInfoRenderer(weather, None, None).render("weather",
        weather_scope=weather_request_scope(question), weather_query=question)
    assert result["kind"] == "weather" and "не могу" in result["text"]
    assert "source" not in result and "°C" not in result["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "Какая погода в Санкт-Петербурге завтра?", "Какая была погода в Санкт-Петербурге?",
    "Расскажи сказку про погоду в Санкт-Петербурге", "Не рассказывай погоду в Санкт-Петербурге",
    "Что значит «какая погода в Санкт-Петербурге»?",
])
async def test_named_city_does_not_authorize_future_quoted_or_non_weather_requests(question):
    weather, calls = service("Санкт-Петербург")
    scope = weather_request_scope(question)
    if scope is None:
        assert not calls
        return
    result = await TypedInfoRenderer(weather, None, None).render("weather",
        weather_scope=scope, weather_query=question)
    assert not calls and "source" not in result and "°C" not in result["text"]


def test_generic_city_inflection_is_not_an_unconditional_petersburg_alias():
    assert weather_city_matches('Москве', 'Москва')
    assert weather_city_matches('Нижнем Новгороде', 'Нижний Новгород')
    assert not weather_city_matches('СПб', 'Москва')
    assert not weather_city_matches('Пушкине', 'Пушкин')  # Ambiguous dictionary form.


@pytest.mark.asyncio
@pytest.mark.parametrize('question', [
    'Сколько сейчас градусов в духовке?', 'Сколько сейчас градусов в этом треугольнике?',
    'Какая погода для нашего города?', 'Какая погода в моей комнате?',
])
async def test_common_objects_and_relative_places_never_fetch_configured_weather(question):
    weather, calls = service('Санкт-Петербург')
    result = await TypedInfoRenderer(weather, None, None).render('weather',
        weather_scope=weather_request_scope(question), weather_query=question)
    assert not calls and 'source' not in result and '°C' not in result['text']


@pytest.mark.asyncio
@pytest.mark.parametrize('city,question', [
    ('Синтетикоград', 'Какая погода в Синтетикограде?'),
    ('Лес', 'Какая погода в городе Лес?'),
])
async def test_unknown_or_explicit_city_still_requires_matching_provider_locality(city, question):
    weather, calls = service(city)
    result = await TypedInfoRenderer(weather, None, None).render('weather',
        weather_scope=weather_request_scope(question), weather_query=question)
    assert calls == [True] and result['source'] == 'yandex_weather'
    assert '+3 °C' in result['text']


def geocoder(monkeypatch, tmp_path, handler):
    original = httpx.AsyncClient
    def streamed(request):
        response = handler(request)
        return httpx.Response(response.status_code, headers=response.headers,
                              stream=httpx.ByteStream(response.content))
    transport = httpx.MockTransport(streamed)
    monkeypatch.setattr('app.foundation.schedule_weather.httpx.AsyncClient',
                        lambda **kwargs: original(transport=transport, **kwargs))
    monkeypatch.setattr(YandexWeatherProvider, '_city_last_request', float('-inf'))
    monkeypatch.delenv('MISHKA_WEATHER_GEOCODER_URL', raising=False)
    return YandexWeatherProvider('synthetic-key', 1.25, -2.5,
                                 city_cache_path=tmp_path / 'city.json')


@pytest.mark.asyncio
async def test_reverse_uses_configured_point_only_and_caches_across_provider_instances(monkeypatch, tmp_path):
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url.host == 'nominatim.openstreetmap.org'
        assert dict(request.url.params) == {'lat': '1.25', 'lon': '-2.5', 'format': 'jsonv2',
            'zoom': '10', 'addressdetails': '1', 'accept-language': 'ru', 'layer': 'address'}
        assert 'github.com/romantrnt/mishka-s2s' in request.headers['User-Agent']
        assert 'X-Yandex-Weather-Key' not in request.headers and not request.content
        return httpx.Response(200, json={'address': {'city': 'Санкт-Петербург', 'road': 'UNUSED_ADDRESS'}})
    provider = geocoder(monkeypatch, tmp_path, handle)
    assert await provider.configured_city() == 'Санкт-Петербург'
    assert await provider.configured_city() == 'Санкт-Петербург'
    replacement = YandexWeatherProvider('other-key', 1.25, -2.5, city_cache_path=tmp_path / 'city.json')
    assert await replacement.configured_city() == 'Санкт-Петербург'
    assert len(calls) == 1
    saved = (tmp_path / 'city.json').read_text()
    assert 'UNUSED_ADDRESS' not in saved and 'synthetic-key' not in saved
    assert (tmp_path / 'city.json').stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'server', 'invalid', 'no_city', 'oversized'])
async def test_reverse_failure_is_negative_cached_and_does_not_break_generic_weather(monkeypatch, tmp_path, failure):
    calls = []
    def handle(request):
        calls.append(request)
        if failure == 'timeout':
            raise httpx.ReadTimeout('PRIVATE_TRANSPORT_DETAIL')
        if failure == 'server':
            return httpx.Response(503)
        if failure == 'invalid':
            return httpx.Response(200, text='not JSON')
        if failure == 'oversized':
            return httpx.Response(200, content=b' ' * (65 * 1024))
        return httpx.Response(200, json={'address': {'state': 'Санкт-Петербург'}})
    provider = geocoder(monkeypatch, tmp_path, handle)
    assert await provider.configured_city() is None
    assert await provider.configured_city() is None and len(calls) == 1
    async def fetch():
        return provider._normalize(payload())
    provider._fetch = fetch
    weather = ProductionScheduleWeatherService(provider)
    assert (await weather.weather({}, ''))['source'] == 'yandex_weather'
    assert await weather.weather_for_city('Санкт-Петербурге', {}, '') is None
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_city_metadata_precedes_reverse_and_provider_change_cannot_mix_weather(monkeypatch, tmp_path):
    provider = geocoder(monkeypatch, tmp_path, lambda request: pytest.fail('Unexpected geocoding'))
    async def fetch():
        return provider._normalize(payload('Санкт-Петербург'))
    provider._fetch = fetch
    weather = ProductionScheduleWeatherService(provider)
    assert (await weather.weather_for_city('Питере', {}, ''))['source'] == 'yandex_weather'
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed_city():
        entered.set()
        await release.wait()
        return 'Санкт-Петербург'
    async def nameless():
        return provider._normalize(payload())
    provider._fetch, provider.configured_city = nameless, delayed_city
    pending = asyncio.create_task(weather.weather_for_city('Питере', {}, ''))
    await entered.wait()
    provider.latitude = 40.
    release.set()
    assert await pending is None


@pytest.mark.asyncio
async def test_reverse_rate_budget_is_shared_and_endpoint_can_be_disabled(monkeypatch, tmp_path):
    calls = []
    provider = geocoder(monkeypatch, tmp_path,
        lambda request: calls.append(request) or httpx.Response(200, json={'address': {'city': 'Москва'}}))
    assert await provider.configured_city() == 'Москва'
    second = YandexWeatherProvider('synthetic', 3., 4., city_cache_path=tmp_path / 'second.json')
    assert await second.configured_city() is None and len(calls) == 1
    monkeypatch.setenv('MISHKA_WEATHER_GEOCODER_URL', '')
    assert await provider.configured_city() is None and len(calls) == 1


@pytest.mark.asyncio
async def test_actual_app_named_weather_and_repeat_use_real_typed_provider_contract():
    from test_contextual_game_flow import Harness
    from test_scene_menu_runtime import Render
    h = Harness()
    render = Render()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = render
    weather, calls = service('Санкт-Петербург')
    h.app.schedule_weather = weather
    try:
        result = await h.send('SpeechReceived', text='Какая погода в Санкт-Петербурге?')
        assert h.state.active_audio_id == 'TYPED_WEATHER', result
        assert len(calls) == 1 and '+3 °C' in render.texts[-1] and not h.model.calls
        await h.done()
        await h.send('SpeechReceived', text='Повтори, пожалуйста')
        assert len(calls) == 2 and '+3 °C' in render.texts[-1] and not h.model.calls
        await h.done()
        await h.send('SpeechReceived', text='Какая погода в Москве?')
        assert 'не могу' in render.texts[-1] and '°C' not in render.texts[-1]
        assert not h.model.calls
    finally:
        await h.close()
