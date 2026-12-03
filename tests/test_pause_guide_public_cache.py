import asyncio
from types import SimpleNamespace

import pytest

from app.foundation.clinic_content import STORY_PAUSE_GUIDE
from app.foundation.public_menu_audio import warm_public_section_audio
from app.foundation.scene_menus import SECTION_PCM_MODES
from test_public_menu_audio import setup
from test_public_menu_audio import Voice


def pause(h):
    h.state.mode = 'story_pause_announcement'
    h.state.active_audio_id = 'PHRASE_062'
    h.state.playback_lease = 'pause-owned'
    return {'content_id': 'PHRASE_062', 'playback_lease': 'pause-owned'}


@pytest.mark.asyncio
async def test_warmed_guide_uses_final_pcm_while_story_voice_is_busy_and_revalidates():
    h, voice, cache, _ = setup()
    try:
        assert (await warm_public_section_audio(h.app))['ok']
        calls = voice.tts_calls
        async def busy(*args, **kwargs):
            raise AssertionError('pause guide must not wait behind story synthesis')
        voice.synthesize = busy
        seen = []
        async def validate(text, **kwargs):
            seen.append(text)
            return SimpleNamespace(allowed=True)
        h.app.bounded_s2s.response_validator.validate_trusted = validate
        audio = await h.app._render_typed_audio(h.sid, STORY_PAUSE_GUIDE, pause(h), 93, lambda: True)
        assert audio is not None and audio.token == 93 and audio.session_id == h.sid
        assert audio.samples == (.5, .75) and voice.tts_calls == calls
        assert seen == [STORY_PAUSE_GUIDE] and cache.snapshot()['hits'] >= 1
        assert 'PHRASE_062' not in SECTION_PCM_MODES
        with pytest.raises(ValueError):
            await h.app._export_public_menu_audio('PHRASE_062', '3-5', 0, 'metadata')
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['text', 'mode', 'lease', 'safety', 'voice', 'validation'])
async def test_cached_guide_keeps_literal_owner_voice_and_safety_fences(change):
    h, voice, cache, _ = setup()
    try:
        assert (await warm_public_section_audio(h.app))['ok']
        effect = pause(h)
        text = STORY_PAUSE_GUIDE
        async def forbidden(*args, **kwargs):
            raise AssertionError('no inference in this cache fence test')
        voice.synthesize = forbidden
        if change == 'text': text += ' Частная запись.'
        elif change == 'mode': h.state.mode = 'root_menu'
        elif change == 'lease': effect['playback_lease'] = 'stale'
        elif change == 'safety': h.state.safety_severity = 'concern'
        elif change == 'voice': voice.model_sha256 = 'f' * 64
        else:
            async def deny(*args, **kwargs): return SimpleNamespace(allowed=False)
            h.app.bounded_s2s.response_validator.validate_trusted = deny
        assert await h.app._render_typed_audio(h.sid, text, effect, 0, lambda: True) is None
        assert not h.played
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_cached_guide_cannot_return_after_owner_revoked_during_validation():
    h, voice, cache, _ = setup()
    entered, release = asyncio.Event(), asyncio.Event()
    try:
        assert (await warm_public_section_audio(h.app))['ok']
        effect = pause(h)
        async def held(*args, **kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(allowed=True)
        h.app.bounded_s2s.response_validator.validate_trusted = held
        pending = asyncio.create_task(h.app._render_typed_audio(h.sid, STORY_PAUSE_GUIDE, effect, 0, lambda: True))
        await asyncio.wait_for(entered.wait(), 1)
        h.state.playback_lease = 'replacement'
        release.set()
        assert await asyncio.wait_for(pending, 1) is None
        assert not h.played
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_provider_replacement_during_validation_cannot_cache_old_voice_under_new_key():
    h, old, cache, _ = setup()
    entered, release = asyncio.Event(), asyncio.Event()
    try:
        assert (await warm_public_section_audio(h.app))['ok']
        old_calls = old.tts_calls
        effect = pause(h)
        async def held(*args, **kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(allowed=True)
        h.app.bounded_s2s.response_validator.validate_trusted = held
        pending = asyncio.create_task(h.app._render_typed_audio(h.sid, STORY_PAUSE_GUIDE, effect, 0, lambda: True))
        await asyncio.wait_for(entered.wait(), 1)
        new = Voice()
        new.model_sha256 = 'f' * 64
        h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = new
        release.set()
        assert await asyncio.wait_for(pending, 1) is not None
        assert old.tts_calls == old_calls and new.tts_calls == new.voice_calls == 1
        assert await h.app._render_typed_audio(h.sid, STORY_PAUSE_GUIDE, effect, 1, lambda: True) is not None
        assert new.tts_calls == new.voice_calls == 1
    finally:
        release.set()
        await h.close()
