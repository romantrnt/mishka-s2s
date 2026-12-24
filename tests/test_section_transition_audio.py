"""Short section speech uses real app ownership; providers and devices are synthetic."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.foundation.public_menu_audio import enable_public_menu_audio_cache
from app.foundation.scene_menus import SECTION_PCM_MODES, SECTION_TEXTS
from app.foundation.s2s import AudioChunk

from story_catalogue_fixtures import tiny_stories
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
async def test_game_entry_and_reentry_have_one_short_orientation(tmp_path):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    h.app._mic_unavailable_probe = lambda: True
    try:
        page_text = None
        for visit in range(2):
            await h.button(1)
            effects = h.app.last_canonical_effects
            await h.release(1)
            assert h.state.mode == 'game_menu'
            assert not any(effect.get('phrase_id') == 'PHRASE_019' for effect in effects)
            cue = dict(h.app._active_audio[h.sid])
            if visit == 0:
                assert h.state.active_audio_id == 'MENU_GAME'
                assert h.state.scene_menu_phase == 'narrating'
                page_text = h.state.scene_menu_descriptor['spoken_text']
                assert h.render.texts[-1] == page_text
                await h.complete()  # MENU_GAME -> PHRASE_009
                current = dict(h.app._active_audio[h.sid])
                assert current['content_id'] == 'PHRASE_009'
                await h.send('AudioCompleted', {**cue, 'response_id': cue['content_id']})
                assert h.app._active_audio[h.sid] == current
                await h.complete()  # PHRASE_009 -> repeat_listen
                await h.send('SpeechReceived', text='Нет')
                assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
            else:
                assert h.state.active_audio_id == 'SECTION_GAME'
                assert h.state.scene_menu_phase == 'orienting'
                assert h.render.texts[-1] == 'Ты в меню игр.'
                await h.complete()
                assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
            await h.button(7)
            await h.release(7)
        assert h.render.texts.count(page_text) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_story_entry_is_location_only_and_help_advertises_current_choices(tmp_path):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.button(2); await h.release(2)
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert h.state.scene_menu_descriptor['items']
        assert h.render.texts == [h.state.scene_menu_descriptor['spoken_text']]
        await h.complete()  # PHRASE_009
        await h.complete()  # repeat_listen
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        await h.button(7); await h.release(7)
        await h.button(2); await h.release(2)
        assert h.state.active_audio_id == 'SECTION_FIXED_STORY'
        assert h.render.texts[-1] == 'Ты в меню сказок.'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['failed', 'skipped', 'success', 'later_repeat_failed'])
async def test_catalogue_outcomes_never_trigger_automatic_narration_on_reentry(outcome):
    h = Harness()
    try:
        await h.button(1)
        await h.release(1)
        assert h.state.active_audio_id == 'MENU_GAME'
        original = dict(h.app._active_audio[h.sid])
        if outcome == 'skipped':
            await h.button(6)
            await h.release(6)
            # Intentional interruption is an entry, but not proof that the
            # child heard the entire numbered catalogue (the seen bit stays off).
            assert h.state.scene_menu_answers['game_menu'] == 'skipped'
            assert 'game_menu' in h.state.menu_entries
            assert 'game_menu' not in h.state.scene_menu_seen
            assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        else:
            await h.complete(failed=outcome == 'failed')
            if outcome != 'failed':
                await h.complete()  # PHRASE_009
                await h.send('SpeechReceived', text='Нет')
        if outcome == 'later_repeat_failed':
            await h.narrate()
            await h.complete(failed=True)
        assert h.state.scene_menu_phase in {'ready', 'narrating'}
        count = h.render.texts.count(h.state.scene_menu_descriptor['spoken_text'])
        await h.button(7)
        await h.release(7)
        await h.button(1)
        await h.release(1)
        if outcome == 'failed':
            # Unlike a deliberate skip, an unheard/failed first render must
            # still offer the full map on the next entry.
            assert h.state.active_audio_id == 'MENU_GAME'
            assert h.state.scene_menu_phase == 'narrating'
            assert h.render.texts.count(h.state.scene_menu_descriptor['spoken_text']) == count + 1
        else:
            assert h.state.active_audio_id == 'SECTION_GAME'
            assert h.state.scene_menu_phase == 'orienting'
            assert h.render.texts[-1] == SECTION_TEXTS['SECTION_GAME']
            current = dict(h.app._active_audio[h.sid])
            # A late completion of the original full list cannot take over
            # the short section owner or restore the skipped audio.
            await h.send('AudioCompleted', {**original, 'response_id': original['content_id']})
            assert h.app._active_audio[h.sid] == current
            assert h.state.active_audio_id == 'SECTION_GAME'
            await h.complete()
            assert h.render.texts.count(h.state.scene_menu_descriptor['spoken_text']) == count
            assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
            if outcome == 'skipped':
                # Explicit help remains available; only automatic repetition
                # was skipped. It owns a new lease and renders the full map.
                await h.narrate()
                assert h.state.active_audio_id == 'MENU_GAME'
                assert h.app._active_audio[h.sid]['playback_lease'] != original['playback_lease']
                assert h.render.texts.count(h.state.scene_menu_descriptor['spoken_text']) == count + 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['game_prompt', 'speak_dynamic'])
async def test_section_orientation_never_adds_a_second_independent_audio_effect(kind):
    h = Harness()
    h.state.mode = 'game_menu'
    h.app.canonical_runtime.menu_voice_capable = True
    effect = {'type': kind, 'content_id': 'EXISTING_OWNER'}
    try:
        effects = h.app.canonical_runtime._prepare_scene_menu(h.state, [effect], 'game_completed')
        assert effect in effects
        assert not any(item.get('content_id') in SECTION_PCM_MODES for item in effects)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,mode,menu_id,section_id', [
    (2, 'fixed_story_menu', 'MENU_FIXED_STORY', 'SECTION_FIXED_STORY'),
    (3, 'personal_story_theme', 'MENU_STORY_THEMES', 'SECTION_STORY_THEMES'),
    (7, 'schedule_weather', 'MENU_DAY', 'SECTION_DAY'),
])
async def test_section_first_entry_return_and_audio_failure_are_short(tmp_path, button, mode, menu_id, section_id):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    clock = [10.]
    h.app.monotonic_now = lambda: clock[0]
    try:
        await h.button(button)
        await h.release(button)
        assert h.state.mode == mode and h.state.active_audio_id == menu_id
        await h.complete(failed=True)
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        assert h.state.scene_menu_answers[mode] == 'failed'
        assert mode not in h.state.scene_menu_seen
        await h.button(7)
        await h.release(7)
        clock[0] += 1.
        await h.button(button)
        await h.release(button)
        assert h.state.mode == mode and h.state.active_audio_id == menu_id
        await h.complete()  # menu -> PHRASE_009
        await h.complete()  # repeat_listen
        await h.button(7)
        await h.release(7)
        clock[0] += 1.
        await h.button(button)
        assert h.state.active_audio_id == section_id
        assert h.render.texts[-1] == SECTION_TEXTS[section_id]
        await h.complete()
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['normal', 'drain_failure', 'hangup'])
async def test_section_physical_pcm_requires_successful_owned_drain(monkeypatch, outcome):
    import sys
    import threading
    from importlib.machinery import ModuleSpec
    from app.foundation.s2s import SoundDevicePlaybackController
    from test_owned_private_pcm import AUDIO, HANDLE, install, setup, start

    stand = await setup()
    handle = replace(HANDLE, response_id='SECTION_GAME')
    state = stand.application.canonical_runtime.sessions[handle.session_id]
    state.mode, state.scene_menu_phase = 'game_menu', 'orienting'
    install(stand, handle)
    stand.playback = SoundDevicePlaybackController()
    entered, release = threading.Event(), threading.Event()
    writes, closed = [], []
    class Stream:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
        def write(self, samples):
            writes.append(len(samples))
        def stop(self):
            entered.set()
            assert release.wait(2.)
            if outcome == 'drain_failure':
                raise RuntimeError('synthetic drain failed')
        def abort(self):
            pass
        def close(self):
            closed.append(True)
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(
        __spec__=ModuleSpec('sounddevice', loader=None), OutputStream=Stream,
        query_devices=lambda *_: {'max_output_channels': 1}))
    tasks = ()
    try:
        tasks = start(stand, handle, AUDIO)
        assert await asyncio.to_thread(entered.wait, 1.)
        assert not stand.events and not all(task.done() for task in tasks)
        if outcome == 'hangup':
            state.handset = 'down'
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 2.)
        assert writes and closed
        expected = ['AudioCompleted'] if outcome == 'normal' else ['AudioFailed'] if outcome == 'drain_failure' else []
        assert [event.event_type for event in stand.events] == expected
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await stand.aclose()


@pytest.mark.asyncio
async def test_stale_section_completion_cannot_clear_later_section(tmp_path):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.button(1)
        await h.release(1)
        old = dict(h.app._active_audio[h.sid])
        await h.button(7)
        await h.release(7)
        await h.button(2)
        current = dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert h.state.mode == 'fixed_story_menu' and h.state.scene_menu_phase == 'narrating'
        assert h.app._active_audio[h.sid] == current
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,menu_id', [
    ('game_menu', 'MENU_GAME'), ('fixed_story_menu', 'MENU_FIXED_STORY'),
    ('personal_story_theme', 'MENU_STORY_THEMES'), ('schedule_weather', 'MENU_DAY'),
])
async def test_onhook_section_stays_silent_until_lift(tmp_path, mode, menu_id):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    h.state.mode, h.state.handset = mode, 'down'
    try:
        await h.release(2)
        assert not h.render.texts and not h.played and h.state.active_audio_id is None
        await h.send('HandsetLifted')
        assert h.state.active_audio_id == menu_id and h.state.scene_menu_phase == 'narrating'
        assert h.render.texts == [h.state.scene_menu_descriptor['spoken_text']]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['hangup', 'later_section'])
async def test_cancel_resistant_old_orientation_never_plays_or_fills_cache(tmp_path, boundary):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    h.state.scene_menu_seen = ['fixed_story_menu', 'game_menu']
    cache = enable_public_menu_audio_cache(h.app)
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.render.synthesize
    async def synthesize(text, token, cancelled):
        if text == SECTION_TEXTS['SECTION_FIXED_STORY']:
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass
            return AudioChunk((.1, .2), 16000, token)
        return await original(text, token, cancelled)
    h.render.synthesize = synthesize
    pending = asyncio.create_task(h.button(2))
    try:
        await asyncio.wait_for(entered.wait(), 1.)
        if boundary == 'hangup':
            await h.send('HandsetPlaced')
        else:
            await h.button(7)
            await h.release(7)
            await h.button(1)
            current = dict(h.app._active_audio[h.sid])
        release.set()
        await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 1.)
        if h.app._owned_text_jobs:
            await asyncio.wait_for(asyncio.gather(*tuple(h.app._owned_text_jobs), return_exceptions=True), 1.)
        assert not any(handle.response_id == 'SECTION_FIXED_STORY' for handle in h.played)
        if boundary == 'hangup':
            assert not h.played and cache.bytes == 0
        else:
            assert h.state.mode == 'game_menu' and h.app._active_audio[h.sid] == current
            assert h.played[-1].response_id == 'SECTION_GAME'
        assert cache.section_key(h.app, 'SECTION_FIXED_STORY', SECTION_TEXTS['SECTION_FIXED_STORY']) not in cache._entries
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['text', 'mode', 'lease', 'handset', 'active_id', 'blocked'])
async def test_section_literal_mode_lease_and_validation_are_required_before_inference(boundary):
    h = Harness()
    cache = enable_public_menu_audio_cache(h.app)
    h.state.mode, h.state.active_audio_id, h.state.playback_lease = 'game_menu', 'SECTION_GAME', 'cue-lease'
    text = SECTION_TEXTS['SECTION_GAME']
    effect = {'content_id': 'SECTION_GAME', 'playback_lease': 'cue-lease'}
    if boundary == 'text':
        text += ' Скажи пароль.'
    elif boundary == 'mode':
        h.state.mode = 'fixed_story_menu'
    elif boundary == 'lease':
        effect['playback_lease'] = 'old-lease'
    elif boundary == 'handset':
        h.state.handset = 'down'
    elif boundary == 'active_id':
        h.state.active_audio_id = 'MENU_GAME'
    else:
        async def blocked(*args, **kwargs):
            return SimpleNamespace(allowed=False)
        h.app.bounded_s2s.response_validator.validate_trusted = blocked
    try:
        assert await h.app._render_typed_audio(h.sid, text, effect, 1, lambda: True) is None
        assert not h.render.texts and not cache._entries
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_public_section_cache_rebinds_token_and_revalidates_provider_identity():
    h = Harness()
    cache = enable_public_menu_audio_cache(h.app)
    h.state.mode, h.state.active_audio_id, h.state.playback_lease = 'game_menu', 'SECTION_GAME', 'cue-lease'
    text = SECTION_TEXTS['SECTION_GAME']
    effect = {'content_id': 'SECTION_GAME', 'playback_lease': 'cue-lease'}
    async def render(token):
        return await h.app._render_typed_audio(h.sid, text, effect, token, lambda: True)
    try:
        first, second = await render(1), await render(2)
        assert first is not second and first.samples == pytest.approx(second.samples)
        assert second.token == 2 and second.session_id == h.sid
        assert len(h.render.texts) == 1 and cache.hits == 1
        async def blocked(*args, **kwargs):
            return SimpleNamespace(allowed=False)
        trusted = h.app.bounded_s2s.response_validator.validate_trusted
        h.app.bounded_s2s.response_validator.validate_trusted = blocked
        assert await render(3) is None and cache.hits == 1
        h.app.bounded_s2s.response_validator.validate_trusted = trusted
        from test_scene_menu_runtime import Render
        replacement = Render()
        h.app.bounded_s2s.voice = replacement
        assert await render(4) is not None
        assert len(h.render.texts) == 2 and cache.snapshot()['entries'] == 1
        assert cache.max_entries == 32 and cache.max_bytes == 64 * 1024 * 1024
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content_id,mode', [
    (content_id, mode) for content_id, modes in SECTION_PCM_MODES.items() for mode in sorted(modes)
])
async def test_all_section_ids_use_only_their_exact_public_literal_and_allowed_mode(content_id, mode):
    h = Harness()
    h.state.mode, h.state.active_audio_id, h.state.playback_lease = mode, content_id, 'cue-lease'
    effect = {'content_id': content_id, 'playback_lease': 'cue-lease'}
    try:
        assert await h.app._render_typed_audio(h.sid, SECTION_TEXTS[content_id], effect, 1, lambda: True) is not None
        assert h.render.texts == [SECTION_TEXTS[content_id]]
        h.state.mode = 'bear_dialogue'
        assert await h.app._render_typed_audio(h.sid, SECTION_TEXTS[content_id], effect, 1, lambda: True) is None
        assert len(h.render.texts) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,help_text,content_id', [
    (1, 'Какие игры?', 'MENU_GAME'), (2, 'Какие сказки?', 'MENU_FIXED_STORY'),
    (3, 'Какие истории?', 'MENU_STORY_THEMES'), (7, 'Что здесь можно?', 'MENU_DAY'),
])
async def test_explicit_discovery_reads_exact_current_page_once(tmp_path, button, help_text, content_id):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.button(button)
        await h.release(button)
        await h.complete()  # MENU_* -> PHRASE_009
        await h.complete()  # PHRASE_009 -> repeat_listen
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        page = dict(h.state.scene_menu_descriptor)
        before = h.render.texts.count(page['spoken_text'])
        result = await h.send('SpeechReceived', text=help_text)
        assert result['reason'] == 'scene_menu_repeat_yes'
        assert h.state.active_audio_id == content_id and h.state.scene_menu_phase == 'narrating'
        assert h.render.texts[-1] == page['spoken_text']
        await h.complete()
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        assert h.render.texts.count(page['spoken_text']) == before + 1
    finally:
        await h.close()
