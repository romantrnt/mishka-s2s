"""Public menu cache boundaries; providers are synthetic and never use a GPU."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.foundation.public_menu_audio import (
    PublicMenuAudioCache, enable_public_menu_audio_cache, menu_validation_text,
    public_menu_audio_plan, public_menu_audio_readiness, public_section_audio_readiness,
    warm_public_section_audio,
)
from app.foundation.scene_menus import SECTION_TEXTS
from app.foundation.s2s import AudioChunk
from test_scene_menu_runtime import Harness


class Validator:
    async def validate_trusted(self, text, **kwargs):
        return SimpleNamespace(allowed=True)
    async def validate(self, text, **kwargs):
        return SimpleNamespace(allowed=True)


class Voice:
    def __init__(self):
        self.tts_calls = self.voice_calls = 0
        self.entered, self.release = asyncio.Event(), None
        self.resist = False
        self.model_sha256 = 'a' * 64
    def configuration_readiness(self):
        return {'model_sha256': self.model_sha256}
    async def synthesize(self, text, token, cancelled):
        self.tts_calls += 1
        self.entered.set()
        if self.release is not None:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                if not self.resist:
                    raise
                await self.release.wait()
        return AudioChunk((.125, .25), 24000, token)
    async def convert_private(self, audio, cancelled):
        self.voice_calls += 1
        return replace(audio, samples=(.5, .75), sample_rate=16000)


def setup():
    h = Harness()
    voice = Voice()
    engine = h.app.bounded_s2s
    engine.tts = engine.voice = voice
    engine.response_validator = Validator()
    h.state.mode = 'game_menu'
    page = h.app.canonical_runtime._menu_page(h.state)
    h.state.scene_menu_descriptor = page.as_dict()
    cache = enable_public_menu_audio_cache(h.app)
    return h, voice, cache, page


async def render(h, page, token=1, content_id='MENU_GAME', current=lambda: True):
    return await h.app._render_typed_audio(h.sid, page.spoken_text,
        {'content_id': content_id}, token, current)


@pytest.mark.asyncio
async def test_hit_uses_final_voice_pcm_without_extra_inference_and_rebinds_owner():
    h, voice, cache, page = setup()
    try:
        first = await render(h, page, token=1)
        second = await render(h, page, token=92)
        assert (voice.tts_calls, voice.voice_calls) == (1, 1)
        assert second is not first and second.samples == (.5, .75)
        assert second.sample_rate == 16000 and second.token == 92 and second.session_id == h.sid
        assert cache.snapshot()['entries'] == 1 and cache.snapshot()['hits'] == 1
        assert not hasattr(cache, 'save')
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['title', 'mapping', 'provider', 'config', 'loaded_model'])
async def test_changed_public_contract_or_loaded_provider_misses(change):
    h, voice, cache, page = setup()
    try:
        await render(h, page)
        if change in {'title', 'mapping'}:
            item = replace(page.items[0], **({'title': 'Новый свет'} if change == 'title' else {'id': 'new-public-id'}))
            text = page.spoken_text.replace(page.items[0].title, item.title)
            page = replace(page, items=(item, *page.items[1:]), spoken_text=text)
            h.app.canonical_runtime._menu_page = lambda state: page
            h.state.scene_menu_descriptor = page.as_dict()
        if change == 'provider':
            h.app.bounded_s2s.voice = Voice()
        if change == 'config':
            h.app.bounded_s2s.config = replace(h.app.bounded_s2s.config, tts_timeout_s=11)
        if change == 'loaded_model':
            voice.model_sha256 = 'b' * 64
        assert await render(h, page) is not None
        assert voice.tts_calls == 2
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_hit_still_validates_live_mapping_and_trusted_text_first():
    h, voice, cache, page = setup()
    try:
        await render(h, page)
        h.state.scene_menu_descriptor['items'][0]['id'] = 'obsolete'
        assert await render(h, page) is None
        h.state.scene_menu_descriptor = page.as_dict()
        async def blocked(*args, **kwargs):
            return SimpleNamespace(allowed=False, reason='blocked')
        h.app.bounded_s2s.response_validator.validate_trusted = blocked
        assert await render(h, page) is None
        assert voice.tts_calls == 1 and cache.hits == 0
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content_id', ['TYPED_DATE', 'TYPED_WEATHER', 'TYPED_WHAT_NEXT', 'PERSONAL_WELCOME', 'GAME_PROMPT'])
async def test_non_menu_content_is_never_cached(content_id):
    h, voice, cache, page = setup()
    try:
        await render(h, page, content_id=content_id)
        await render(h, page, content_id=content_id)
        assert voice.tts_calls == 2 and cache.snapshot()['entries'] == 0
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cause', ['stale', 'timeout'])
async def test_stale_or_cancellation_resistant_late_result_cannot_fill_cache(cause):
    h, voice, cache, page = setup()
    voice.release = asyncio.Event()
    live = [True]
    if cause == 'timeout':
        voice.resist = True
        h.app.audio.owned_render_timeout_s = .02
    pending = asyncio.create_task(render(h, page, current=lambda: live[0]))
    try:
        await voice.entered.wait()
        if cause == 'stale':
            live[0] = False
            voice.release.set()
        assert await pending is None
        voice.release.set()
        if h.app._owned_text_jobs:
            await asyncio.gather(*tuple(h.app._owned_text_jobs), return_exceptions=True)
        assert cache.snapshot()['entries'] == 0
    finally:
        voice.release.set()
        await h.close()


def test_entry_and_compact_pcm_byte_bounds():
    h, voice, _, page = setup()
    cache = PublicMenuAudioCache(max_entries=2, max_bytes=16)
    for index in range(3):
        key = cache.key(h.app, replace(page, page=index), page.spoken_text)
        assert cache.put(key, AudioChunk((.5, .75), 16000, 0))
    assert cache.snapshot()['entries'] == 2 and cache.bytes == 16
    key = cache.key(h.app, page, page.spoken_text)
    assert not cache.put(key, AudioChunk((.1,) * 5, 16000, 0))
    assert cache.bytes <= 16


@pytest.mark.asyncio
async def test_warmup_uses_real_public_pages_without_sessions_owner_or_playback():
    h, voice, cache, _ = setup()
    try:
        h.app.canonical_runtime.sessions.clear()
        h.app.audio.private_pcm_supported = False
        def forbidden(*args, **kwargs):
            raise AssertionError('warmup queried a patient or dispatched audio')
        h.app._canonical_profiles = SimpleNamespace(get=forbidden)
        h.app.audio.play_pcm_owned = forbidden
        plan = public_menu_audio_plan(h.app)
        assert 1 <= len(plan) <= 32 and plan[-1].scene == 'game_menu'
        assert not any(page.scene == 'personal_story_theme' for page in plan)
        updates = []
        result = await h.app.warm_public_menu_audio(progress=updates.append)
        assert result['ok'] and result['rendered'] == len(plan) and result['entries'] == len(plan)
        assert voice.tts_calls == voice.voice_calls == len(plan)
        assert len(updates) == len(plan) and updates[-1]['completed'] == len(plan)
        again = await h.app.warm_public_menu_audio()
        assert again['ok'] and again['rendered'] == 0 and again['hits'] == len(plan)
        assert voice.tts_calls == len(plan) and not h.app.canonical_runtime.sessions
        assert public_menu_audio_readiness(h.app)['ok']
        cache._entries.pop(next(iter(cache._entries)))
        assert not public_menu_audio_readiness(h.app)['ok']
    finally:
        # Restore the ordinary empty identity repository for shutdown cleanup.
        h.app._canonical_profiles = {}
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('approved_hash', [
    '239c1c3d0308d2a20693c8818dfd5c77a04a1d030f0e69554b2c3cd4971637db',
    '21a29500591e0e085b4d78a6e715167e92e7e3fa87594cee617d39793e9574ec',
])
async def test_telefon_exception_remains_exact_not_a_blanket_catalogue_bypass(approved_hash):
    h, voice, cache, page = setup()
    try:
        from app.foundation.menu_content import MenuItem
        page = replace(page, scene='fixed_story_menu', items=(MenuItem(1, 'fixed_neznayka_v1', 'Телефон'),),
                       spoken_text='Один — Телефон. Пять — помощь. Семь — назад.')
        async def trusted(text, **kwargs):
            return SimpleNamespace(allowed='Телефон' not in text, reason='personal_data')
        h.app.bounded_s2s.response_validator.validate_trusted = trusted
        record = {'display_title': 'Телефон', 'audio_sha256': approved_hash}
        h.app.canonical_runtime.stories = SimpleNamespace(get_verified=lambda story_id: record)
        assert await menu_validation_text(h.app, page, page.spoken_text) == page.spoken_text.replace('Телефон', 'Сказка')
        record['audio_sha256'] = '0' * 64
        assert await menu_validation_text(h.app, page, page.spoken_text) is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_provider_replaced_while_validating_cannot_poison_new_identity():
    h, original, cache, page = setup()
    replacement = Voice()
    replacement.model_sha256 = 'b' * 64
    async def validate(text, **kwargs):
        if text == page.spoken_text:
            h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = replacement
            await asyncio.sleep(0)
        return SimpleNamespace(allowed=True)
    h.app.bounded_s2s.response_validator.validate_trusted = validate
    try:
        assert await render(h, page) is not None
        assert original.tts_calls == original.voice_calls == 0
        assert replacement.tts_calls == replacement.voice_calls == 1
        assert await render(h, page) is not None
        assert replacement.tts_calls == 1 and cache.hits == 1
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_old_full_menu_warmup_leaves_all_section_cues_cold():
    h, voice, cache, _ = setup()
    try:
        assert (await h.app.warm_public_menu_audio())['ok']
        status = public_section_audio_readiness(h.app)
        assert not status['ok'] and status['sections'] == status['missing'] == len(SECTION_TEXTS) + 2
        h.state.mode, h.state.active_audio_id, h.state.playback_lease = 'game_menu', 'SECTION_GAME', 'cold'
        calls = voice.tts_calls
        assert await h.app._render_typed_audio(h.sid, SECTION_TEXTS['SECTION_GAME'],
            {'content_id':'SECTION_GAME', 'playback_lease':'cold'}, 1, lambda: True) is not None
        assert voice.tts_calls == calls + 1  # The former startup path still ran Vox on first entry.
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_public_cue_warmup_uses_no_session_then_first_actual_entry_needs_no_inference():
    h, voice, cache, _ = setup()
    state = h.state
    h.app.canonical_runtime.sessions.clear()
    h.app.audio.private_pcm_supported = False
    def forbidden(*args, **kwargs):
        raise AssertionError('section warmup accessed identity, playback, or live TTS after warmup')
    h.app._canonical_profiles = SimpleNamespace(get=forbidden)
    play = h.app.audio.play_pcm_owned
    h.app.audio.play_pcm_owned = forbidden
    try:
        updates = []
        result = await warm_public_section_audio(h.app, progress=updates.append)
        assert result['ok'] and result['sections'] == result['rendered'] == result['entries'] == len(SECTION_TEXTS) + 2
        assert voice.tts_calls == voice.voice_calls == len(SECTION_TEXTS) + 2 and len(updates) == len(SECTION_TEXTS) + 2
        assert public_section_audio_readiness(h.app)['ok']
        assert not h.app.canonical_runtime.sessions and not h.app._active_audio
        h.app.canonical_runtime.sessions[h.sid] = state
        state.mode, state.active_audio_id, state.playback_lease = 'root_menu', None, None
        state.scene_menu_seen = ['game_menu']
        h.app.audio.private_pcm_supported = True
        h.app.audio.play_pcm_owned = play
        voice.synthesize = forbidden
        await h.button(1)
        assert h.played[-1].response_id == 'SECTION_GAME'
        assert h.state.active_audio_id == 'SECTION_GAME' and cache.hits == 1
        assert voice.tts_calls == voice.voice_calls == len(SECTION_TEXTS) + 2
        again = await warm_public_section_audio(h.app)
        assert again['ok'] and again['rendered'] == 0 and again['hits'] == len(SECTION_TEXTS) + 2
        assert cache.max_entries == 32 and cache.max_bytes == 64 * 1024 * 1024
    finally:
        h.app._canonical_profiles = {}
        await h.close()


@pytest.mark.asyncio
async def test_blocked_section_is_not_cached_and_retry_only_fills_the_missing_cue():
    h, voice, cache, _ = setup()
    original = h.app.bounded_s2s.response_validator.validate_trusted
    async def validate(text, **kwargs):
        if text == SECTION_TEXTS['SECTION_GAME']:
            return SimpleNamespace(allowed=False)
        return await original(text, **kwargs)
    h.app.bounded_s2s.response_validator.validate_trusted = validate
    try:
        result = await warm_public_section_audio(h.app)
        assert not result['ok'] and result['failed'] == result['missing'] == 1
        assert voice.tts_calls == voice.voice_calls == result['entries'] == len(SECTION_TEXTS) + 1
        h.app.bounded_s2s.response_validator.validate_trusted = original
        again = await warm_public_section_audio(h.app)
        assert again['ok'] and again['rendered'] == 1 and again['hits'] == len(SECTION_TEXTS) + 1
        voice.model_sha256 = 'b' * 64
        assert public_section_audio_readiness(h.app)['missing'] == len(SECTION_TEXTS) + 2
        assert cache.bytes == 0
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_cancelled_section_warmup_cannot_fill_cache_late():
    h, voice, cache, _ = setup()
    voice.release = asyncio.Event()
    voice.resist = True
    pending = asyncio.create_task(warm_public_section_audio(h.app))
    try:
        await voice.entered.wait()
        pending.cancel()
        await asyncio.sleep(0)
        voice.release.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert cache.bytes == 0 and public_section_audio_readiness(h.app)['missing'] == len(SECTION_TEXTS) + 2
    finally:
        voice.release.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()
