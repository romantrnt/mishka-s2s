"""Opt-in, instance-local cache of validated public menu TTS + RVC audio."""
from __future__ import annotations

from array import array
from collections import OrderedDict
import asyncio
import hashlib
import inspect
import json
from pathlib import Path

from .menu_content import MenuPage, build_menu_page
from .private_welcome import valid_pcm
from .scene_menus import MENU_PCM_MODES, SECTION_PCM_MODES, SECTION_TEXTS, STORY_TOPIC_PROMPT
from .clinic_content import STORY_PAUSE_GUIDE

# Only fixed guidance, never the visitor's topic or generated story.
PUBLIC_CUE_TEXTS = {**SECTION_TEXTS, 'PHRASE_062': STORY_PAUSE_GUIDE,
                    'PERSONAL_STORY_TOPIC': STORY_TOPIC_PROMPT}


def providers(application):
    from .s2s import CachedTTSProvider, ResilientVoiceProvider
    engine = application.bounded_s2s
    tts, voice = engine.tts, engine.voice
    while isinstance(tts, CachedTTSProvider):
        tts = tts.delegate
    if isinstance(voice, ResilientVoiceProvider):
        voice = voice.primary
    return tts, voice


async def menu_validation_text(application, page, text):
    """Retain the exact existing verified Telefon catalogue exception."""
    engine = application.bounded_s2s
    if not isinstance(page, MenuPage) or text != engine.normalizer.normalize(page.spoken_text):
        return None
    validation_text = page.spoken_text
    for item in page.items:
        decision = await engine.response_validator.validate_trusted(item.title)
        if decision.allowed:
            continue
        verified = (application.canonical_runtime.stories.get_verified(item.id)
                    if page.scene == 'fixed_story_menu' else None)
        if not (decision.reason == 'personal_data' and item.id == 'fixed_neznayka_v1'
                and item.title == 'Телефон' and verified
                and verified.get('display_title') == 'Телефон'
                and verified.get('audio_sha256') in {
                    # Historical prepared recording, before the skazki_og replacement.
                    '239c1c3d0308d2a20693c8818dfd5c77a04a1d030f0e69554b2c3cd4971637db',
                    # Historical original, not shipped: assets/stories/original/Сказка Телефон.wav.
                    '21a29500591e0e085b4d78a6e715167e92e7e3fa87594cee617d39793e9574ec',
                    # Operator-approved skazki_og: assets/stories/05_Телефон_prepared.wav.
                    'e5906e4b10c04cd0b32c7124a08760b0c8e58b4479bc0665ce81add9313ed8f7',
                }):
            return None
        words = {1:'один',2:'два',3:'три',4:'четыре',5:'пять'}
        span = f'{words[item.slot].capitalize()} — Телефон.'
        if validation_text.count(span) != 1:
            return None
        validation_text = validation_text.replace(span, f'{words[item.slot].capitalize()} — Сказка.', 1)
    return engine.normalizer.normalize(validation_text)


def current_menu_page(application, session_id, text):
    state = application.canonical_runtime.sessions.get(session_id)
    if state is None or state.mode not in MENU_PCM_MODES.values():
        return None
    page = application.canonical_runtime._menu_page(state)
    if (text != application.bounded_s2s.normalizer.normalize(page.spoken_text)
            or state.scene_menu_descriptor != page.as_dict()):
        return None
    return page


def _file_identity(path):
    """Invalidation evidence only: this never authorizes an asset's contents."""
    def fields(stat):
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
                stat.st_ctime_ns, stat.st_mode)
    try:
        return str(path), fields(path.lstat()), fields(path.stat())
    except OSError:
        return str(path), None


def _fixed_menu_source(application):
    runtime = application.canonical_runtime
    stories = runtime.stories
    root = Path(stories.root)
    files = tuple(_file_identity(root / item[field])
        for item in stories.stories.values() if isinstance(item, dict)
        for field in ('audio_file', 'exact_text_file') if isinstance(item.get(field), str))
    return (stories, stories.get_verified, runtime._menu_page,
            str(root), _file_identity(Path(stories.path)),
            json.dumps([stories.document, stories.stories], sort_keys=True, ensure_ascii=False), files)


