"""A session remembers an exact completed menu, never an unplayed request."""
from copy import deepcopy

import pytest

from app.foundation.stand import UARTLEDController
from test_child_button_access import ChildHarness
from test_scene_menu_runtime import Harness


MENUS = [
    (1, 'Игры', 'game_menu', 'MENU_GAME', 'SECTION_GAME'),
    (2, 'Сказки', 'fixed_story_menu', 'MENU_FIXED_STORY', 'SECTION_FIXED_STORY'),
    (3, 'Новые истории', 'personal_story_theme', 'MENU_STORY_THEMES', 'SECTION_STORY_THEMES'),
    (4, 'Меню вопросов', 'support_menu', 'MENU_SUPPORT', 'SECTION_SUPPORT'),
    (7, 'Мой день', 'schedule_weather', 'MENU_DAY', 'SECTION_DAY'),
]


async def key(h, button):
    result = await h.button(button)
    await h.release(button)
    return result


def child_harness():
    h = ChildHarness()
    h.app.led = UARTLEDController(None, monotonic_now=h.app.monotonic_now,
                                 background_scheduler=False)
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('button,utterance,scene,full,short', MENUS)
@pytest.mark.parametrize('ending', ['interrupted', 'failed'])
async def test_interrupted_visit_is_short_but_failed_audio_can_retry(button, utterance, scene, full, short, ending):
    h = Harness()
    try:
        await key(h, button)
        assert h.state.mode == scene and h.state.active_audio_id == full
        first = dict(h.app._active_audio[h.sid])
        assert scene not in h.state.scene_menu_seen
        if ending == 'failed':
            await h.complete(failed=True)
            assert scene not in h.state.scene_menu_seen
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text=utterance)
        assert h.state.mode == scene
        if ending == 'interrupted':
            assert h.state.active_audio_id == short
            await h.send('SpeechReceived', text='Повтори меню')
        assert h.state.active_audio_id == full
        current = dict(h.app._active_audio[h.sid])
        assert current['playback_lease'] != first['playback_lease']
        await h.send('AudioCompleted', {**first, 'response_id': full})
        assert h.app._active_audio[h.sid] == current and scene not in h.state.scene_menu_seen

        await h.complete()  # The exact first listing was heard; its repeat question is still playing.
        assert scene in h.state.scene_menu_seen
        if ending == 'interrupted':
            # An explicit repeat already answered the repeat question.
            assert not h.state.active_audio_id
            repeat_question = current
        else:
            assert h.state.active_audio_id == 'PHRASE_009'
            repeat_question = dict(h.app._active_audio[h.sid])
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text=utterance)
        assert h.state.active_audio_id == short and h.state.scene_menu_phase == 'orienting'
        current = dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted', {**repeat_question, 'response_id': repeat_question['content_id']})
        assert h.app._active_audio[h.sid] == current

        await h.send('SpeechReceived', text='Повтори меню')
        assert h.state.active_audio_id == full
        interrupted_repeat = dict(h.app._active_audio[h.sid])
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text=utterance)
        assert h.state.active_audio_id == short and scene in h.state.scene_menu_seen
        current = dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted', {**interrupted_repeat, 'response_id': full})
        assert h.app._active_audio[h.sid] == current
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_root_first_tour_is_remembered_after_hearing_and_resets_for_a_new_silent_visit():
    h = child_harness()
    try:
        await h.name(hint=False)
        await key(h, 5)  # Skip the optional name; this edge cannot select age.
        await key(h, 6)
        await h.complete()
        await h.send('ExhibitionOnboardingComplete')
        first = dict(h.app._active_audio[h.sid])
        assert first['content_id'] == 'SECTION_ROOT' and h.state.root_listing_pending
        await key(h, 1)  # Interrupt the root tour with a legitimate game chooser selection.
        await key(h, 7)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == first['content_id']
        current = dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted', {**first, 'response_id': first['content_id']})
        assert h.app._active_audio[h.sid] == current
        await h.complete()
        await key(h, 2)
        await key(h, 7)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'SECTION_ROOT'

        await h.send('HandsetPlaced')
        assert h.sid not in h.app.canonical_runtime.sessions
        await h.app.session_action(h.sid, 'start', ownership_guard=lambda: True)
        assert h.state.handset == 'down' and not h.app._active_audio
        await h.send('HandsetLifted')
        assert h.state.active_audio_id == 'WELCOME_RING'
        await h.complete()
        assert h.state.active_audio_id == first['content_id']
        await h.complete()
        assert h.state.active_audio_id == 'PHRASE_008'
    finally:
        h.app.led.cancel_effects(clear=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,utterance,scene,full,short', MENUS[:2])
async def test_silent_chooser_pickup_keeps_the_unheard_first_listing(button, utterance, scene, full, short):
    h = child_harness()
    try:
        await h.app.session_action(h.sid, 'start', ownership_guard=lambda: True)
        await key(h, button)
        assert h.state.mode == scene and h.state.handset == 'down'
        assert not h.app._active_audio and scene not in h.state.scene_menu_seen
        page = deepcopy(h.state.scene_menu_descriptor)
        await h.send('HandsetLifted')
        assert h.state.active_audio_id == 'WELCOME_RING'
        await h.complete()
        assert h.state.mode == scene and h.state.active_audio_id == full
        assert scene not in h.state.scene_menu_seen
        if scene != 'game_menu':
            assert h.state.scene_menu_descriptor == page
        await h.complete()
        assert scene in h.state.scene_menu_seen
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text=utterance)
        assert h.state.active_audio_id == short
    finally:
        h.app.led.cancel_effects(clear=True)
        await h.close()


@pytest.mark.asyncio
async def test_repeating_an_unheard_first_listing_does_not_count_as_hearing_it():
    h = Harness()
    try:
        await key(h, 1)
        first = dict(h.app._active_audio[h.sid])
        await h.send('SpeechReceived', text='Повтори меню')
        repeated = dict(h.app._active_audio[h.sid])
        assert repeated['content_id'] == 'MENU_GAME'
        assert repeated['playback_lease'] != first['playback_lease']
        assert 'game_menu' not in h.state.scene_menu_seen
        await h.send('AudioCompleted', {**first, 'response_id': 'MENU_GAME'})
        assert h.app._active_audio[h.sid] == repeated and 'game_menu' not in h.state.scene_menu_seen
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text='Игры')
        assert h.state.active_audio_id == 'SECTION_GAME'
        assert 'game_menu' not in h.state.scene_menu_seen
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['SessionReset', 'SessionCancel'])
async def test_explicit_new_session_forgets_the_heard_root_tour(boundary):
    h = Harness()
    try:
        await h.send('SpeechReceived', text='Повтори меню')
        assert h.state.active_audio_id == 'SECTION_ROOT'
        await h.complete()
        assert h.state.active_audio_id == 'PHRASE_008'
        await h.complete()
        assert h.state.root_menu_heard
        await h.send(boundary)
        assert not h.state.root_menu_heard and h.state.scene_menu_seen == []
        await h.app.session_action(h.sid, 'start', ownership_guard=lambda: True)
        assert not h.state.root_menu_heard and h.state.active_audio_id == 'WELCOME_RING'
    finally:
        await h.close()
