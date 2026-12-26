"""Bounded ephemeral rendering for typed facts, never an unowned play_text call."""
from __future__ import annotations
import asyncio
from dataclasses import replace
from .domain import PlaybackHandle
from .private_welcome import valid_pcm
from .scene_menus import (MENU_PCM_MODES, SECTION_PCM_MODES, CATALOGUE_CLARIFY, CATALOGUE_CLARIFY_TEXT,
    STORY_TOPIC_PROMPT, STORY_TOPIC_CLARIFY_PROMPT, DAY_CLARIFY_TEXT, DAY_PERSON_TEXT,
    DAY_UNKNOWN_TEXT, DAY_CANCEL_TEXT, MENU_CLARIFY_ROOT_TEXT, MENU_CLARIFY_SUPPORT_TEXT)
from .help_commands import HELP_AUDIO, owns_prompt
from .clinic_content import (ASK_INTRO, CONCERN_GUIDE, DEFAULT_DIALOGUE_INTRO, FREE_CHAT_INTROS,
                             FEAR_CLARIFY, PAIN_CLARIFY, PROCEDURE_PAIN_CLARIFY, PROCEDURE_PAIN_QUESTION,
                             DIRECT_ASK_INTRO, DIRECT_TELL_INTRO, STORY_PAUSE_GUIDE, TELL_INTRO, clinic_intro)

TYPED_AUDIO_IDS = frozenset({'TYPED_MENU','TYPED_SCHEDULE','TYPED_DATE','TYPED_WEATHER','TYPED_WHAT_NEXT','TYPED_WHERE_NOW', 'TYPED_CARD_DOCTORS',
    'DIALOGUE_INTRO', 'DIALOGUE_OFFER', 'DIALOGUE_RETURN', 'DIALOGUE_FINISH', 'DIALOGUE_RECOVERY', 'CONCERN_GUIDE', 'CLINIC_INTRO', 'PROCEDURE_PAIN_QUESTION', 'PROCEDURE_PAIN_CLARIFY', 'PAIN_CLARIFY', 'FEAR_CLARIFY', 'PHRASE_062', 'NAME_BUTTON_HINT', 'NAME_CONFIRMATION', 'NAME_ANSWER', 'AGE_ACCEPTED', 'AGE_CLARIFY', 'STT_BUSY', 'ACTIVITY_UNAVAILABLE', 'INITIATIVE_OFFER', 'GAME_PRAISE', 'GAME_HINT', CATALOGUE_CLARIFY}) | frozenset(SECTION_PCM_MODES)
PRIVATE_TYPED_AUDIO_IDS = frozenset({'TYPED_SCHEDULE','TYPED_WHAT_NEXT','TYPED_WHERE_NOW', 'TYPED_CARD_DOCTORS'})
MENU_AUDIO_IDS = frozenset(MENU_PCM_MODES)
_PUBLIC_DIALOGUE_INTRO = DEFAULT_DIALOGUE_INTRO
_PUBLIC_DIALOGUE_INTROS = frozenset({_PUBLIC_DIALOGUE_INTRO, *FREE_CHAT_INTROS, TELL_INTRO, ASK_INTRO, DIRECT_TELL_INTRO, DIRECT_ASK_INTRO})
TYPED_AUDIO_IDS |= {*HELP_AUDIO, 'DIALOGUE_GOODBYE', 'NAME_GREETING', 'PERSONAL_STORY_TOPIC', 'PERSONAL_STORY_STARTING', 'DAY_CLARIFY', 'MENU_CLARIFY', 'STORY_GUIDE'}
OWNED_PCM_IDS = TYPED_AUDIO_IDS | MENU_AUDIO_IDS | {'PERSONAL_WELCOME', 'PERSONAL_STORY', 'GAME_PROMPT', 'GAME_HINT'}