class MenuPageReceipt:
    """One fully verified page, with cheap fixed-story stream invalidation.

    A changed source revokes this receipt permanently. Its single full recheck
    cannot authorize the old PCM; a new request must validate its own page.
    """
    def __init__(self, application, session_id, text, page, state, source):
        self.application, self.session_id, self.text = application, session_id, text
        self.page, self.state, self.source = page, state, source
        self.scope = self._scope(state)
        self.descriptor = page.as_dict()
        self.revoked = False

    @staticmethod
    def _scope(state):
        return (state.mode, state.age_band, state.handset,
                state.scene_menu_pages.get(state.mode, 0), state.scene_menu_generation)

    def current(self):
        if self.revoked:
            return False
        if self.source is None:
            return current_menu_page(self.application, self.session_id, self.text) == self.page
        state = self.application.canonical_runtime.sessions.get(self.session_id)
        if (state is not self.state or self._scope(state) != self.scope
                or state.scene_menu_descriptor != self.descriptor):
            self.revoked = True
            return False
        try:
            if _fixed_menu_source(self.application) == self.source:
                return True
            self.revoked = True
            current_menu_page(self.application, self.session_id, self.text)
        except (OSError, TypeError, ValueError, AttributeError):
            self.revoked = True
        return False


def bind_menu_page(application, session_id, text):
    """Full hash verification at admission, never a stat-only catalogue cache."""
    state = application.canonical_runtime.sessions.get(session_id)
    try:
        source = _fixed_menu_source(application) if state and state.mode == 'fixed_story_menu' else None
        page = current_menu_page(application, session_id, text)
        if page is None or (source is not None and _fixed_menu_source(application) != source):
            return None
        return MenuPageReceipt(application, session_id, text, page, state, source)
    except (OSError, TypeError, ValueError, AttributeError):
        return None


def current_section_cue(application, session_id, content_id, text, playback_lease):
    state = application.canonical_runtime.sessions.get(session_id)
    return bool(state is not None and state.interaction_open
        and state.mode in SECTION_PCM_MODES.get(content_id, ())
        and state.active_audio_id == content_id and state.playback_lease
        and playback_lease == state.playback_lease
        and text == application.bounded_s2s.normalizer.normalize(SECTION_TEXTS[content_id]))


def _public_weather(application):
    from .canonical_services import TypedInfoRenderer
    from .schedule_weather import (ProductionScheduleWeatherService, WeatherCacheStore,
                                   ScheduleWeatherProviderError, validate_weather)
    service = getattr(application, 'schedule_weather', None)
    if (not isinstance(service, ProductionScheduleWeatherService)
            or service.weather_provider is None or not isinstance(service.cache_store, WeatherCacheStore)):
        return None
    try:
        provider = service.weather_provider
        service.cache_store.bind_provider(provider)
        weather = validate_weather(service.cache_store.read_weather())
        text = application.bounded_s2s.normalizer.normalize(TypedInfoRenderer._weather_text(weather))
        source = [id(service), id(service.cache_store), id(provider),
                  getattr(provider, 'latitude', None), getattr(provider, 'longitude', None),
                  getattr(provider, 'endpoint', None)]
        return text, [source, {key: weather.get(key) for key in (
            'kind', 'source', 'observed_at', 'date', 'temperature_c', 'condition')}, text]
    except (OSError, ValueError, TypeError, KeyError, ScheduleWeatherProviderError):
        return None


def menu_parts(page, text):
    """Split only at controls in the verified authored page, never arbitrary digits."""
    from .clinic_content import MENU_BACK_GUIDE
    words = ('', 'Один', 'Два', 'Три', 'Четыре', 'Пять', 'Шесть')
    marks = [(0, ())]
    for slot in page.buttons:
        marker = MENU_BACK_GUIDE if slot == 7 else words[slot] + ' — '
        start = text.find(' ' + marker, marks[-1][0])
        if start >= 0:
            marks.append((start + 1, (slot,)))
    return tuple((text[start:end].strip(), cue)
                 for (start, cue), (end, _) in zip(marks, marks[1:] + [(len(text), ())]))


