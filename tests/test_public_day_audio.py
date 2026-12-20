"""Synthetic public prompt preparation at the canonical speech and button boundaries."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.foundation import canonical_services as services
from app.foundation.canonical_services import SCHEDULE_GUEST_DAY_TEXT, SCHEDULE_GUEST_TEXT, SCHEDULE_MISSING_TEXT
from app.foundation.menu_capabilities import day_menu_items
from app.foundation.public_menu_audio import warm_public_day_audio, warm_public_section_audio
from app.foundation.scene_menus import STORY_TOPIC_PROMPT, STORY_TOPIC_CLARIFY_PROMPT
from test_public_menu_audio import setup

pytestmark = pytest.mark.asyncio


def idle(h, voice):
    voice.native_worker_snapshot = lambda: {'active_jobs': 0, 'queued_jobs': 0}
    return h.app.canonical_runtime.sessions.pop(h.sid)


def visit(h, state):
    h.app.canonical_runtime.sessions[h.sid] = state
    state.mode = 'schedule_weather'
    runtime = h.app.canonical_runtime
    runtime.day_menu_items = lambda sid: day_menu_items(h.app, sid)
    state.scene_menu_descriptor = runtime._menu_page(state).as_dict()
    state.scene_menu_phase = 'ready'


def midnight(monkeypatch):
    monkeypatch.setenv('MISHKA_TIMEZONE', 'Europe/Moscow')
    clock = [datetime(2026, 12, 31, 23, 59, 59, tzinfo=ZoneInfo('Europe/Moscow'))]
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)
    monkeypatch.setattr(services, 'datetime', Clock)
    return clock


async def test_first_public_buttons_do_not_wait_for_voice_or_share_playback_authority():
    h, voice, cache, _ = setup()
    try:
        state = idle(h, voice)
        def forbidden(*args, **kwargs):
            raise AssertionError('warming must not access a profile or play')
        old = h.app._canonical_profiles
        h.app._canonical_profiles = SimpleNamespace(get=forbidden)
        h.app.audio.play_pcm_owned = forbidden
        await warm_public_day_audio(h.app)
        assert not h.app.canonical_runtime.sessions and not h.app._active_audio
        assert voice.tts_calls == voice.voice_calls == cache.snapshot()['entries'] == 3
        await warm_public_day_audio(h.app)
        assert voice.tts_calls == 3
        h.app._canonical_profiles = old
        h.app.audio.play_pcm_owned = lambda handle, audio: h.played.append(handle)
        visit(h, state)
        for button, content in [(1, 'TYPED_SCHEDULE'), (2, 'TYPED_DATE')]:
            result = await h.button(button)
            assert h.played[-1].response_id == content
            assert h.played[-1].session_id == h.sid and '_fact_audio_key' not in repr(result)
            await h.complete()
            await h.release(button)
        assert voice.tts_calls == 3 and cache.hits == 2
        assert h.played[0].playback_id != h.played[1].playback_id
    finally:
        h.app._canonical_profiles = {}
        await h.close()


@pytest.mark.parametrize('public,text,hit', [
    (True, SCHEDULE_GUEST_DAY_TEXT, True), (True, SCHEDULE_GUEST_TEXT, True),
    (True, SCHEDULE_MISSING_TEXT, False), (False, SCHEDULE_GUEST_DAY_TEXT, False),
    (False, 'Служебный пример расписания.', False)])
async def test_reader_hint_identity_and_private_fact_are_not_interchangeable(public, text, hit):
    h, voice, cache, _ = setup()
    try:
        state = idle(h, voice)
        await warm_public_day_audio(h.app)
        visit(h, state)
        effect = {'content_id': 'TYPED_SCHEDULE', '_schedule_public': public}
        audio = await h.app._render_typed_audio(h.sid, text, effect, 34, lambda: True)
        assert audio and audio.token == 34
        # Rehydrate a hit for this visit. A fresh synthetic render has no
        # binding until the playback handle is acquired.
        assert audio.session_id == (h.sid if hit else None)
        assert cache.snapshot()['entries'] == 3 and cache.hits == int(hit)
        assert voice.tts_calls == (3 if hit else 4)
        assert ('_fact_audio_key' in effect) is hit
        if hit:
            effect['_schedule_public'] = False
            with pytest.raises(ValueError, match='day_audio_stale'):
                h.app._play_typed_audio(h.sid, audio, effect, 34, journal_text=text)
            assert not h.played
    finally:
        await h.close()


@pytest.mark.parametrize('boundary', ['validation', 'dispatch', 'deny', 'other_zone', 'change_voice'])
async def test_date_rechecked_at_validation_and_dispatch(monkeypatch, boundary):
    clock = midnight(monkeypatch)
    h, voice, cache, _ = setup()
    try:
        state = idle(h, voice)
        await warm_public_day_audio(h.app)
        visit(h, state)
        text = services.TypedInfoRenderer(None, None, None)._date_text()
        assert text.startswith('Сегодня тридцать первое декабря')
        calls = []
        async def validate(value):
            calls.append(value)
            if boundary == 'validation':
                clock[0] += timedelta(seconds=2)
            return SimpleNamespace(allowed=boundary != 'deny')
        h.app.bounded_s2s.response_validator.validate = validate
        if boundary == 'other_zone':
            text = services.TypedInfoRenderer(None, {'timezone': 'Asia/Tokyo'}, None)._date_text()
            assert text.startswith('Сегодня первое января')
        effect = {'content_id': 'TYPED_DATE', 'playback_lease': 'synthetic'}
        audio = await h.app._render_typed_audio(h.sid, text, effect, 13, lambda: True)
        assert calls == [h.app.bounded_s2s.normalizer.normalize(text)]
        if boundary in {'validation', 'deny'}:
            assert audio is None and not cache.hits
        elif boundary == 'other_zone':
            assert audio and voice.tts_calls == 4 and cache.snapshot()['entries'] == 3
            assert not cache.hits and '_fact_audio_key' not in effect
        else:
            assert audio and voice.tts_calls == 3 and cache.hits == 1
            if boundary == 'change_voice':
                voice.model_sha256 = 'b' * 64
            else:
                clock[0] += timedelta(seconds=2)
            with pytest.raises(ValueError, match='day_audio_stale'):
                h.app._play_typed_audio(h.sid, audio, effect, 13, journal_text=text)
            assert '_fact_audio_key' not in effect and not h.played and not h.app._active_audio
        if boundary in {'dispatch', 'validation'}:
            h.app.canonical_runtime.sessions.clear()
            await warm_public_day_audio(h.app)
            assert voice.tts_calls == 4  # both guest instructions retained
            assert services.TypedInfoRenderer(None, None, None)._date_text().startswith('Сегодня первое января')
    finally:
        await h.close()


async def test_visit_interrupts_background_work_and_forbids_late_entries():
    h, voice, cache, _ = setup()
    voice.release, voice.resist = asyncio.Event(), True
    try:
        state = idle(h, voice)
        pending = asyncio.create_task(warm_public_day_audio(h.app))
        await asyncio.wait_for(voice.entered.wait(), 2)
        await warm_public_day_audio(h.app)
        assert len(h.app._owned_text_jobs) == 1
        visit(h, state)
        voice.release.set()
        await pending
        assert voice.tts_calls == 1 and cache.snapshot()['entries'] == 0
        assert not h.played and not h.app._active_audio
    finally:
        voice.release.set()
        await h.close()


async def test_story_question_requires_exact_live_lease_and_no_free_text_exports():
    h, voice, cache, _ = setup()
    try:
        assert (await warm_public_section_audio(h.app))['ok']
        calls = voice.tts_calls
        state = h.state
        state.mode, state.substate = 'personal_story_theme', 'individual_story_topic'
        state.active_audio_id, state.playback_lease = 'PERSONAL_STORY_TOPIC', 'now'
        effect = {'content_id': state.active_audio_id, 'playback_lease': 'now'}
        async def ask(text=STORY_TOPIC_PROMPT):
            return await h.app._render_typed_audio(h.sid, text, effect, 6, lambda: True)
        audio = await ask()
        assert audio and audio.session_id == h.sid and audio.token == 6 and cache.hits == 1
        assert voice.tts_calls == calls
        assert not await ask('Кораблик.')
        assert await ask(STORY_TOPIC_CLARIFY_PROMPT)
        assert voice.tts_calls == calls + 1 and cache.hits == 1
        assert cache.snapshot()['entries'] == calls
        async def stale(text):
            state.playback_lease = 'other'
            return SimpleNamespace(allowed=True)
        h.app.bounded_s2s.response_validator.validate_trusted = stale
        assert not await ask() and not await ask() and cache.hits == 1
        with pytest.raises(ValueError):
            await h.app._export_public_menu_audio('PERSONAL_STORY_TOPIC', '3-5', 0, 'metadata')
    finally:
        await h.close()
