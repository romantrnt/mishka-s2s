"""Named weather requests use only trusted configured-point locality metadata."""
import time
import asyncio
import json

import httpx
import pytest
from clinical_weather_fixtures import isolated_reserve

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
    if 'треугольнике' in question:
        assert weather_request_scope(question) is None
        return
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


@pytest.mark.asyncio
@pytest.mark.parametrize('question,available',[('А в Питере?',True),('А в Москве?',False)])
async def test_heard_weather_city_followup_keeps_the_requested_place(question,available):
    from test_support_information_gateway import support
    h=support();weather,calls=service('Санкт-Петербург')
    h.app.schedule_weather=weather
    try:
        await h.key(6)
        await h.send('SpeechReceived',text='Какая сейчас погода?')
        await h.done()
        context=h.app.conversation_contexts[h.state.session_id]
        result=await h.send('SpeechReceived',text=question)
        assert result['reason']=='typed_info_requested'
        assert any(e.get('type')=='typed_info_request' and e.get('kind')=='weather' for e in result['outputs'])
        assert not h.model.calls and len(calls)==2
        assert h.app.conversation_contexts[h.state.session_id] is context
        spoken=h.app.bounded_s2s.tts.texts[-1]
        assert ('+3 °C' in spoken)==available
        if not available:assert spoken=='Погоду в этом месте проверить не могу.'
        await h.done()
        await h.send('SpeechReceived',text='Повтори')
        assert h.app.bounded_s2s.tts.texts[-1]==spoken and not h.model.calls
        assert len(calls)==3
        assert 'weather_query' not in json.dumps(h.app._approved_information_facts(h.state.session_id))
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('question',[
    'А в лесу?','А в моей комнате?','«А в Москве?»','Мама сказала «А в Москве?»',
    'Не хочу в Москву','Мне нравится Москва','А в Москве завтра?',
])
async def test_weather_followup_does_not_infer_facts_from_ordinary_places_or_mentions(question):
    from test_support_information_gateway import support
    h=support();weather,calls=service('Санкт-Петербург')
    h.app.schedule_weather=weather
    try:
        await h.key(6);await h.send('SpeechReceived',text='Какая сейчас погода?');await h.done()
        result=await h.send('SpeechReceived',text=question)
        assert not any(e.get('type')=='typed_info_request' for e in result['outputs'])
        assert len(calls)==1 and len(h.model.calls)==1
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary',[
    'no_antecedent','unheard','failed','topic','proposal','expired','foreign_owner','safety','reset',
])
async def test_city_followup_requires_immediate_heard_weather_and_the_same_owner(boundary):
    from test_support_information_gateway import support
    h=support();weather,calls=service('Санкт-Петербург')
    h.app.schedule_weather=weather
    try:
        await h.key(6)
        if boundary!='no_antecedent':
            await h.send('SpeechReceived',text='Какая сейчас погода?')
            if boundary=='failed':
                lease=dict(h.app._active_audio[h.state.session_id])
                await h.send('AudioFailed',{**lease,'response_id':lease['content_id'],'error_code':'synthetic'})
            elif boundary!='unheard':await h.done()
        if boundary=='topic':await h.send('SpeechReceived',text='Расскажи про облака')
        elif boundary=='proposal':
            from test_activity_request_gate import JSONModel
            from test_dialogue_initiative_app import proposal
            h.model=JSONModel(proposal('game','quiz','Хочешь игру Вопросы Мишки?'),
                json.dumps({'type':'say','text':'Продолжим разговор.'},ensure_ascii=False))
            h.app.bounded_s2s.llm=h.model
            await h.send('SpeechReceived',text='Мне нравится лес')
            assert h.state.pending_initiative is not None
        elif boundary=='expired':h.clock+=h.state.dialogue_memory.ttl_seconds+1
        elif boundary=='foreign_owner':
            sid=h.state.session_id
            h.app._session_epochs[sid]=h.app._session_epochs.get(sid,0)+1
        elif boundary=='safety':await h.send('SpeechReceived',text='Пожар')
        elif boundary=='reset':await h.send('SessionReset')
        result=await h.send('SpeechReceived',text='А в Питере?')
        assert not any(e.get('type')=='typed_info_request' for e in result['outputs'])
        assert len(calls)==(0 if boundary=='no_antecedent' else 1)
    finally:await h.close()


@pytest.mark.asyncio
async def test_cancelled_city_followup_cannot_render_late_provider_facts():
    from test_support_information_gateway import support
    h=support();weather,_=service('Санкт-Петербург')
    h.app.schedule_weather=weather
    entered,release=asyncio.Event(),asyncio.Event();task=None
    original=weather.weather_for_city
    async def delayed(*args,**kwargs):
        entered.set()
        try:await release.wait()
        except asyncio.CancelledError:await release.wait()
        return await original(*args,**kwargs)
    try:
        await h.key(6);await h.send('SpeechReceived',text='Какая сейчас погода?');await h.done()
        spoken=list(h.app.bounded_s2s.tts.texts)
        weather.weather_for_city=delayed
        task=asyncio.create_task(h.send('SpeechReceived',text='А в Питере?'))
        await asyncio.wait_for(entered.wait(),2)
        await h.send('HandsetPlaced')
        release.set();await asyncio.gather(task,return_exceptions=True)
        assert h.app.bounded_s2s.tts.texts==spoken
        assert not h.app._active_audio and not h.app._current_information(h.state.session_id)
    finally:
        release.set()
        if task:await asyncio.gather(task,return_exceptions=True)
        await h.close()