async def render_menu_parts(page, text, tts, convert, token, cancelled):
    from .s2s import AudioChunk
    samples, marks, rate = [], [], None
    for part, cue in menu_parts(page, text):
        if cancelled():
            raise asyncio.CancelledError
        audio = await tts.synthesize(part, token, cancelled)
        if not valid_pcm(audio) or cancelled():
            raise ValueError('menu_part_unavailable')
        audio = await convert(audio, cancelled)
        if (not valid_pcm(audio) or cancelled()
                or (rate is not None and audio.sample_rate != rate)):
            raise ValueError('menu_part_invalid')
        rate = audio.sample_rate
        marks.append((len(samples), cue))
        samples.extend(audio.samples)
        if len(samples) > rate * 60:
            raise ValueError('menu_audio_too_long')
    return AudioChunk(tuple(samples), rate, token, menu_marks=tuple(marks))


class PublicMenuAudioCache:
    """Compact final PCM, with no stored child/session/playback identity."""
    def __init__(self, max_entries=32, max_bytes=64 * 1024 * 1024):
        if type(max_entries) is not int or not 1 <= max_entries <= 32:
            raise ValueError('public_menu_cache_entry_limit')
        if type(max_bytes) is not int or not 1 <= max_bytes <= 64 * 1024 * 1024:
            raise ValueError('public_menu_cache_byte_limit')
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._entries = OrderedDict()
        self._source = None
        self._generation = 0
        self._provider_evidence = {}
        self._expected = ()
        self._expected_sections = ()
        self._expected_contract = None
        self._fact_warming = False
        self.bytes = self.hits = self.misses = 0

    def _provider_fingerprint(self, provider):
        fields = ('provider', 'requested_route', 'model_sha256', 'model_inventory_sha256',
                  'adapter_sha256', 'reference_sha256', 'source_inventory_sha256',
                  'source_revision', 'runtime_profile', 'sample_rate', 'index_sha256',
                  'conditioning_mode', 'recipe_sha256')
        method = getattr(provider, 'configuration_readiness', None) or getattr(provider, 'readiness', None)
        snapshot = method() if callable(method) else {}
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        metadata = dict(snapshot.get('worker_info') or {})
        metadata.update({key: snapshot[key] for key in fields if key in snapshot})
        prior = self._provider_evidence.get(id(provider))
        evidence = dict(prior[1]) if prior is not None and prior[0] is provider else {}
        # A temporarily drained worker does not change its configured model.
        # Fresh loaded evidence replaces this identity after a native restart.
        for key in fields:
            value = metadata.get(key)
            if key in metadata and (value is None or type(value) in (str, int, float, bool)):
                evidence[key] = value[:256] if isinstance(value, str) else value
        self._provider_evidence[id(provider)] = provider, evidence
        config = {}
        for key in ('f0_method', 'filter_radius', 'f0_up_key', 'index_rate', 'protect'):
            value = getattr(provider, key, None)
            if value is None or type(value) in (str, int, float, bool):
                config[key] = value
        for key in ('model_path', 'index_path', 'worker_script', 'project_root'):
            value = getattr(provider, key, None)
            if isinstance(value, (str, Path)):
                path = Path(value)
                try:
                    stat = path.stat()
                    config[key] = str(path), stat.st_size, stat.st_mtime_ns, stat.st_ino
                except OSError:
                    config[key] = str(path), None
        return json.dumps([evidence, config], sort_keys=True, separators=(',', ':'))

    def key(self, application, page, text):
        if not isinstance(page, MenuPage) or page.scene not in MENU_PCM_MODES.values():
            return None
        return self._key(application, [text, page.as_dict()])

    def section_key(self, application, content_id, text):
        if (content_id not in PUBLIC_CUE_TEXTS
                or text != application.bounded_s2s.normalizer.normalize(PUBLIC_CUE_TEXTS[content_id])):
            return None
        return self._key(application, [content_id, text])

    def fact_key(self, application, content_id, text):
        if content_id == 'TYPED_WEATHER':
            return self.weather_key(application, text)
        from .canonical_services import TypedInfoRenderer, SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_GUEST_TEXT
        if content_id == 'TYPED_DATE':
            allowed = (TypedInfoRenderer(None, None, None)._date_text(),)
        elif content_id == 'TYPED_SCHEDULE':
            allowed = (SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_GUEST_TEXT)
        else:
            return None
        normalize = application.bounded_s2s.normalizer.normalize
        if not any(text == normalize(item) for item in allowed):
            return None
        return self._key(application, [content_id, text])

    def weather_key(self, application, text):
        current = _public_weather(application)
        if current is None or text != current[0]:
            return None
        coords = (getattr(application.settings, 'yandex_weather_latitude', None),
                  getattr(application.settings, 'yandex_weather_longitude', None))
        return self._key(application, ['TYPED_WEATHER', current[1], coords])

    def _key(self, application, descriptor):
        engine = application.bounded_s2s
        tts, voice = providers(application)
        identity = (tts, voice, engine.normalizer, engine.response_validator)
        config = (engine.config, getattr(application.settings, 'voice_conversion', None),
                  getattr(application.settings, 'rvc_fallback_mode', None),
                  self._provider_fingerprint(tts), self._provider_fingerprint(voice))
        if (self._source is None or any(left is not right for left, right in zip(self._source[0], identity))
                or self._source[1] != config):
            self._entries.clear()
            self.bytes = 0
            self._generation += 1
            self._source = identity, config
            self._provider_evidence = {id(provider): self._provider_evidence[id(provider)]
                                       for provider in (tts, voice)}
        descriptor = json.dumps(descriptor, sort_keys=True, ensure_ascii=False,
                                separators=(',', ':')).encode('utf-8')
        return self._generation, hashlib.sha256(descriptor).digest()

    def get(self, key, token, session_id):
        from .s2s import AudioChunk
        item = self._entries.get(key)
        if item is None:
            self.misses += 1
            return None
        self.hits += 1
        self._entries.move_to_end(key)
        rate, data, marks = item
        values = array('f')
        values.frombytes(data)
        return AudioChunk(tuple(values), rate, token, session_id, menu_marks=marks)

    def put(self, key, audio, *, current=None):
        if key is None or key[0] != self._generation or not valid_pcm(audio):
            return False
        data = array('f', audio.samples).tobytes()
        size = len(data)
        # Serialization can itself consume the final owner budget. Recheck
        # immediately before mutating the cache, not before copying the PCM.
        if (size > self.max_bytes or (current is not None and not current())
                or key[0] != self._generation):
            return False
        previous = self._entries.pop(key, None)
        if previous:
            self.bytes -= len(previous[1])
        while self._entries and (len(self._entries) >= self.max_entries or self.bytes + size > self.max_bytes):
            _, evicted = self._entries.popitem(last=False)
            self.bytes -= len(evicted[1])
        self._entries[key] = audio.sample_rate, data, getattr(audio, "menu_marks", ())
        self.bytes += size
        return True

    def snapshot(self):
        return {'entries': len(self._entries), 'bytes': self.bytes, 'hits': self.hits,
                'misses': self.misses, 'max_entries': self.max_entries, 'max_bytes': self.max_bytes}

    def readiness(self, application):
        if self._expected_contract != _public_contract(application):
            return {'ok': False, 'pages': len(self._expected), 'missing': len(self._expected),
                    **self.snapshot()}
        missing = 0
        for page, text in self._expected:
            if self.key(application, page, text) not in self._entries:
                missing += 1
        return {'ok': bool(self._expected) and missing == 0,
                'pages': len(self._expected), 'missing': missing, **self.snapshot()}

    def section_readiness(self, application):
        expected = tuple((content_id, application.bounded_s2s.normalizer.normalize(text))
                         for content_id, text in PUBLIC_CUE_TEXTS.items())
        missing = sum(self.section_key(application, content_id, text) not in self._entries
                      for content_id, text in expected)
        return {'ok': self._expected_sections == expected and missing == 0,
                'sections': len(expected), 'missing': missing, **self.snapshot()}


