"""Operator-only existing public PCM export, with no live services or hardware."""
import asyncio
import hashlib
import struct
import threading

import httpx
import pytest

from app.foundation.canonical_contract import CanonicalState
from app.foundation.config import Settings
from app.foundation.menu_content import MenuItem, MenuPage
from app.foundation.public_menu_audio import enable_public_menu_audio_cache
from app.foundation.s2s import AudioChunk
from app.foundation.stand import create_stand_app

TOKEN = 'synthetic_public_menu_export_' + 'a' * 40
PATH = '/stand/operator/public-menu-audio'
QUERY = '?content_id=MENU_FIXED_STORY&age_band=3-5&page=0'


def seed(app):
    cache = app._public_menu_audio_cache
    page = MenuPage('fixed_story_menu', 0, 1, (MenuItem(1, 'synthetic_forest', 'Лес'),),
                    (1, 7), 'Один — Лес. Семь — назад.')
    raw = struct.pack('<4I', 0x3e000001, 0x80000000, 0x3dcccccd, 0xbf000001)
    key = cache.key(app, page, page.spoken_text)
    assert cache.put(key, AudioChunk(struct.unpack('<4f', raw), 48000, 0))
    app.canonical_runtime.sessions['PRIVATE_VISITOR_CANARY'] = CanonicalState(
        'PRIVATE_VISITOR_CANARY', mode='fixed_story_menu', handset='up', age_band='3-5')
    app._remember_public_menu_audio(cache, key, page, page.spoken_text, 'PRIVATE_VISITOR_CANARY')
    return cache, key, raw


def snapshot(cache):
    return (tuple(cache._entries.items()), cache._source, cache._generation,
            cache.hits, cache.misses, cache.bytes, dict(cache._provider_evidence))


