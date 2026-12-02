"""Real catalogue hashes at admission, cheap invalidation during native PCM."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import wave

import pytest

from app.foundation.canonical_contract import FixedStoryManifest
from app.foundation.domain import SessionRecord
from test_owned_menu_native_stream import close, setup


def catalogue(tmp_path):
    records = {}
    for index, title in enumerate(('Лес', 'Облако', 'Ручей', 'Звезда', 'Луна')):
        audio, text = tmp_path / f'{index}.wav', tmp_path / f'{index}.txt'
        with wave.open(str(audio), 'wb') as target:
            target.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            target.writeframes(b'\x00\x00' * 320)
        text.write_text('Безопасная сказка.', encoding='utf-8')
        records[f'story_{index}'] = dict(display_title=title, availability='available',
            rights_status='operator_approved', eligible_age_bands=['3-5'],
            audio_file=audio.name, audio_sha256=hashlib.sha256(audio.read_bytes()).hexdigest(),
            exact_text_file=text.name, text_sha256=hashlib.sha256(text.read_bytes()).hexdigest())
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps({'stories': records}), encoding='utf-8')
    return FixedStoryManifest(path, tmp_path)


def prepared(tmp_path, monkeypatch):
    h, native, cache, sink = setup()
    h.app.sessions.save(SessionRecord(h.sid, 'synthetic-menu', 'synthetic-menu'))
    h.app.canonical_runtime.stories = catalogue(tmp_path)
    h.state.mode = h.state.scene_menu_active = 'fixed_story_menu'
    h.state.scene_menu_phase = 'narrating'
    h.state.active_audio_id = 'MENU_FIXED_STORY'
    h.state.playback_lease = 'verified-menu'
    page = h.app.canonical_runtime._menu_page(h.state)
    h.state.scene_menu_descriptor = page.as_dict()
    reads = []
    original = Path.read_bytes
    def read(path):
        if path.parent == tmp_path:
            reads.append(path.name)
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', read)
    original_stream = native.synthesize_audio_stream
    def stream(text, token, cancelled, **kwargs):
        native.owner_cancelled = cancelled
        return original_stream(text, token, cancelled, **kwargs)
    monkeypatch.setattr(native, 'synthesize_audio_stream', stream)
    return h, native, cache, sink, page, reads


async def start(h, page):
    token = h.app.sessions.get(h.sid).cancellation_token
    return await h.app._stream_menu_audio(h.sid, page.spoken_text,
        {'content_id': 'MENU_FIXED_STORY', 'playback_lease': h.state.playback_lease},
        token, lambda: h.state.mode == 'fixed_story_menu' and h.state.handset == 'up')


@pytest.mark.asyncio
async def test_fixed_story_cold_stream_hot_callbacks_and_cache_hit_have_bounded_full_reads(tmp_path, monkeypatch):
    h, native, cache, sink, page, reads = prepared(tmp_path, monkeypatch)
    native.chunks = 40
    try:
        assert await start(h, page)
        await asyncio.wait_for(sink.first.wait(), 1)
        admitted = len(reads)
        for _ in range(100):
            assert not native.owner_cancelled()
        assert len(reads) == admitted
        assert admitted == 10  # All five complete WAVs and exact texts verified once.
        native.release.set()
        await asyncio.wait_for(sink.finished.wait(), 1)
        assert len(sink.frames) == 40 and not sink.errors
        assert len(reads) == admitted and cache.snapshot()['entries'] == 1
        assert await start(h, page)
        assert len(reads) == admitted + 10  # A cache hit is a fresh strict admission.
        assert len(sink.tasks) == 1 and h.played[-1].response_id == 'MENU_FIXED_STORY'
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['audio', 'text', 'delete', 'rights', 'title', 'manifest',
    'file_mode', 'symlink', 'replace_manifest', 'age', 'handset', 'page', 'descriptor', 'generation'])
async def test_changed_catalogue_or_page_revokes_old_stream_once_before_more_pcm(tmp_path, monkeypatch, change):
    h, native, cache, sink, page, reads = prepared(tmp_path, monkeypatch)
    try:
        assert await start(h, page)
        await asyncio.wait_for(sink.first.wait(), 1)
        old_playback = sink.frames[0][0].playback_id
        old_producer = next(iter(h.app._owned_text_jobs))
        cache_writers = []
        put = cache.put
        def capture_put(*args):
            cache_writers.append(asyncio.current_task())
            return put(*args)
        monkeypatch.setattr(cache, 'put', capture_put)
        admitted = len(reads)
        stories = h.app.canonical_runtime.stories
        audio = tmp_path / '0.wav'
        if change in {'audio', 'text'}:
            path = audio if change == 'audio' else tmp_path / '0.txt'
            stat = path.stat()
            with path.open('r+b') as target:
                target.seek(-1, 2)
                target.write(b'X')
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        elif change == 'delete': audio.unlink()
        elif change == 'rights': stories.stories['story_0']['rights_status'] = 'unlicensed'
        elif change == 'title': stories.stories['story_0']['display_title'] = 'Другой лес'
        elif change == 'manifest': stories.path.write_text('{}', encoding='utf-8')
        elif change == 'file_mode': audio.chmod(0o600 if audio.stat().st_mode & 0o077 else 0o644)
        elif change == 'symlink':
            audio.rename(tmp_path / 'replacement.wav')
            audio.symlink_to(tmp_path / 'replacement.wav')
        elif change == 'replace_manifest': h.app.canonical_runtime.stories = FixedStoryManifest(stories.path, stories.root)
        elif change == 'age': h.state.age_band = '5-7'
        elif change == 'handset': h.state.handset = 'down'
        elif change == 'page': h.state.scene_menu_pages['fixed_story_menu'] = 1
        elif change == 'descriptor': h.state.scene_menu_descriptor['items'][0]['title'] = 'Другая луна'
        elif change == 'generation': h.state.scene_menu_generation += 1
        assert native.owner_cancelled()
        after_recheck = len(reads)
        assert after_recheck <= admitted + 10
        for _ in range(20): assert native.owner_cancelled()
        assert len(reads) == after_recheck  # Revocation cannot repeatedly rehash/reactivate.
        native.release.set()
        await asyncio.wait_for(sink.finished.wait(), 1)
        assert sum(handle.playback_id == old_playback for handle, _ in sink.frames) == 1
        assert old_producer not in cache_writers
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
async def test_cached_menu_and_actual_story_selection_still_reject_same_size_tamper(tmp_path, monkeypatch):
    h, native, cache, sink, page, reads = prepared(tmp_path, monkeypatch)
    native.release.set()
    try:
        assert await start(h, page)
        await asyncio.wait_for(sink.finished.wait(), 1)
        assert cache.snapshot()['entries'] == 1
        path = tmp_path / '0.wav'
        with path.open('r+b') as target:
            target.seek(-1, 2); target.write(b'X')
        assert not await start(h, page)
        assert not h.played and len(sink.tasks) == 1
        # Selection uses the untouched canonical full-hash gate, not our receipt.
        h.state.scene_menu_phase = 'ready'
        result = await h.button(1)
        assert h.state.mode != 'fixed_story_playing' and h.state.active_story_id is None
        assert not any(effect.get('type') == 'play_fixed_story' for effect in result.get('effects', ()))
    finally:
        await close(h, native, sink)