def enable_public_menu_audio_cache(application, *, max_entries=32, max_bytes=64 * 1024 * 1024):
    cache = PublicMenuAudioCache(max_entries, max_bytes)
    application._public_menu_audio_cache = cache
    return cache


def public_menu_audio_readiness(application):
    cache = getattr(application, '_public_menu_audio_cache', None)
    return cache.readiness(application) if isinstance(cache, PublicMenuAudioCache) else {'ok': False, 'pages': 0, 'missing': 0}


def public_section_audio_readiness(application):
    cache = getattr(application, '_public_menu_audio_cache', None)
    return (cache.section_readiness(application) if isinstance(cache, PublicMenuAudioCache)
            else {'ok': False, 'sections': len(PUBLIC_CUE_TEXTS), 'missing': len(PUBLIC_CUE_TEXTS)})


def _fact_voice_idle(application):
    tts, _ = providers(application)
    snapshot = getattr(tts, 'native_worker_snapshot', None)
    jobs = snapshot() if callable(snapshot) else None
    readiness = getattr(tts, 'readiness', None)
    status = readiness() if callable(readiness) else {}
    return bool(isinstance(jobs, dict) and jobs.get('active_jobs') == 0 and jobs.get('queued_jobs') == 0
                and isinstance(status, dict) and status.get('ready', True)
                and not status.get('recovering') and not status.get('closed'))