@pytest.mark.asyncio
@pytest.mark.parametrize('token', ['', TOKEN])
async def test_public_export_requires_operator_credentials_even_if_unconfigured(token):
    api = create_stand_app(Settings(profile='mock', stand_access_token=token))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand') as client:
            for suffix, headers in [(QUERY, {}), (QUERY, {'x-stand-token': 'wrong'}),
                                    (QUERY + '&token=' + TOKEN, {})]:
                result = await client.get(PATH + suffix, headers=headers)
                assert result.status_code == (401 if token else 503)
                assert result.headers['cache-control'] == 'no-store'
                assert 'text' not in result.json()
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
async def test_export_is_exact_float32_pregain_and_does_not_read_assets_or_mutate_cache(monkeypatch):
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    app = api.state.stand.application
    cache, key, raw = seed(app)
    before = snapshot(cache)
    def forbidden(*args, **kwargs): raise AssertionError('export must be read only')
    from pathlib import Path
    for obj, method in [(cache, 'key'), (cache, 'get'), (cache, 'readiness'),
                        (app, 'warm_public_menu_audio'), (app.bounded_s2s.tts, 'synthesize'),
                        (app.audio, 'play_pcm_owned'), (Path, 'read_bytes')]:
        monkeypatch.setattr(obj, method, forbidden)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand',
                headers={'x-stand-token': TOKEN}) as client:
            metadata = await client.get(PATH + QUERY)
            assert metadata.status_code == 200 and metadata.headers['cache-control'] == 'no-store'
            value = metadata.json()
            assert value['text'] == 'Один — Лес. Семь — назад.'
            assert value['text_stage'] == 'validated_menu_text_before_tts_preprocessing'
            assert value['tts_prepared_text_retained'] is False
            assert value['pcm_stage'] == 'cache_pcm_before_playback_gain'
            assert (value['sample_rate_hz'], value['samples'], value['pcm_sha256']) == (48000, 4, hashlib.sha256(raw).hexdigest())
            assert value['descriptor_sha256'] == key[1].hex()
            assert 'PRIVATE_VISITOR_CANARY' not in metadata.text
            wav = await client.get(PATH + QUERY + '&format=wav')
            assert wav.status_code == 200 and wav.headers['content-type'] == 'audio/wav'
            assert wav.headers['cache-control'] == 'no-store' and wav.headers['x-pcm-stage'] == value['pcm_stage']
            data = wav.content
            assert data[:4] == b'RIFF' and struct.unpack_from('<I', data, 4)[0] == len(data) - 8
            assert data[8:12] == b'WAVE' and struct.unpack_from('<H', data, 20)[0] == 3
            offset = data.index(b'data')
            assert data[offset + 8:] == raw  # Includes negative zero and exact low mantissa bits.
            assert snapshot(cache) == before
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('suffix', [
    '?content_id=PERSONAL_STORY', '?content_id=PERSONAL_WELCOME', '?content_id=MENU_DAY',
    '?content_id=MENU_STORY_THEMES', '?content_id=MENU_FIXED_STORY&text=PRIVATE_CANARY',
    '?content_id=MENU_FIXED_STORY&path=/tmp/private', '?content_id=MENU_FIXED_STORY&hash=secret',
    '?content_id=MENU_FIXED_STORY&session_id=PRIVATE_CANARY',
    '?content_id=MENU_FIXED_STORY&age_band=4-5', '?content_id=MENU_FIXED_STORY&page=-1',
    '?content_id=MENU_FIXED_STORY&page=32', '?content_id=MENU_FIXED_STORY&format=raw',
    '?content_id=MENU_FIXED_STORY&content_id=PERSONAL_STORY', '?content_id=SECTION_GAME&page=1',
])
async def test_private_unknown_or_arbitrary_inputs_are_rejected(suffix):
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand', headers={'x-stand-token': TOKEN}) as client:
            result = await client.get(PATH + suffix)
            assert result.status_code == 422 and result.headers['cache-control'] == 'no-store'
            assert 'PRIVATE_CANARY' not in result.text
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
async def test_cold_or_different_page_is_404_and_static_section_has_only_its_literal():
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    app = api.state.stand.application
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand', headers={'x-stand-token': TOKEN}) as client:
            assert (await client.get(PATH + QUERY)).status_code == 404
            cache, _, _ = seed(app)
            assert (await client.get(PATH + QUERY.replace('page=0', 'page=1'))).status_code == 404
            assert (await client.get(PATH + QUERY.replace('3-5', '5-7'))).status_code == 404
            from app.foundation.scene_menus import SECTION_TEXTS
            text = SECTION_TEXTS['SECTION_FIXED_STORY']
            key = cache.section_key(app, 'SECTION_FIXED_STORY', text)
            assert cache.put(key, AudioChunk((.1, .2), 48000, 0))
            before = snapshot(cache)
            result = await client.get(PATH + '?content_id=SECTION_FIXED_STORY')
            assert result.status_code == 200 and result.json()['text'] == text
            assert snapshot(cache) == before
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['entry', 'generation', 'cache', 'application'])
async def test_encoding_is_offloop_and_replaced_cache_cannot_return_old_pcm(monkeypatch, change):
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    app = api.state.stand.application
    cache, key, _ = seed(app)
    entered, release = threading.Event(), threading.Event()
    unpack = struct.iter_unpack
    def blocked(*args):
        entered.set(); assert release.wait(3)
        return unpack(*args)
    monkeypatch.setattr(struct, 'iter_unpack', blocked)
    pending = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand', headers={'x-stand-token': TOKEN}) as client:
            pending = asyncio.create_task(client.get(PATH + QUERY))
            assert await asyncio.to_thread(entered.wait, 2)
            if change == 'entry': cache._entries[key] = (48000, struct.pack('<f', .3))
            elif change == 'generation': cache._generation += 1
            elif change == 'cache': enable_public_menu_audio_cache(app)
            else: api.state.stand.application = object()
            release.set()
            assert (await pending).status_code == 404
    finally:
        release.set()
        if pending: await asyncio.gather(pending, return_exceptions=True)
        api.state.stand.application = app
        await api.state.stand.aclose()


@pytest.mark.asyncio
async def test_actual_validated_native_menu_records_public_export_index(tmp_path, monkeypatch):
    from test_fixed_story_menu_stream_receipt import prepared, start
    from test_owned_menu_native_stream import close
    h, native, cache, sink, page, reads = prepared(tmp_path, monkeypatch)
    native.release.set()
    try:
        assert await start(h, page)
        await asyncio.wait_for(sink.finished.wait(), 1)
        before = snapshot(cache)
        reads.clear()
        value = await h.app._export_public_menu_audio('MENU_FIXED_STORY', '3-5', 0, 'metadata')
        assert value['text'] == page.spoken_text and value['samples'] == 4
        assert value['pcm_sha256'] == hashlib.sha256(struct.pack('<4f', .1, .2, .3, .4)).hexdigest()
        assert not reads and snapshot(cache) == before
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize('stored_band,public_band', [('4-5', '3-5'), ('6-7', '5-7')])
async def test_existing_internal_age_aliases_use_canonical_public_export_band(stored_band, public_band):
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    app = api.state.stand.application
    try:
        cache, _, _ = seed(app)
        saved_page, text = app._public_menu_export_pages[2]['3-5', 0]
        app.canonical_runtime.sessions['PRIVATE_VISITOR_CANARY'].age_band = stored_band
        key = cache.key(app, saved_page, text)
        app._remember_public_menu_audio(cache, key, saved_page, text, 'PRIVATE_VISITOR_CANARY')
        value = await app._export_public_menu_audio('MENU_FIXED_STORY', public_band, 0, 'metadata')
        assert value['age_band'] == public_band and value['text'] == text
    finally:
        await api.state.stand.aclose()
