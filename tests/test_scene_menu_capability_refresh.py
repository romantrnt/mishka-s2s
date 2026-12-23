"""Changed verified numbered maps require a new spoken owner, not a stale tap."""
import asyncio

import pytest

from test_scene_menu_runtime import Harness
from test_fixed_story_menu_stream_receipt import catalogue
from app.foundation.schedule_weather import ProductionScheduleWeatherService, YandexWeatherProvider


def remove_first_story(h):
    before = h.state.scene_menu_descriptor['items'][0]['id']
    h.app.canonical_runtime.stories.stories[before]['availability'] = 'unavailable'
    after = h.app.canonical_runtime._menu_page(h.state).items[0].id
    assert after != before
    return after


async def story_page(h, tmp_path):
    h.app.canonical_runtime.stories = catalogue(tmp_path)
    await h.button(2)
    await h.release(2)
    assert h.state.mode == 'fixed_story_menu'
    assert h.state.scene_menu_descriptor['items'][0]['id'] == 'story_0'


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['complete', 'skip', 'failed', 'unwired', 'onhook'])
async def test_changed_spoken_slot_requires_new_narration_not_second_fresh_press(outcome, tmp_path):
    h = Harness('3-5')
    try:
        # Keep the actual silent panel start and handset route, without a
        # fabricated catalogue descriptor or simulated replacement lease.
        if outcome == 'onhook':
            h.state.handset = 'down'
            owner = h.state
            started = await h.app.session_action(h.sid, 'start', ownership_guard=lambda: h.state is owner)
            assert started['reason'] == 'panel_silent_session_started'
            assert h.state.interaction_route == 'panel' and h.state.silent_mode
        await story_page(h, tmp_path)
        count = len(h.render.texts)
        expected = remove_first_story(h)
        if outcome == 'unwired':
            h.app.audio.private_pcm_supported = False
        pressed = await h.button(1)
        await h.release(1)
        assert not any(e.get('type') == 'play_fixed_story' for e in pressed['outputs'])
        assert h.state.scene_menu_refresh_required
        assert h.state.scene_menu_descriptor['items'][0]['id'] == expected
        if outcome in {'unwired', 'onhook'}:
            assert len(h.render.texts) == count
        else:
            assert len(h.render.texts) == count + 1
            assert 'Облако' in h.render.texts[-1] and 'Один — Лес.' not in h.render.texts[-1]
            if outcome in {'complete', 'failed'}:
                await h.complete(failed=outcome == 'failed')

        if outcome != 'complete':
            await h.button(1)
            await h.release(1)
            assert h.state.mode == 'fixed_story_menu'
            assert h.state.scene_menu_refresh_required
            # Failed/unwired listing must allow a real subsequent retry; the
            # confirmed new mapping then permits a fresh selection.
            if outcome == 'unwired':
                h.app.audio.private_pcm_supported = True
                await h.button(1)
                await h.release(1)
            elif outcome == 'onhook':
                lifted = await h.send('HandsetLifted')
                assert lifted['reason'] == 'panel_handset_lifted'
                assert h.state.active_audio_id == 'WELCOME_RING'
                await h.complete()
            assert h.state.scene_menu_phase == 'narrating'
            assert h.state.active_audio_id == 'MENU_FIXED_STORY'
            await h.complete()

        assert not h.state.scene_menu_refresh_required
        await h.button(1)
        await h.release(1)
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == expected
        assert not h.state.identity_capabilities
        assert not h.app._canonical_profiles
        assert not h.app._canonical_schedule_refs.get(h.sid)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_change_during_pending_narration_revokes_old_render_and_completion(tmp_path):
    h = Harness('3-5')
    pending = None
    gate = asyncio.Event()
    try:
        h.app.canonical_runtime.stories = catalogue(tmp_path)
        h.render.entered.clear()
        h.render.block = gate
        pending = asyncio.create_task(h.button(2))  # initial full verified listing
        await asyncio.wait_for(h.render.entered.wait(), 2)
        assert h.state.mode == 'fixed_story_menu'
        before = h.state.playback_lease
        expected = remove_first_story(h)
        h.render.block = None
        await h.release(2)
        assert h.state.scene_menu_phase == 'narrating'
        assert h.state.scene_menu_refresh_required
        assert h.state.scene_menu_descriptor['items'][0]['id'] == expected
        current = dict(h.app._active_audio[h.sid])
        assert current['playback_lease'] != before
        gate.set()
        await pending
        assert h.app._active_audio[h.sid] == current
        assert 'Облако' in h.render.texts[-1] and 'Один — Лес.' not in h.render.texts[-1]
        await h.complete()
        assert not h.state.scene_menu_refresh_required
        assert h.state.scene_menu_phase in {'ready', 'repeat_prompt'}
    finally:
        gate.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 3)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button', [5, 7])
async def test_refresh_failure_keeps_help_and_back_available(button, tmp_path):
    h = Harness('3-5')
    try:
        await story_page(h, tmp_path)
        remove_first_story(h)
        await h.button(1)
        await h.release(1)
        await h.complete(failed=True)
        assert h.state.scene_menu_refresh_required
        await h.button(7)
        await h.release(7)
        assert h.state.mode == 'root_menu'
        if button == 5:
            await h.button(5)
        assert h.state.mode == ('wellbeing_check' if button == 5 else 'root_menu')
        assert not h.state.scene_menu_refresh_required
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_day_weather_outage_does_not_change_the_fixed_numbered_map():
    h = Harness('3-5')
    service = ProductionScheduleWeatherService(YandexWeatherProvider('synthetic',55.,37.))
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError('menu must not query weather provider')
    service.weather_provider.current = forbidden
    h.app.schedule_weather = service
    try:
        await h.button(7)
        await h.release(7)
        page = h.state.scene_menu_descriptor
        assert [(item['slot'], item['id']) for item in page['items']] == [(1,'schedule'),(2,'date'),(3,'weather')]
        assert page['buttons'] == [1,2,3,7]
        service.weather_provider = None
        await h.button(3)
        await h.release(3)
        assert h.state.mode == 'schedule_weather'
        assert h.state.scene_menu_descriptor == page and not h.state.scene_menu_refresh_required
        assert h.state.active_audio_id == 'PHRASE_100'
        await h.complete()
        await h.button(2)
        assert h.state.active_audio_id == 'TYPED_DATE'
        assert not calls
    finally:
        await h.close()