async def _warm_public_fact(application, content_id, text, current):
    """Share the existing speech owner. Do not queue over a visit or another job."""
    cache = getattr(application, '_public_menu_audio_cache', None)
    def idle():
        return bool(current() and not getattr(application, '_identity_shutdown', False)
            and all(state.mode in {'idle', 'session_closed', 'soft_end'} and state.handset == 'down'
                    for state in application.canonical_runtime.sessions.values()))
    weather = content_id == 'TYPED_WEATHER'
    if (not isinstance(cache, PublicMenuAudioCache) or cache._fact_warming
            or not idle() or application._owned_text_jobs or application._personal_story_jobs):
        return {'ok': False, 'reason': 'weather_audio_busy' if weather else 'day_audio_busy'}
    if not _fact_voice_idle(application):
        return {'ok': False, 'reason': 'weather_voice_busy' if weather else 'day_voice_busy'}
    if weather:
        latest = _public_weather(application)
        if latest is None:
            return {'ok': False, 'reason': 'weather_data_unavailable'}
        text = latest[0]
    normalized = application.bounded_s2s.normalizer.normalize(text)
    key = cache.fact_key(application, content_id, normalized)
    if key is None:
        return {'ok': False, 'reason': 'weather_data_unavailable' if weather else 'day_data_unavailable'}
    if key in cache._entries:
        return {'ok': True, 'cached': True}
    cache._fact_warming = True
    try:
        def live():
            return bool(idle() and application._public_menu_audio_cache is cache
                        and cache.fact_key(application, content_id, normalized) == key)
        effect = {'content_id': content_id, '_fact_warmup': True}
        if content_id == 'TYPED_SCHEDULE':
            effect['_schedule_public'] = True
        audio = await application._render_typed_audio(None, text, effect, 0, live)
        return {'ok': audio is not None and live() and key in cache._entries}
    finally:
        cache._fact_warming = False


async def warm_public_weather_audio(application, *, current=lambda: True):
    return await _warm_public_fact(application, 'TYPED_WEATHER', None, current)