class OwnedSpeechMixin:
    def _weather_audio_stage(self, stage, *, warmup=False):
        if stage not in {'data_start', 'data_ready', 'validation_start', 'validation_ready',
                         'cache_hit', 'voice_idle_wait', 'voice_idle_ready', 'first_pcm', 'pcm_ready'}:
            return
        event = getattr(getattr(getattr(self, 'bounded_s2s', None), 'metrics', None), 'event', None)
        if callable(event):
            try:
                event('public_weather_audio_stage', stage=stage, origin='warmup' if warmup else 'request')
            except Exception:
                pass  # Diagnostics must not change weather admission or playback.

    def _remember_public_menu_audio(self, cache, key, page, text, session_id):
        # A small index of already validated public pages, never visit identity.
        if page.scene != 'fixed_story_menu' or type(page.page) is not int or not 0 <= page.page < 32:
            return
        state = self.canonical_runtime.sessions.get(session_id)
        age_band = {'4-5': '3-5', '6-7': '5-7'}.get(state.age_band, state.age_band) if state else None
        if age_band not in {'1-3', '3-5', '5-7'}:
            return
        saved = getattr(self, '_public_menu_export_pages', None)
        if saved is None or saved[0] is not cache or saved[1] != key[0]:
            saved = self._public_menu_export_pages = (cache, key[0], {})
        saved[2][age_band, page.page] = (page, text)

    async def _export_public_menu_audio(self, content_id, age_band, page, output_format):
        """Export existing public PCM only; never render, warm, replay or touch LRU."""
        import hashlib
        import json
        import math
        import struct
        import sys
        from .public_menu_audio import PublicMenuAudioCache
        from .scene_menus import SECTION_TEXTS
        if (content_id not in {'MENU_FIXED_STORY', *SECTION_TEXTS}
                or age_band not in {'1-3', '3-5', '5-7'}
                or type(page) is not int or not 0 <= page < 32
                or (content_id in SECTION_TEXTS and page != 0)
                or output_format not in {'metadata', 'wav'}):
            raise ValueError('invalid_public_menu_export')
        cache = getattr(self, '_public_menu_audio_cache', None)
        if type(cache) is not PublicMenuAudioCache or cache._source is None:
            return None
        generation, source, entries = cache._generation, cache._source, dict(cache._entries)
        normalizer = source[0][2]
        public_menu = None
        if content_id == 'MENU_FIXED_STORY':
            saved = getattr(self, '_public_menu_export_pages', None)
            if saved is None or saved[0] is not cache or saved[1] != generation:
                return None
            public_menu = saved[2].get((age_band, page))
            if public_menu is None:
                return None

        def encode():
            if content_id in SECTION_TEXTS:
                text = normalizer.normalize(SECTION_TEXTS[content_id])
                descriptor = [content_id, text]
                public_page = None
            else:
                menu, text = public_menu
                public_page = menu.as_dict()
                descriptor = [text, public_page]
            digest = hashlib.sha256(json.dumps(descriptor, sort_keys=True, ensure_ascii=False,
                separators=(',', ':')).encode('utf-8')).digest()
            key = generation, digest
            entry = entries.get(key)
            if entry is None:
                return key, None, None
            rate, raw, _marks = entry
            if (type(rate) is not int or not 8000 <= rate <= 96000 or not isinstance(raw, bytes)
                    or not raw or len(raw) % 4 or len(raw) > cache.max_bytes):
                return key, entry, None
            if sys.byteorder != 'little':
                from array import array
                values = array('f')
                values.frombytes(raw)
                values.byteswap()
                raw = values.tobytes()
            if any(not math.isfinite(value) for value, in struct.iter_unpack('<f', raw)):
                return key, entry, None
            samples = len(raw) // 4
            if output_format == 'wav':
                # IEEE float WAV: original float32 bits, before playback gain/fades.
                fmt = struct.pack('<HHIIHHH', 3, 1, rate, rate * 4, 4, 32, 0)
                chunks = (b'fmt ' + struct.pack('<I', len(fmt)) + fmt
                    + b'fact' + struct.pack('<II', 4, samples)
                    + b'data' + struct.pack('<I', len(raw)) + raw)
                body = b'RIFF' + struct.pack('<I', len(chunks) + 4) + b'WAVE' + chunks
            else:
                identity = json.loads(source[1][3])[0]
                fields = ('provider', 'requested_route', 'model_sha256', 'adapter_sha256',
                          'reference_sha256', 'source_inventory_sha256', 'source_revision',
                          'conditioning_mode', 'recipe_sha256')
                body = {'content_id': content_id, 'age_band': age_band, 'page': page,
                    'text': text, 'descriptor': public_page, 'cache_generation': generation,
                    'text_stage': 'validated_menu_text_before_tts_preprocessing',
                    'tts_prepared_text_retained': False,
                    'descriptor_sha256': digest.hex(), 'sample_rate_hz': rate, 'samples': samples,
                    'audio_seconds': samples / rate, 'pcm_sha256': hashlib.sha256(raw).hexdigest(),
                    'pcm_stage': 'cache_pcm_before_playback_gain', 'format': 'f32le',
                    'source': {**{field: identity[field] for field in fields if field in identity},
                               'voice_conversion': source[1][1]}}
            return key, entry, body

        try:
            key, entry, body = await asyncio.to_thread(encode)
        except (OSError, TypeError, ValueError, AttributeError, IndexError, KeyError):
            return None
        if (getattr(self, '_public_menu_audio_cache', None) is not cache
                or cache._generation != generation or cache._source is not source
                or cache._entries.get(key) is not entry):
            return None
        return body

    async def _menu_validation_text(self, session_id, text):
        """Only the exact verified public page may use the catalogue exception."""
        from .public_menu_audio import current_menu_page, menu_validation_text
        page = current_menu_page(self, session_id, text)
        return await menu_validation_text(self, page, text) if page is not None else None

    async def warm_public_menu_audio(self, *, progress=None):
        from .public_menu_audio import warm_public_menu_audio
        return await warm_public_menu_audio(self, progress=progress)

    def _owned_menu_voice_capable(self):
        engine = self.bounded_s2s
        if (engine is None or not getattr(self.audio, 'private_pcm_supported', False)
                or not callable(getattr(self.audio, 'play_pcm_owned', None))):
            return False
        from .s2s import CachedTTSProvider, ResilientVoiceProvider
        tts, voice = getattr(engine, "tts", None), getattr(engine, "voice", None)
        while isinstance(tts, CachedTTSProvider):
            tts = tts.delegate
        if isinstance(voice, ResilientVoiceProvider):
            voice = voice.primary
        return (callable(getattr(tts, 'synthesize', None))
                and callable(getattr(voice, 'convert_private', None))
                and callable(getattr(getattr(engine, 'response_validator', None), 'validate_trusted', None))
                and callable(getattr(getattr(engine, 'normalizer', None), 'normalize', None))
                and getattr(getattr(engine, 'config', None), 'max_response_chars', 0) > 0)

    def _cancel_owned_text(self, session_id):
        for task in tuple(self._owned_text_jobs):
            if getattr(task, '_mishka_session_id', None) == session_id:
                task.cancel()

    def _menu_light_callback(self, handle):
        import copy
        from .canonical_services import BUTTON_ELEMENTS
        from .lighting import LIGHTING_ELEMENT_IDS, LightingCommand
        owner = self.canonical_runtime.sessions.get(handle.session_id)
        descriptor = copy.deepcopy(owner.scene_menu_descriptor) if owner is not None else None
        generation = getattr(owner, 'scene_menu_generation', None)
        def cue(buttons):
            state = self.canonical_runtime.sessions.get(handle.session_id)
            lease = self._active_audio.get(handle.session_id)
            if (not lease or lease.get('playback_id') != handle.playback_id or not state
                    or state is not owner or state.scene_menu_generation != generation
                    or state.scene_menu_descriptor != descriptor
                    or self._session_epochs.get(handle.session_id, 0) != handle.generation
                    or state.playback_lease != handle.playback_lease or not state.audio_open
                    or state.active_audio_id != handle.response_id or state.scene_menu_phase != 'narrating'
                    or state.mode != MENU_PCM_MODES.get(handle.response_id)):
                return
            allowed = state.scene_menu_descriptor['buttons']
            # Only verified submenu narration reaches this callback. The back
            # phrase has its own timing mark but the physical arrow is printed.
            lit = {element for button in buttons if button in allowed and button != 7
                   for element in BUTTON_ELEMENTS[button]}
            cancel = getattr(self.led, 'cancel_effects', None)
            if callable(cancel):
                cancel(clear=False)
            self.led.set_elements(tuple(LightingCommand(i, int(i in lit), 0) for i in LIGHTING_ELEMENT_IDS))
        return cue

    async def _stream_menu_audio(self, session_id, text, effect, token, current):
        """None means unsupported; False forbids replay, True means queued."""
        from .experimental_voice import ExperimentalTTSProvider
        from .public_menu_audio import PublicMenuAudioCache, bind_menu_page, menu_validation_text, providers
        from .s2s import AudioChunk, PassthroughVoiceProvider
        engine = self.bounded_s2s
        public_intro = (effect.get('content_id') == 'DIALOGUE_INTRO'
                        and text in _PUBLIC_DIALOGUE_INTROS)
        if (engine is None or (effect.get('content_id') not in MENU_AUDIO_IDS and not public_intro)
                or not getattr(self.audio, 'private_pcm_supported', False)
                or not getattr(self.audio, 'private_pcm_stream_supported', False)
                or not callable(getattr(self.audio, 'play_pcm_stream_owned', None))):
            return None
        tts, voice = providers(self)
        if (not isinstance(tts, ExperimentalTTSProvider) or tts.provider_name == 'qwen765'
                or not callable(getattr(tts, 'synthesize_audio_stream', None))
                or not isinstance(voice, PassthroughVoiceProvider)
                or getattr(self.settings, 'voice_conversion', None) not in {'off', 'disabled'}):
            return None
        if len(self._owned_text_jobs) >= 2:
            return False
        timed = not public_intro and getattr(self.audio, 'menu_cues_supported', False)
        marks = []
        text = engine.normalizer.normalize(str(text or ''))
        if not text or len(text) > getattr(self, '_authored_speech_max_chars', engine.config.max_response_chars):
            return False
        loop = asyncio.get_running_loop()
        generation_budget = min(float(getattr(self.audio, 'owned_render_timeout_s', 8.)),
                                engine.config.max_turn_seconds)
        lifetime = min(60., float(getattr(self.settings, 'playback_timeout_s', 60.)))
        queue, changed = asyncio.Queue(maxsize=2), asyncio.Event()
        status = {'aborted': False, 'complete': False, 'cached': None}
        page = receipt = key = cache = None
        normalizer, validator = engine.normalizer, engine.response_validator
        overall_deadline = None

        def live():
            if overall_deadline is None or loop.time() >= overall_deadline:
                return False
            return bool(not status['aborted'] and not producer.cancelling()
                and not self._identity_shutdown and current()
                and self.bounded_s2s is engine and engine.normalizer is normalizer
                and engine.response_validator is validator
                and all(a is b for a, b in zip(providers(self), (tts, voice)))
                and (receipt is None or receipt.current())
                and (cache is None or cache.key(self, page, text) == key)
                and loop.time() < overall_deadline)

        def abort():
            status['aborted'] = True
            changed.set()
            if not producer.done():
                producer.cancel()

        async def generate():
            nonlocal page, receipt, key, cache, generation_budget, overall_deadline
            iterator = None
            # Provider generation excludes queue backpressure and real-time playback.
            async def bounded(awaitable):
                nonlocal generation_budget
                started = loop.time()
                deadline = min(overall_deadline, started + max(0., generation_budget))
                timer = loop.call_later(max(0., generation_budget), abort)
                try:
                    try:
                        result = await awaitable
                    except StopAsyncIteration:
                        if loop.time() >= deadline:
                            raise TimeoutError('menu_native_generation_deadline') from None
                        raise
                    # An event loop delayed by CPU work may not execute the
                    # timer until after a provider returns. Never publish late
                    # PCM or an apparently clean late terminal.
                    if loop.time() >= deadline:
                        raise TimeoutError('menu_native_generation_deadline')
                    return result
                finally:
                    timer.cancel()
                    generation_budget -= loop.time() - started
            overall_deadline = loop.time() + lifetime
            overall = loop.call_later(lifetime, abort)
            try:
                if not live():
                    return
                if public_intro:
                    # These authored literals have no session facts or catalogue data.
                    validation_text = text
                else:
                    receipt = bind_menu_page(self, session_id, text)
                    if receipt is None:
                        return
                    page = receipt.page
                    if MENU_PCM_MODES[effect['content_id']] != page.scene:
                        return
                    validation_text = await bounded(menu_validation_text(self, page, text))
                if validation_text is None or not live():
                    return
                validation = await bounded(validator.validate_trusted(validation_text))
                if not validation.allowed or not live():
                    return
                candidate = getattr(self, '_public_menu_audio_cache', None)
                if page is not None and page.scene != 'support_menu' and isinstance(candidate, PublicMenuAudioCache):
                    cache = candidate
                    key = cache.key(self, page, text)
                    self._remember_public_menu_audio(cache, key, page, text, session_id)
                    status['cached'] = cache.get(key, token, session_id)
                    if status['cached'] is not None:
                        return
                await bounded(tts.wait_for_idle(lambda: not live()))
                if not live():
                    return
                from .public_menu_audio import menu_parts
                parts = iter(menu_parts(page, text) if timed else ((text, ()),))
                part, cue = next(parts)
                iterator = tts.synthesize_audio_stream(part, token, lambda: not live(), first_chunk=True).__aiter__()
                samples, rate, count = [], None, 0
                while live():
                    # At most two pending chunks, in addition to the one playing.
                    while queue.full() and live():
                        changed.clear()
                        await changed.wait()
                    if not live():
                        return
                    try:
                        audio = await bounded(anext(iterator))
                    except StopAsyncIteration:
                        if cue or not count:
                            raise ValueError("empty_menu_part")
                        following = next(parts, None)
                        if following is None:
                            break
                        await iterator.aclose()
                        if not live():
                            return
                        part, cue = following
                        iterator = tts.synthesize_audio_stream(part, token, lambda: not live(), first_chunk=True).__aiter__()
                        continue
                    if not live():
                        return
                    count += 1
                    if (not valid_pcm(audio) or audio.token != token
                            or audio.session_id not in (None, session_id)
                            or not 8000 <= audio.sample_rate <= 96000
                            or (rate is not None and audio.sample_rate != rate)
                            # Native frames are smaller than semantic TTS chunks.
                            or count > 4096):
                        raise ValueError('menu_native_pcm_invalid')
                    rate = audio.sample_rate
                    if len(samples) + len(audio.samples) > rate * lifetime:
                        raise ValueError('menu_native_pcm_limit')
                    if timed and (count == 1 or cue):
                        marks.append((len(samples), cue))
                    samples.extend(audio.samples)
                    if not live():
                        return
                    queue.put_nowait((audio, cue))
                    cue = ()
                    changed.set()
                if not samples or not live():
                    return
                # Close the native iterator before publishing a successful EOF/cache.
                await iterator.aclose()
                iterator = None
                if not live():
                    return
                if cache is not None:
                    cache.put(key, AudioChunk(tuple(samples), rate, token, menu_marks=tuple(marks)),
                              current=live)
                if not live():
                    return
                status['complete'] = True
            except asyncio.CancelledError:
                status['aborted'] = True
                raise
            except Exception:
                status['aborted'] = True
            finally:
                if iterator is not None:
                    try:
                        await iterator.aclose()
                    except (Exception, asyncio.CancelledError):
                        status['aborted'] = True
                overall.cancel()
                changed.set()

        producer = asyncio.create_task(generate(), name='mishka-menu-native')
        producer._mishka_session_id = session_id
        producer._mishka_owner_current = current
        self._owned_text_jobs.add(producer)
        def observe(done):
            self._owned_text_jobs.discard(done)
            changed.set()
            if not done.cancelled():
                done.exception()
        producer.add_done_callback(observe)

        class Stream:
            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    while live():
                        if not queue.empty():
                            audio, cue = queue.get_nowait()
                            changed.set()
                            return replace(audio, token=token, session_id=session_id,
                                           generation_id=handle.generation), cue
                        if producer.done():
                            if status['complete']:
                                raise StopAsyncIteration
                            break
                        changed.clear()
                        await changed.wait()
                    raise RuntimeError('menu_native_stream_unavailable')
                except BaseException:
                    abort()
                    raise

            async def aclose(self):
                # Port rejection may close us before its first __anext__ call.
                abort()

        try:
            while queue.empty() and not producer.done() and not status['aborted']:
                changed.clear()
                await changed.wait()
            if not live():
                abort()
                return False
            if status['cached'] is not None:
                self._play_typed_audio(session_id, status['cached'], effect, token, journal_text=text)
                return True
            if queue.empty():
                abort()
                return False
            import uuid
            handle = PlaybackHandle(session_id=session_id,
                generation=self._session_epochs.get(session_id, 0),
                playback_id=f'{session_id}:{uuid.uuid4().hex}',
                playback_lease=effect['playback_lease'], response_id=effect['content_id'], token=token)
            self._register_audio_lease(session_id, handle.response_id, token, handle.playback_id,
                                       handle.playback_lease, duration_ms=0)
            self._remember_spoken_prompt(session_id, handle, effect.get('text'), text)
            journal = getattr(self, '_journal_audio_plan', None)
            if callable(journal):
                journal(session_id, handle.response_id, text, 'generated')
            effect.update(playback_id=handle.playback_id, generation=handle.generation, session_id=session_id)
            options = {'on_cue': self._menu_light_callback(handle)} if timed else {}
            self.audio.play_pcm_stream_owned(handle, Stream(), **options)
            return True
        except asyncio.CancelledError:
            abort()
            raise
        except Exception:
            abort()
            self._invalidate_audio_lease(session_id, 'failed')
            return False

    def _guest_greeting(self, session_id):
        """Keep the name out of effects, journal plans and cross-visit caches."""
        state = self.canonical_runtime.sessions.get(session_id)
        if not (state and state.active_audio_id == 'NAME_GREETING' and state.playback_lease):
            return None, ''
        name = self.canonical_runtime.guest_greeting_name(state)
        return (name, f'Рад знакомству, {name}!') if name else (None, '')

    def _dialogue_starter(self, session_id, base):
        """Optional first address, derived only from the current verified name.

        The canonical effect remains the public authored line. This privately
        rendered address never becomes a public/native echo cue or cache key.
        """
        from .age_policy import POLICIES
        from .clinic_content import CHAT_OPEN, CHAT_YOUNG
        from .private_welcome import valid_name
        state = self.canonical_runtime.sessions.get(session_id)
        if (self._chat_prompt_owner(session_id, state) is None
                or state.active_audio_id != 'DIALOGUE_INTRO' or not state.playback_lease
                or state.dialogue_memory.chat_invited or state.dialogue_memory.greeting_exchanged
                or base not in (*CHAT_OPEN, *CHAT_YOUNG)):
            return None, base
        known = (state.profile_status == 'identified' and self._identity_scope_live(session_id, 'personalize')
                 or state.profile_status == 'anonymous' and state.onboarding_name_collected)
        name = state.display_name if known and valid_name(state.display_name) else None
        if not name:
            return None, base
        # The greeting's vocative belongs inside the exclamation. Do not
        # prefix «Рома, привет! ...» or alter the question's punctuation.
        if base.startswith('Привет! '):
            text = f'Привет, {name}! {base[len("Привет! "):]}'
        else:
            text = f'{name}, {base[0].lower()}{base[1:]}'
        limit = POLICIES.get(state.age_band, POLICIES['3-5']).max_words
        if len(text.split()) > limit:
            return None, base
        return name, text

    def _dialogue_goodbye(self, session_id):
        """Derive private text only at render time; never put the name on an effect."""
        from .private_welcome import valid_name
        state = self.canonical_runtime.sessions.get(session_id)
        if not (state and state.mode == 'bear_dialogue' and state.audio_open
                and state.safety_severity == 'none' and state.active_audio_id == 'DIALOGUE_GOODBYE'
                and state.playback_lease):
            return None, ''
        known = (state.profile_status == 'identified' and self._identity_scope_live(session_id, 'personalize')
                 or state.profile_status == 'anonymous' and state.onboarding_name_collected)
        name = state.display_name if known and valid_name(state.display_name) else None
        call = 'Пока, ' + name if name else 'Пока'
        tail = 'До встречи!' if state.age_band == '1-3' else 'Буду рад слышать тебя снова.'
        return name, f'{call}. {tail}'

    async def _render_typed_audio(self, session_id, text, effect, token, current):
        if effect.get('content_id') == 'TYPED_SCHEDULE' and effect.get('_schedule_public'):
            from .canonical_services import SCHEDULE_GUEST_TEXT, SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_MISSING_TEXT
            if text not in {SCHEDULE_GUEST_TEXT, SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_MISSING_TEXT}:
                return None
        engine = self.bounded_s2s
        if (engine is None or not getattr(self.audio, 'private_pcm_supported', False)
                or not callable(getattr(self.audio, 'play_pcm_owned', None))
                or not callable(getattr(getattr(engine, 'normalizer', None), 'normalize', None))):
            return None
        # Native providers can resist cancellation. Keep a hard admission cap,
        # retaining their owner until actual completion instead of spawning more.
        if len(self._owned_text_jobs) >= 2:
            return None
        text = engine.normalizer.normalize(str(text or ''))
        render_limit = getattr(self, '_authored_speech_max_chars', engine.config.max_response_chars)
        literal_current = None
        private_starter = (effect.get('content_id') == 'DIALOGUE_INTRO'
            and text != engine.normalizer.normalize(effect.get('text') or ''))
        if effect.get('content_id') in {'DIALOGUE_GOODBYE', 'NAME_GREETING'} or private_starter:
            state = self.canonical_runtime.sessions.get(session_id)
            if private_starter:
                utterance = lambda sid: self._dialogue_starter(sid, effect.get('text'))
            else:
                utterance = self._guest_greeting if effect['content_id'] == 'NAME_GREETING' else self._dialogue_goodbye
            generation = self._profile_context_generations.get(session_id, 0)
            name, expected = utterance(session_id)
            owner_current = current
            def literal_current():
                return bool(owner_current() and state is not None
                    and self.canonical_runtime.sessions.get(session_id) is state
                    and state.playback_lease == effect.get('playback_lease')
                    and generation == self._profile_context_generations.get(session_id, 0)
                    and (name, expected) == utterance(session_id))
            if (not expected or (private_starter and not name)
                    or text != engine.normalizer.normalize(expected) or not literal_current()):
                return None
            current = literal_current
        elif effect.get('content_id') == 'PERSONAL_STORY_TOPIC':
            state = self.canonical_runtime.sessions.get(session_id)
            owner_current = current
            def literal_current():
                return bool(owner_current() and self.canonical_runtime.sessions.get(session_id) is state
                    and state is not None and state.audio_open and state.safety_severity == 'none'
                    and state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic'
                    and state.active_audio_id == 'PERSONAL_STORY_TOPIC' and state.playback_lease
                    and effect.get('playback_lease') == state.playback_lease)
            allowed_story_prompts = {
                engine.normalizer.normalize(STORY_TOPIC_PROMPT),
                engine.normalizer.normalize(STORY_TOPIC_CLARIFY_PROMPT),
            }
            if text not in allowed_story_prompts or not literal_current():
                return None
            current = literal_current
        elif effect.get('content_id') in {*HELP_AUDIO, 'CLINIC_INTRO', 'PHRASE_062', 'CONCERN_GUIDE', 'PROCEDURE_PAIN_QUESTION',
                                         'PROCEDURE_PAIN_CLARIFY', 'PAIN_CLARIFY', 'FEAR_CLARIFY'}:
            content_id = effect['content_id']
            state = self.canonical_runtime.sessions.get(session_id)
            expected = {**HELP_AUDIO,
                        'CLINIC_INTRO': clinic_intro(state.accessibility_policy.get('content_constraints', ()) if state else ()),
                        'PHRASE_062': STORY_PAUSE_GUIDE, 'CONCERN_GUIDE': CONCERN_GUIDE,
                        'PROCEDURE_PAIN_QUESTION': PROCEDURE_PAIN_QUESTION,
                        'PROCEDURE_PAIN_CLARIFY': PROCEDURE_PAIN_CLARIFY, 'PAIN_CLARIFY': PAIN_CLARIFY, 'FEAR_CLARIFY': FEAR_CLARIFY}[content_id]
            owner_current = current
            def literal_current():
                return bool(owner_current() and self.canonical_runtime.sessions.get(session_id) is state
                    and state is not None and state.audio_open
                    and state.safety_severity == ('concern' if content_id == 'CONCERN_GUIDE' else 'none')
                    and state.active_audio_id == content_id and state.playback_lease
                    and effect.get('playback_lease') == state.playback_lease
                    and (content_id != 'CLINIC_INTRO' or text == engine.normalizer.normalize(
                        clinic_intro(state.accessibility_policy.get('content_constraints', ()))))
                    and ((state.mode == 'wellbeing_check' and
                          owns_prompt(state.support_question_kind, content_id))
                         if content_id in HELP_AUDIO else
                         state.mode == 'support_intake' if content_id == 'CONCERN_GUIDE' else
                         state.mode == 'bear_dialogue' if content_id in {'CLINIC_INTRO', 'PROCEDURE_PAIN_QUESTION',
                             'PROCEDURE_PAIN_CLARIFY', 'PAIN_CLARIFY', 'FEAR_CLARIFY'} else
                         state.mode == 'story_pause_announcement' or
                         (state.mode == 'game_active' and state.substate == 'game_exit_confirmation')))
            if text != engine.normalizer.normalize(expected) or not literal_current():
                return None
            current = literal_current
        initiative_current = None
        if effect.get('content_id') == 'INITIATIVE_OFFER':
            render_limit = engine.config.max_response_chars
            from .activity_requests import initiative_offer_matches
            from .application import INITIATIVE_CONTROLS
            state = self.canonical_runtime.sessions.get(session_id)
            context = self.conversation_contexts.get(session_id)
            offer = getattr(state, 'pending_initiative', None)
            owner_current = current
            def initiative_current():
                return bool(owner_current() and self.canonical_runtime.sessions.get(session_id) is state
                    and self.conversation_contexts.get(session_id) is context
                    and state is not None and state.mode == 'bear_dialogue' and state.audio_open
                    and state.safety_severity == 'none' and state.active_audio_id == 'INITIATIVE_OFFER'
                    and bool(state.playback_lease) and effect.get('playback_lease') == state.playback_lease
                    and state.pending_initiative is offer and getattr(context, 'initiative', None) is offer
                    and getattr(context, 'session_id', None) == session_id
                    and initiative_offer_matches(offer, context))
            if not initiative_current():
                return None
            raw = engine.normalizer.normalize(offer.text)
            controls = engine.normalizer.normalize(INITIATIVE_CONTROLS)
            if (not raw or len(raw) > render_limit
                    or text != engine.normalizer.normalize(offer.text + ' ' + INITIATIVE_CONTROLS)):
                return None
            current = initiative_current
            render_limit += len(' ' + controls)
        if not text or len(text) > render_limit:
            return None
        from .s2s import CachedTTSProvider, ResilientVoiceProvider
        tts, voice = engine.tts, engine.voice
        while isinstance(tts, CachedTTSProvider):
            tts = tts.delegate
        if isinstance(voice, ResilientVoiceProvider):
            voice = voice.primary
        convert = getattr(voice, 'convert_private', None)
        if not callable(convert):
            return None
        loop = asyncio.get_running_loop()
        render_deadline = loop.time() + min(
            getattr(self.audio, 'owned_render_timeout_s', 8.), engine.config.max_turn_seconds)
        # Keep the actual producer admitted until it exits, but revoke its
        # render/cache authority at the absolute deadline even if the waiting
        # caller has not yet been rescheduled to deliver cancellation.
        cancelled = lambda: (loop.time() >= render_deadline or not current()
                             or loop.time() >= render_deadline)
        fact_guard = fact_receipt = None
        weather_stage = (lambda stage: self._weather_audio_stage(stage,
            warmup=effect.get('_fact_warmup') is True)) if effect.get('content_id') == 'TYPED_WEATHER' else None
        async def render():
            nonlocal fact_guard, fact_receipt
            if cancelled():return None
            render_tts, render_convert = tts, convert
            validation_text = text
            page = key = cache = None
            section_current = None
            if initiative_current is not None:
                # The exact private offer already passed its full semantic contract upstream.
                validation = await engine.response_validator.validate_trusted(text)
            elif (effect.get('content_id') in {'TYPED_WEATHER', 'TYPED_DATE'}
                    or (effect.get('content_id') == 'TYPED_SCHEDULE'
                        and effect.get('_schedule_public') is True)):
                from .public_menu_audio import PublicMenuAudioCache, providers, _fact_voice_idle
                from .schedule_weather import ProductionScheduleWeatherService, WeatherCacheStore
                content_id = effect['content_id']
                candidate = getattr(self, '_public_menu_audio_cache', None)
                if isinstance(candidate, PublicMenuAudioCache):
                    key = candidate.fact_key(self, content_id, text)
                    if key is not None:
                        cache = candidate
                        fact_guard = lambda: (self._public_menu_audio_cache is cache
                            and cache.fact_key(self, content_id, text) == key)
                        fact_receipt = (key[0], key[1].hex())
                    elif (weather_stage is not None
                            and isinstance(self.schedule_weather, ProductionScheduleWeatherService)
                            and isinstance(self.schedule_weather.cache_store, WeatherCacheStore)
                            and text.startswith(tuple(engine.normalizer.normalize(prefix) for prefix in (
                                'Прогноз погоды на сегодня:', 'По прогнозу на сегодня:')))):
                        # A fact can expire between the typed renderer and audio admission.
                        return None
                # Both date and weather keep full semantic validation, even on
                # hits. Only the exact public schedule literals admitted above
                # may take the existing authored path.
                if weather_stage is not None:
                    weather_stage('validation_start')
                if content_id == 'TYPED_SCHEDULE':
                    validation = await engine.response_validator.validate_trusted(text)
                else:
                    validation = await engine.response_validator.validate(text)
                if weather_stage is not None:
                    weather_stage('validation_ready')
                if fact_guard is not None and not fact_guard():
                    return None
                if effect.get('_fact_warmup') is True and not _fact_voice_idle(self):
                    return None
                render_tts, render_voice = providers(self)
                render_convert = getattr(render_voice, 'convert_private', None)
                if not callable(render_convert):
                    return None
            elif effect.get('content_id') in MENU_AUDIO_IDS:
                from .public_menu_audio import PublicMenuAudioCache, current_menu_page
                page = current_menu_page(self, session_id, text)
                if page is None or MENU_PCM_MODES[effect['content_id']] != page.scene:
                    return None
                validation_text = await self._menu_validation_text(session_id, text)
                if validation_text is None:
                    return None
                validation = await engine.response_validator.validate_trusted(validation_text)
                if current_menu_page(self, session_id, text) != page:
                    return None
                # Capture the same live provider pair whose identity keys the
                # cache, after all awaited descriptor validation has finished.
                from .public_menu_audio import providers
                render_tts, render_voice = providers(self)
                render_convert = getattr(render_voice, 'convert_private', None)
                if not callable(render_convert):
                    return None
                candidate = getattr(self, '_public_menu_audio_cache', None)
                if page.scene != 'support_menu' and isinstance(candidate, PublicMenuAudioCache):
                    cache = candidate
                    key = cache.key(self, page, text)
            elif effect.get('content_id') in SECTION_PCM_MODES:
                from .public_menu_audio import PublicMenuAudioCache, current_section_cue, providers
                section_current = lambda: current_section_cue(self, session_id, effect['content_id'],
                    text, effect.get('playback_lease'))
                if not section_current():
                    return None
                validation = await engine.response_validator.validate_trusted(text)
                if not section_current():
                    return None
                render_tts, render_voice = providers(self)
                render_convert = getattr(render_voice, 'convert_private', None)
                if not callable(render_convert):
                    return None
                candidate = getattr(self, '_public_menu_audio_cache', None)
                if isinstance(candidate, PublicMenuAudioCache):
                    cache = candidate
                    key = cache.section_key(self, effect['content_id'], text)
            elif literal_current is not None:
                validation = await engine.response_validator.validate_trusted(text)
                if (effect.get('content_id') in {'DIALOGUE_GOODBYE', 'NAME_GREETING'} or private_starter) and name and self.name_audio_registry is not None:
                    from .name_audio import VisitNameTTSProvider
                    render_tts = VisitNameTTSProvider(tts, name, self.name_audio_registry)
                if (effect.get('content_id') == 'PHRASE_062'
                        or (effect.get('content_id') == 'PERSONAL_STORY_TOPIC'
                            and text == engine.normalizer.normalize(STORY_TOPIC_PROMPT))):
                    from .public_menu_audio import PublicMenuAudioCache, providers
                    render_tts, render_voice = providers(self)
                    render_convert = getattr(render_voice, 'convert_private', None)
                    if not callable(render_convert):
                        return None
                    candidate = getattr(self, '_public_menu_audio_cache', None)
                    if isinstance(candidate, PublicMenuAudioCache):
                        cache = candidate
                        key = cache.section_key(self, effect['content_id'], text)
                        section_current = literal_current
            elif effect.get('content_id') == 'STORY_GUIDE':
                from .scene_menus import STORY_GUIDES
                if text not in {engine.normalizer.normalize(value) for value in STORY_GUIDES}:
                    return None
                validation = await engine.response_validator.validate_trusted(text)
            elif effect.get('content_id') in {'DAY_CLARIFY', 'MENU_CLARIFY'}:
                allowed_clarify = {
                    engine.normalizer.normalize(DAY_CLARIFY_TEXT),
                    engine.normalizer.normalize(MENU_CLARIFY_ROOT_TEXT),
                    engine.normalizer.normalize(MENU_CLARIFY_SUPPORT_TEXT),
                }
                state = self.canonical_runtime.sessions.get(session_id)
                if (effect['content_id'] == 'MENU_CLARIFY' and state
                        and state.mode in {'root_menu', 'menu_ready'}):
                    from .scene_menus import HOME_LIST_HINTS, HOME_CHOICE_TEXT
                    allowed_clarify.update(engine.normalizer.normalize(value) for value in
                                           (*HOME_LIST_HINTS.values(), HOME_CHOICE_TEXT))
                if effect['content_id'] == 'DAY_CLARIFY':
                    allowed_clarify.update(engine.normalizer.normalize(value) for value in
                                           (DAY_PERSON_TEXT, DAY_UNKNOWN_TEXT, DAY_CANCEL_TEXT))
                if text not in allowed_clarify:
                    return None
                validation = await engine.response_validator.validate_trusted(text)
            elif effect.get('content_id') == CATALOGUE_CLARIFY:
                state = self.canonical_runtime.sessions.get(session_id)
                if (cancelled() or self._catalogue_voice_scope(session_id) is None
                        or state.active_audio_id != CATALOGUE_CLARIFY or not state.playback_lease
                        or effect.get('playback_lease') != state.playback_lease
                        or text != engine.normalizer.normalize(CATALOGUE_CLARIFY_TEXT)):
                    return None
                validation = await engine.response_validator.validate_trusted(text)
            elif effect.get('content_id') == 'GAME_PRAISE':
                from .canonical_contract import PRAISE_PHRASES
                if text not in PRAISE_PHRASES:
                    return None
                validation = await engine.response_validator.validate_trusted(text)
            elif effect.get('content_id') == 'NAME_BUTTON_HINT':
                from .canonical_contract import NAME_FRAGMENT_HINT, NAME_SKIP_HINT
                allowed_hints = {
                    engine.normalizer.normalize(item) for item in (
                        NAME_SKIP_HINT,
                        NAME_FRAGMENT_HINT,
                        "Давай без имени.",
                    )
                }
                if text not in allowed_hints:
                    return None
                validate_trusted = getattr(engine.response_validator, 'validate_trusted', None)
                validation = await (validate_trusted(text) if callable(validate_trusted)
                                    else engine.response_validator.validate(text))
            elif effect.get('content_id') == 'AGE_CLARIFY':
                allowed_age_clarify = {
                    engine.normalizer.normalize("Сколько тебе лет сейчас? Назови одно число."),
                    engine.normalizer.normalize("Тогда сколько тебе лет? Скажи число или нажми кнопку."),
                }
                if text not in allowed_age_clarify:
                    return None
                validate_trusted = getattr(engine.response_validator, 'validate_trusted', None)
                validation = await (validate_trusted(text) if callable(validate_trusted)
                                    else engine.response_validator.validate(text))
            elif effect.get('content_id') == 'TYPED_CARD_DOCTORS':
                # This exact application template contains private source names.
                # Validate its current atomic DTO and rendering receipt locally;
                # never send those names to the semantic/model-output gate.
                from .identity import _card_doctor_facts
                from .canonical_services import TypedInfoRenderer
                if cancelled() or not self._identity_scope_live(session_id, 'personalize'):
                    return None
                try:
                    facts = _card_doctor_facts(self._canonical_profiles.get(session_id) or {})
                    expected = TypedInfoRenderer(None, facts, None)._card_doctors_text()
                except (ValueError, TypeError, KeyError, RuntimeError):
                    return None
                if engine.normalizer.normalize(expected) != text:
                    return None
                validation = await engine.response_validator.validate_trusted(text)
            else:
                validation = await engine.response_validator.validate(text)
            if cancelled() or not validation.allowed:return None
            if cache is not None:
                if page is not None:
                    self._remember_public_menu_audio(cache, key, page, text, session_id)
                cached = cache.get(key, token, session_id)
                if cached is not None:
                    if weather_stage is not None:
                        weather_stage('cache_hit')
                        weather_stage('pcm_ready')
                    return cached
            from .name_audio import synthesize_private_text
            render_cancelled = lambda: cancelled() or (fact_guard is not None and not fact_guard())
            if (page is not None and getattr(self.audio, "menu_cues_supported", False)
                    and getattr(self.audio, "private_pcm_stream_supported", False)):
                from .public_menu_audio import render_menu_parts
                audio = await render_menu_parts(page, text, render_tts, render_convert, token, render_cancelled)
            else:
                audio = await synthesize_private_text(render_tts, text, token, render_cancelled,
                    observe=weather_stage)
                if render_cancelled() or not valid_pcm(audio):return None
                audio = await render_convert(audio, render_cancelled)
            if render_cancelled() or not valid_pcm(audio):return None
            if section_current is not None and not section_current():
                return None
            if cache is not None:
                # A cancellation-resistant provider cannot populate a menu
                # after a timeout, remapping or revoked semantic owner.
                if (asyncio.current_task().cancelling()
                        or (fact_guard is not None and not fact_guard())
                        or (fact_guard is None and (
                            (section_current is None and current_menu_page(self, session_id, text) != page)
                            or (cache.section_key(self, effect['content_id'], text) if section_current is not None
                                else cache.key(self, page, text)) != key))):
                    return None
                cache.put(key, audio, current=lambda: not render_cancelled()
                          and not asyncio.current_task().cancelling()
                          and (section_current is None or section_current())
                          and loop.time() < render_deadline)
            if render_cancelled():
                return None
            if weather_stage is not None:
                weather_stage('pcm_ready')
            return audio
        task = asyncio.create_task(render(),name='mishka-typed-audio')
        task._mishka_session_id = session_id
        task._mishka_owner_current = current
        self._owned_text_jobs.add(task)
        def observe(done):
            self._owned_text_jobs.discard(done)
            if not done.cancelled():done.exception()
        task.add_done_callback(observe)
        try:
            done,_ = await asyncio.wait({task},timeout=max(0., render_deadline - loop.time()))
            if not done or loop.time() >= render_deadline:
                if not task.done():
                    task.cancel()
                return None
            if not current() or task.cancelled() or (fact_guard is not None and not fact_guard()):
                return None
            result = task.result()
            if loop.time() >= render_deadline:
                return None
            if result is not None and fact_receipt is not None:
                effect['_fact_audio_key'] = fact_receipt
            return result
        except asyncio.CancelledError:
            task.cancel()
            raise
        except Exception:
            return None

    def _play_typed_audio(self, session_id, audio, effect, token, *, journal_text=None):
        response_id = effect['content_id']
        if response_id == 'NAME_GREETING':
            _, expected = self._guest_greeting(session_id)
            if not expected or journal_text != expected:
                raise ValueError('guest_greeting_owner_stale')
            journal_text = None
        if response_id == 'DIALOGUE_GOODBYE':
            # Recheck after lighting I/O, just before acquiring a playback lease.
            goodbye_name, expected = self._dialogue_goodbye(session_id)
            if not expected or journal_text != expected:
                raise ValueError('goodbye_owner_stale')
            journal_text = None
        if '_fact_audio_key' in effect:
            # Recheck after caller awaits (such as dialogue lighting), before a lease exists.
            expected = effect.pop('_fact_audio_key')
            cache = getattr(self, '_public_menu_audio_cache', None)
            text = self.bounded_s2s.normalizer.normalize(journal_text or '')
            key = cache.fact_key(self, response_id, text) if cache is not None else None
            if (key is None or (key[0], key[1].hex()) != expected
                    or (response_id == 'TYPED_SCHEDULE' and effect.get('_schedule_public') is not True)):
                raise ValueError('weather_audio_stale' if response_id == 'TYPED_WEATHER' else 'day_audio_stale')
        private_starter = (response_id == 'DIALOGUE_INTRO' and journal_text != effect.get('text')
            and self.bounded_s2s.normalizer.normalize(journal_text or '') !=
                self.bounded_s2s.normalizer.normalize(effect.get('text') or ''))
        if private_starter:
            name, expected = self._dialogue_starter(session_id, effect.get('text'))
            if not name or journal_text != expected:
                raise ValueError('chat_starter_owner_stale')
        if response_id not in TYPED_AUDIO_IDS | MENU_AUDIO_IDS:
            raise ValueError('typed_audio_invalid_owner')
        import uuid
        handle = PlaybackHandle(session_id=session_id,
            generation=self._session_epochs.get(session_id,0),
            playback_id=f'{session_id}:{uuid.uuid4().hex}',
            playback_lease=effect['playback_lease'],response_id=response_id,token=token)
        self._register_audio_lease(session_id,response_id,token,handle.playback_id,
            handle.playback_lease,duration_ms=int(1000*len(audio.samples)/audio.sample_rate))
        if response_id in {'DIALOGUE_INTRO', 'DIALOGUE_RETURN'}:
            self._remember_spoken_prompt(session_id, handle, effect.get('text'), journal_text)
        journal = getattr(self, '_journal_audio_plan', None)
        if callable(journal):
            private = (private_starter or response_id in {'TYPED_CARD_DOCTORS', 'DIALOGUE_GOODBYE', 'NAME_GREETING'}
                       or (response_id == 'TYPED_SCHEDULE' and not effect.get('_schedule_public')))
            journal(session_id, response_id, None if private_starter else journal_text, 'generated', private=private)
        if response_id == 'NAME_GREETING':
            self._active_audio[session_id]['_guest_generation'] = self._profile_context_generations.get(session_id, 0)
        if response_id == 'DIALOGUE_GOODBYE':
            self._active_audio[session_id]['_goodbye_without_name'] = goodbye_name is None
        if response_id == 'TYPED_SCHEDULE':
            self._active_audio[session_id]['_schedule_public'] = effect.get('_schedule_public') is True
        if response_id == CATALOGUE_CLARIFY:
            import copy
            lease = self._active_audio[session_id]
            lease['_catalogue_choice_scope'] = self._catalogue_voice_scope(session_id)
            lease['_catalogue_choice_descriptor'] = copy.deepcopy(
                self.canonical_runtime.sessions[session_id].scene_menu_descriptor)
        effect.update(playback_id=handle.playback_id,generation=handle.generation,session_id=session_id)
        try:
            if (response_id in MENU_AUDIO_IDS and getattr(audio, "menu_marks", ())
                    and getattr(self.audio, "private_pcm_stream_supported", False)):
                async def segments():
                    marks = audio.menu_marks
                    for (start, cue), (end, _) in zip(marks, marks[1:] + ((len(audio.samples), ()),)):
                        yield replace(audio, samples=audio.samples[start:end], menu_marks=(),
                                      token=token, session_id=session_id, generation_id=handle.generation), cue
                self.audio.play_pcm_stream_owned(handle, segments(), on_cue=self._menu_light_callback(handle))
            else:
                self.audio.play_pcm_owned(handle,replace(audio,token=token,
                    session_id=session_id,generation_id=handle.generation))
        except Exception:
            self._invalidate_audio_lease(session_id,'failed')
            raise
