"""Public weather PCM uses synthetic providers, local clocks and temporary caches."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.foundation import public_menu_audio as public_audio
from app.foundation.canonical_services import TypedInfoRenderer
from app.foundation.schedule_weather import ProductionScheduleWeatherService, WeatherCacheStore, YandexWeatherProvider
from test_public_menu_audio import setup as menu_setup, Voice


def setup(tmp_path):
    h, voice, cache, _ = menu_setup()
    clock = [datetime(2026, 12, 3, 10, tzinfo=ZoneInfo('Europe/Moscow'))]
    store = WeatherCacheStore(tmp_path / 'weather.json', now_fn=lambda: clock[0])
    provider = YandexWeatherProvider('synthetic-key', 59.93, 30.33,
                                     now_fn=lambda: clock[0].timestamp())
    h.app.schedule_weather = ProductionScheduleWeatherService(provider, cache_store=store)
    store._save({'current': {'summary': 'облачно, +3 °C', 'temperature_c': 3,
        'condition': 'cloudy', 'source': 'yandex_weather', 'kind': 'current',
        'observed_at': clock[0].isoformat(), 'fetched_at': clock[0].isoformat()},
        'forecast': {'summary': 'небольшой дождь, от +1 до +4 °C', 'temperature_c': 4,
        'condition': 'light-rain', 'source': 'yandex_weather', 'kind': 'forecast',
        'date': clock[0].date().isoformat(), 'fetched_at': clock[0].isoformat()}})
    async def forbidden(*args, **kwargs):
        raise AssertionError('no network during weather audio')
    provider.fetch_bundle = provider.current = forbidden
    h.state.mode = 'schedule_weather'
    voice.native_worker_snapshot = lambda: {'active_jobs': 0, 'queued_jobs': 0}
    validator = h.app.bounded_s2s.response_validator
    validator.calls = 0
    async def validate(text):
        validator.calls += 1
        return SimpleNamespace(allowed=True)
    validator.validate = validate
    return h, voice, cache, store, clock


def text(h, store):
    return h.app.bounded_s2s.normalizer.normalize(TypedInfoRenderer._weather_text(store.read_weather()))


async def render(h, spoken, token=1, current=lambda: True, effect=None):
    return await h.app._render_typed_audio(h.sid, spoken,
        effect if effect is not None else {'content_id': 'TYPED_WEATHER'}, token, current)


@pytest.mark.asyncio
async def test_repeated_exact_weather_reuses_final_pcm_but_revalidates_and_rebinds(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        first = await render(h, text(h, store))
        second = await render(h, text(h, store), token=92)
        assert voice.tts_calls == voice.voice_calls == 1
        assert h.app.bounded_s2s.response_validator.calls == 2
        assert second.samples == first.samples == (.5, .75)
        assert second.token == 92 and second.session_id == h.sid
        assert cache.snapshot()['entries'] == 1
        assert all(isinstance(value[1], bytes) for value in cache._entries.values())
    finally: await h.close()


@pytest.mark.asyncio
async def test_cached_weather_still_fails_normal_semantic_validation(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        await render(h, text(h, store))
        async def blocked(text): return SimpleNamespace(allowed=False)
        h.app.bounded_s2s.response_validator.validate = blocked
        assert await render(h, text(h, store)) is None
        assert voice.tts_calls == 1 and cache.hits == 0
    finally: await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['validation', 'tts', 'owner'])
async def test_pending_weather_cannot_outlive_facts_or_owner(tmp_path, boundary):
    h, voice, cache, store, clock = setup(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    live = [True]
    try:
        if boundary == 'validation':
            async def held(text):
                entered.set(); await release.wait()
                return SimpleNamespace(allowed=True)
            h.app.bounded_s2s.response_validator.validate = held
        else:
            voice.entered, voice.release = entered, release
        pending = asyncio.create_task(render(h, text(h, store), current=lambda: live[0]))
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == 'owner': live[0] = False
        else: clock[0] += timedelta(days=1)
        release.set()
        assert await pending is None
        assert cache.snapshot()['entries'] == 0
    finally: release.set(); await h.close()


@pytest.mark.asyncio
async def test_nonmatching_weather_and_private_typed_text_are_never_cached(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        for value in ('Погоду в этом месте проверить не могу.', 'Погоду на этот день проверить не могу.'):
            assert await render(h, value) is not None
        await h.app._render_typed_audio(h.sid, 'Твоё расписание: занятие.',
            {'content_id': 'TYPED_WHAT_NEXT'}, 1, lambda: True)
        assert cache.snapshot()['entries'] == 0 and voice.tts_calls == 3
    finally: await h.close()


@pytest.mark.asyncio
async def test_expired_current_uses_new_forecast_pcm_then_midnight_rejects(tmp_path):
    h, voice, cache, store, clock = setup(tmp_path)
    try:
        original = text(h, store)
        await render(h, original)
        clock[0] += timedelta(hours=2)
        forecast = text(h, store)
        assert forecast.startswith('По прогнозу на сегодня:') and forecast != original
        assert cache.weather_key(h.app, original) is None
        await render(h, forecast)
        assert voice.tts_calls == 2
        clock[0] += timedelta(days=1)
        assert cache.weather_key(h.app, forecast) is None
    finally: await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['provider', 'reference', 'recipe'])
async def test_current_voice_identity_invalidates_weather_pcm(tmp_path, changed):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        await render(h, text(h, store))
        if changed == 'provider':
            replacement = Voice()
            h.app.bounded_s2s.tts = replacement
        else:
            voice.configuration_readiness = lambda: {'model_sha256': voice.model_sha256,
                                                     changed + '_sha256': 'b' * 64}
        await render(h, text(h, store))
        assert voice.tts_calls + (replacement.tts_calls if changed == 'provider' else 0) == 2
    finally: await h.close()


@pytest.mark.asyncio
async def test_refresh_with_new_observation_invalidates_even_identical_spoken_facts(tmp_path):
    h, voice, cache, store, clock = setup(tmp_path)
    try:
        spoken = text(h, store)
        await render(h, spoken)
        old = cache.weather_key(h.app, spoken)
        clock[0] += timedelta(minutes=5)
        store._data['current']['observed_at'] = clock[0].isoformat()
        assert cache.weather_key(h.app, spoken) != old
        await render(h, spoken)
        assert voice.tts_calls == 2
    finally: await h.close()


@pytest.mark.asyncio
async def test_idle_warm_uses_offline_disk_and_no_profile_or_playback(tmp_path):
    h, voice, cache, store, clock = setup(tmp_path)
    try:
        h.app.canonical_runtime.sessions.clear()
        h.app.schedule_weather = ProductionScheduleWeatherService(h.app.schedule_weather.weather_provider,
            cache_store=WeatherCacheStore(store.cache_path, now_fn=lambda: clock[0]))
        def forbidden(*args, **kwargs): raise AssertionError('private lookup or playback')
        h.app._canonical_profiles = SimpleNamespace(get=forbidden)
        h.app.audio.play_pcm_owned = forbidden
        result = await public_audio.warm_public_weather_audio(h.app)
        assert result['ok'] and voice.tts_calls == 1 and cache.snapshot()['entries'] == 1
        assert h.app.bounded_s2s.response_validator.calls == 1 and not h.app.canonical_runtime.sessions
    finally: h.app._canonical_profiles = {}; await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('busy', ['visit', 'voice', 'job', 'recovery', 'after_validation'])
async def test_weather_warm_skips_busy_without_waiting_or_queueing(tmp_path, busy):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        if busy != 'visit': h.app.canonical_runtime.sessions.clear()
        if busy == 'voice': voice.native_worker_snapshot = lambda: {'active_jobs': 1, 'queued_jobs': 0}
        if busy == 'recovery': voice.readiness = lambda: {'ready': False, 'recovering': True}
        if busy == 'job': h.app._owned_text_jobs.add(asyncio.current_task())
        if busy == 'after_validation':
            async def validation(text):
                voice.native_worker_snapshot = lambda: {'active_jobs': 1, 'queued_jobs': 0}
                return SimpleNamespace(allowed=True)
            h.app.bounded_s2s.response_validator.validate = validation
        result = await public_audio.warm_public_weather_audio(h.app)
        assert not result['ok'] and voice.tts_calls == 0 and cache.snapshot()['entries'] == 0
    finally:
        h.app._owned_text_jobs.discard(asyncio.current_task()); await h.close()


@pytest.mark.asyncio
async def test_visit_start_during_warm_rejects_late_pcm_and_keeps_job_owned(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    release = asyncio.Event()
    try:
        state = h.state
        h.app.canonical_runtime.sessions.clear()
        voice.release, voice.resist = release, True
        task = asyncio.create_task(public_audio.warm_public_weather_audio(h.app))
        await asyncio.wait_for(voice.entered.wait(), 2)
        assert len(h.app._owned_text_jobs) == 1
        h.app.canonical_runtime.sessions[h.sid] = state
        release.set()
        assert not (await task)['ok'] and cache.snapshot()['entries'] == 0
    finally: release.set(); await h.close()


@pytest.mark.asyncio
async def test_expired_weather_between_render_and_dispatch_has_no_lease_or_pcm(tmp_path):
    h, voice, cache, store, clock = setup(tmp_path)
    try:
        spoken = text(h, store)
        effect = {'content_id': 'TYPED_WEATHER', 'playback_lease': 'synthetic-weather'}
        audio = await render(h, spoken, effect=effect)
        clock[0] += timedelta(days=1)
        with pytest.raises(ValueError, match='weather_audio_stale'):
            h.app._play_typed_audio(h.sid, audio, effect, 1, journal_text=spoken)
        assert not h.played and h.sid not in h.app._active_audio
        assert '_fact_audio_key' not in effect
    finally: await h.close()


@pytest.mark.asyncio
async def test_refresh_hook_runs_for_unchanged_offline_cache_and_stops_with_loop(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    service = h.app.schedule_weather
    entered = asyncio.Event()
    try:
        async def unchanged(**kwargs): return False
        service.refresh_weather_cache = unchanged
        async def hook(): entered.set(); await asyncio.Event().wait()
        service.weather_audio_refresh = hook
        service.start_background_refresh()
        await asyncio.wait_for(entered.wait(), 1)
        task = service._refresh_task
        await service.stop_background_refresh()
        assert task.done() and service._refresh_task is None
    finally: await service.stop_background_refresh(); await h.close()


@pytest.mark.asyncio
async def test_fact_expired_before_audio_admission_cannot_fall_through_as_uncached_text(tmp_path):
    h, voice, cache, store, clock = setup(tmp_path)
    try:
        spoken = text(h, store)
        clock[0] += timedelta(days=1)
        assert await render(h, spoken) is None
        assert voice.tts_calls == 0 and cache.snapshot()['entries'] == 0
    finally: await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['admission', 'validation', 'tts', 'dispatch'])
async def test_replaced_weather_provider_cannot_relabel_or_play_old_point(tmp_path, boundary):
    h, voice, cache, store, _ = setup(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None
    try:
        spoken = text(h, store)
        effect = {'content_id': 'TYPED_WEATHER', 'playback_lease': 'synthetic-weather'}
        if boundary in {'validation', 'tts'}:
            if boundary == 'validation':
                async def held(text):
                    entered.set()
                    await release.wait()
                    return SimpleNamespace(allowed=True)
                h.app.bounded_s2s.response_validator.validate = held
            else:
                voice.entered, voice.release = entered, release
            pending = asyncio.create_task(render(h, spoken, effect=effect))
            await asyncio.wait_for(entered.wait(), 2)
        elif boundary == 'dispatch':
            audio = await render(h, spoken, effect=effect)
            assert audio is not None
        h.app.schedule_weather.weather_provider = YandexWeatherProvider('synthetic-key', 55.7, 37.6)
        assert public_audio._public_weather(h.app) is None
        if boundary == 'dispatch':
            with pytest.raises(ValueError, match='weather_audio_stale'):
                h.app._play_typed_audio(h.sid, audio, effect, 1, journal_text=spoken)
            assert '_fact_audio_key' not in effect
        elif pending is not None:
            release.set()
            assert await pending is None
            assert cache.snapshot()['entries'] == 0
        else:
            assert await render(h, spoken, effect=effect) is None
            assert voice.tts_calls == 0 and cache.snapshot()['entries'] == 0
        assert not h.played and h.sid not in h.app._active_audio
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_timeout_keeps_resistant_warm_job_owned_and_prevents_duplicate_inference(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    release = asyncio.Event()
    try:
        h.app.canonical_runtime.sessions.clear()
        h.app.audio.owned_render_timeout_s = .02
        voice.release, voice.resist = release, True
        assert not (await public_audio.warm_public_weather_audio(h.app))['ok']
        assert len(h.app._owned_text_jobs) == 1 and voice.tts_calls == 1
        assert not (await public_audio.warm_public_weather_audio(h.app))['ok']
        assert voice.tts_calls == 1
        pending = tuple(h.app._owned_text_jobs)
        release.set(); await asyncio.gather(*pending)
        assert cache.snapshot()['entries'] == 0
    finally: release.set(); await h.close()


@pytest.mark.asyncio
async def test_actual_day_button_reuses_weather_and_removes_private_dispatch_receipt(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        from app.foundation.menu_capabilities import day_menu_items
        h.app.canonical_runtime.day_menu_items = lambda sid: day_menu_items(h.app, sid)
        h.state.scene_menu_descriptor = h.app.canonical_runtime._menu_page(h.state).as_dict()
        h.state.scene_menu_phase = 'ready'
        first = await h.button(3)
        assert h.played[-1].response_id == 'TYPED_WEATHER'
        assert '_fact_audio_key' not in repr(first)
        await h.complete(); await h.release(3)
        second = await h.button(3)
        assert h.played[-1].response_id == 'TYPED_WEATHER'
        assert voice.tts_calls == 1 and cache.hits == 1
        assert '_fact_audio_key' not in repr(second)
    finally: await h.close()


@pytest.mark.asyncio
async def test_weather_stage_metrics_separate_data_voice_pcm_and_hit_without_payloads(tmp_path):
    h, voice, cache, store, _ = setup(tmp_path)
    try:
        from app.foundation.menu_capabilities import day_menu_items
        async def idle(cancelled):
            assert not cancelled()
        async def stream(spoken, token, cancelled, **kwargs):
            yield await voice.synthesize(spoken, token, cancelled)
        voice.wait_for_idle, voice.synthesize_audio_stream = idle, stream
        h.app.canonical_runtime.day_menu_items = lambda sid: day_menu_items(h.app, sid)
        h.state.scene_menu_descriptor = h.app.canonical_runtime._menu_page(h.state).as_dict()
        h.state.scene_menu_phase = 'ready'
        metrics = h.app.bounded_s2s.metrics
        def stages():
            return [item for item in metrics.events if item['event'] == 'public_weather_audio_stage']
        await h.button(3)
        assert [item['stage'] for item in stages()] == [
            'data_start', 'data_ready', 'validation_start', 'validation_ready',
            'voice_idle_wait', 'voice_idle_ready', 'first_pcm', 'pcm_ready']
        assert all(item['origin'] == 'request' for item in stages())
        await h.complete(); await h.release(3)
        before = len(stages())
        await h.button(3)
        assert [item['stage'] for item in stages()[before:]] == [
            'data_start', 'data_ready', 'validation_start', 'validation_ready', 'cache_hit', 'pcm_ready']
        assert voice.tts_calls == voice.voice_calls == 1
        assert h.app.bounded_s2s.response_validator.calls == 2
        h.app.canonical_runtime.sessions.clear()
        before = len(stages())
        assert await public_audio.warm_public_weather_audio(h.app) == {'ok': True, 'cached': True}
        # Idle refresh with unchanged facts performs no validation, no
        # synthesis and no playback. An actual next request still validates.
        assert len(stages()) == before and h.app.bounded_s2s.response_validator.calls == 2
        assert voice.tts_calls == voice.voice_calls == 1
        public_audio.enable_public_menu_audio_cache(h.app)
        assert (await public_audio.warm_public_weather_audio(h.app))['ok']
        assert [item['stage'] for item in stages()[before:]] == [
            'validation_start', 'validation_ready', 'voice_idle_wait', 'voice_idle_ready', 'first_pcm', 'pcm_ready']
        assert all(item['origin'] == 'warmup' for item in stages()[before:])
        assert h.app.bounded_s2s.response_validator.calls == 3
        assert voice.tts_calls == voice.voice_calls == 2
        before = len(stages())
        h.app._weather_audio_stage('unapproved-private-payload')
        assert len(stages()) == before
        assert all(set(item) == {'event', 'at', 'stage', 'origin'}
                   and type(item['at']) is float for item in stages())
    finally: await h.close()