async def warm_public_day_audio(application, *, current=lambda: True):
    # No service, profile, card or schedule reference. Selection and authority
    # still belong to the caller at request time, including reader availability.
    from .canonical_services import TypedInfoRenderer, SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_GUEST_TEXT
    for content_id, text in (('TYPED_DATE', TypedInfoRenderer(None, None, None)._date_text()),
                             ('TYPED_SCHEDULE', SCHEDULE_GUEST_DAY_TEXT),
                             ('TYPED_SCHEDULE', SCHEDULE_GUEST_TEXT)):
        result = await _warm_public_fact(application, content_id, text, current)
        if not result['ok'] and result.get('reason') in {'day_audio_busy', 'day_voice_busy'}:
            break


async def warm_public_section_audio(application, *, progress=None):
    """Prepare exact public cues, without sessions or playback authority."""
    cache = getattr(application, '_public_menu_audio_cache', None)
    if not isinstance(cache, PublicMenuAudioCache):
        return {**public_section_audio_readiness(application), 'rendered': 0, 'hits': 0, 'failed': 0}
    from .name_audio import synthesize_private_text
    engine = application.bounded_s2s
    cache._expected_sections = tuple((content_id, engine.normalizer.normalize(text))
                                    for content_id, text in PUBLIC_CUE_TEXTS.items())
    task = asyncio.current_task()
    cancelled = lambda: bool(task and task.cancelling())
    rendered = hits = failed = 0
    for index, (content_id, text) in enumerate(cache._expected_sections):
        try:
            if not text or len(text) > getattr(application, '_authored_speech_max_chars', engine.config.max_response_chars):
                raise ValueError('public_section_text_bound')
            decision = await engine.response_validator.validate_trusted(text)
            if not decision.allowed:
                raise ValueError('public_section_validation')
            tts, voice = providers(application)
            key = cache.section_key(application, content_id, text)
            if key is None:
                raise ValueError('public_section_contract')
            audio = cache.get(key, 0, None)
            if audio is not None:
                hits += 1
            else:
                async with asyncio.timeout(engine.config.max_turn_seconds):
                    audio = await synthesize_private_text(tts, text, 0, cancelled)
                    if cancelled():
                        raise asyncio.CancelledError
                    if not valid_pcm(audio):
                        raise ValueError('public_section_tts_failed')
                    audio = await voice.convert_private(audio, cancelled)
                if cancelled():
                    raise asyncio.CancelledError
                if (not valid_pcm(audio) or cache.section_key(application, content_id, text) != key
                        or not cache.put(key, audio)):
                    raise ValueError('public_section_voice_failed')
                rendered += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            failed += 1
        finally:
            audio = None
        if progress is not None:
            update = progress({'completed': index + 1, 'total': len(cache._expected_sections),
                               'rendered': rendered, 'hits': hits, 'failed': failed, 'content_id': content_id})
            if inspect.isawaitable(update):
                await update
    return {**public_section_audio_readiness(application), 'rendered': rendered, 'hits': hits, 'failed': failed}


def _public_contract(application):
    """Cheap live metadata check; actual menu use still verifies asset hashes."""
    from .canonical_contract import IMMERSIVE_GAME_SPECS
    from .menu_capabilities import day_menu_items
    from .personal_story import PersonalStoryService
    stories = application.canonical_runtime.stories
    records = getattr(stories, 'stories', {})
    files = []
    for item in records.values():
        for field in ('audio_file', 'exact_text_file'):
            value = item.get(field)
            if isinstance(value, str):
                path = Path(stories.root) / value
                try:
                    stat = path.stat()
                    files.append((value, stat.st_size, stat.st_mtime_ns, stat.st_ino))
                except OSError:
                    files.append((value, None))
    value = [records, files, [(item.game_id, item.display_title, item.available)
                             for item in IMMERSIVE_GAME_SPECS],
             day_menu_items(application, None), PersonalStoryService(application.bounded_s2s).capable()]
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).digest()


def public_menu_audio_plan(application):
    """Enumerate real public catalogue pages without creating any session."""
    from .canonical_contract import IMMERSIVE_GAME_SPECS
    from .menu_capabilities import day_menu_items
    from .personal_story import PersonalStoryService
    engine = application.bounded_s2s
    themes = PersonalStoryService(engine).capable()
    # None cannot be a canonical session ID. The capability helper returns
    # before the profile/schedule lookup, examining only public adapters.
    public_day = tuple(item for item in day_menu_items(application, None) if item[0] in {'date', 'weather'})
    days = ((('date', 'Дата'),), public_day)
    pages = OrderedDict()
    for scene in ('fixed_story_menu', 'personal_story_theme', 'schedule_weather', 'game_menu'):
        if scene == 'personal_story_theme' and not themes:
            continue
        for band in ('1-3', '3-5', '5-7'):
            for day in (days if scene == 'schedule_weather' else ((),)):
                options = dict(stories=application.canonical_runtime.stories,
                               game_specs=IMMERSIVE_GAME_SPECS, personal_story_available=themes,
                               day_items=day)
                first = build_menu_page(scene, band, **options)
                for index in range(first.page_count):
                    page = build_menu_page(scene, band, index, **options)
                    key = json.dumps(page.as_dict(), sort_keys=True, ensure_ascii=False)
                    pages[key] = page
    if len(pages) > 32:
        raise ValueError('public_menu_warmup_page_limit')
    return tuple(pages.values())


async def warm_public_menu_audio(application, *, progress=None):
    cache = getattr(application, '_public_menu_audio_cache', None)
    if not isinstance(cache, PublicMenuAudioCache):
        return {'ok': False, 'pages': 0, 'rendered': 0, 'hits': 0, 'failed': 0, 'entries': 0, 'bytes': 0}
    pages = public_menu_audio_plan(application)
    engine = application.bounded_s2s
    expected, rendered, hits, failed = [], 0, 0, 0
    cache._expected = tuple((page, engine.normalizer.normalize(page.spoken_text)) for page in pages)
    cache._expected_contract = _public_contract(application)
    task = asyncio.current_task()
    def cancelled():
        return bool(task and task.cancelling())
    for index, page in enumerate(pages):
        try:
            text = engine.normalizer.normalize(page.spoken_text)
            if not text or len(text) > getattr(application, '_authored_speech_max_chars', engine.config.max_response_chars):
                raise ValueError('public_menu_text_bound')
            validation_text = await menu_validation_text(application, page, text)
            if validation_text is None:
                raise ValueError('public_menu_validation')
            decision = await engine.response_validator.validate_trusted(validation_text)
            if not decision.allowed:
                raise ValueError('public_menu_validation')
            tts, voice = providers(application)
            key = cache.key(application, page, text)
            expected.append(key)
            audio = cache.get(key, 0, None)
            if audio is not None:
                hits += 1
            else:
                async with asyncio.timeout(engine.config.max_turn_seconds):
                    if getattr(application.audio, 'menu_cues_supported', False):
                        audio = await render_menu_parts(page, text, tts, voice.convert_private, 0, cancelled)
                    else:
                        audio = await tts.synthesize(text, 0, cancelled)
                        if cancelled():
                            raise asyncio.CancelledError
                        if not valid_pcm(audio):
                            raise ValueError('public_menu_tts_failed')
                        audio = await voice.convert_private(audio, cancelled)
                if cancelled():
                    raise asyncio.CancelledError
                if not valid_pcm(audio) or cache.key(application, page, text) != key:
                    raise ValueError('public_menu_voice_failed')
                if not cache.put(key, audio):
                    raise ValueError('public_menu_cache_capacity')
                rendered += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            # Provider exceptions may contain source paths; the public report
            # exposes counts only, never exception text or inference inputs.
            failed += 1
        finally:
            audio = None
        if progress is not None:
            update = progress({'completed': index + 1, 'total': len(pages), 'rendered': rendered,
                               'hits': hits, 'failed': failed, 'scene': page.scene, **cache.snapshot()})
            if inspect.isawaitable(update):
                await update
    ok = failed == 0 and all(key in cache._entries for key in expected)
    return {'ok': ok, 'pages': len(pages), 'rendered': rendered, 'hits': hits, 'failed': failed,
            'entries': len(cache._entries), 'bytes': cache.bytes}
