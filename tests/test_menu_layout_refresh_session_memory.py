"""Regression tests for Requirement 1: one full menu overview per section per session."""
import pytest

from app.foundation.scene_menus import SECTION_TEXTS
from story_catalogue_fixtures import tiny_stories
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
async def test_layout_refresh_on_already_seen_menu_does_not_forget_or_re_narrate(tmp_path):
    h = Harness('3-5')
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        # 1. Enter personal_story_theme and complete full overview.
        await h.button(3); await h.release(3)
        assert h.state.mode == 'personal_story_theme'
        assert h.state.active_audio_id == 'MENU_STORY_THEMES'
        assert 'personal_story_theme' not in h.state.scene_menu_seen
        await h.complete()  # MENU_STORY_THEMES -> PHRASE_009
        assert 'personal_story_theme' in h.state.scene_menu_seen
        await h.complete()  # PHRASE_009 -> repeat_listen
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready'
        full_count = h.render.texts.count(h.state.scene_menu_descriptor['spoken_text'])
        assert full_count == 1

        # 2. Simulate layout/button refresh (e.g., story selection variant or profile age change).
        h.state.age_band = '1-3'
        # Force descriptor difference even if titles were cached.
        h.state.scene_menu_descriptor = {
            **h.state.scene_menu_descriptor,
            'items': [*h.state.scene_menu_descriptor['items'][:-1], {'slot': 5, 'id': 'sea', 'title': 'Старое'}],
        }
        await h.send('SessionAudioEnabled')
        assert 'personal_story_theme' in h.state.scene_menu_seen
        assert not h.state.scene_menu_refresh_required
        assert h.state.active_audio_id != 'MENU_STORY_THEMES'
        assert len([t for t in h.render.texts if 'Выбери готовую историю' in t]) == full_count

        # 3. Cancel out to root_menu, return via voice -> short SECTION_STORY_THEMES only.
        await h.button(7); await h.release(7)
        assert h.state.mode == 'root_menu'
        assert 'personal_story_theme' in h.state.scene_menu_seen
        await h.send('SpeechReceived', text='Новые сказки')
        assert h.state.mode == 'personal_story_theme'
        assert h.state.active_audio_id == 'SECTION_STORY_THEMES'
        assert h.render.texts[-1] == SECTION_TEXTS['SECTION_STORY_THEMES']
        assert len([t for t in h.render.texts if 'Выбери готовую историю' in t]) == full_count
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_game_return_and_story_cancel_keep_heard_menu_memory(tmp_path):
    h = Harness('5-7')
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        # Complete game_menu overview once.
        await h.button(1); await h.release(1)
        assert h.state.active_audio_id == 'MENU_GAME'
        await h.complete(); await h.complete()
        await h.send('SpeechReceived', text='Нет')
        assert 'game_menu' in h.state.scene_menu_seen

        # Launch a game, then return -> short SECTION_GAME, not MENU_GAME.
        await h.button(1); await h.release(1)
        assert h.state.mode == 'game_active'
        await h.send('SpeechReceived', text='Выйти из игры')
        assert h.state.mode == 'game_menu'
        assert h.state.active_audio_id == 'SECTION_GAME'
        assert 'game_menu' in h.state.scene_menu_seen
        await h.complete()

        # Return to root, enter fixed_story_menu, interrupt before overview finishes -> stays unseen.
        await h.button(7); await h.release(7)
        await h.button(2); await h.release(2)
        assert h.state.mode == 'fixed_story_menu'
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert 'fixed_story_menu' not in h.state.scene_menu_seen
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_playing'
        assert 'fixed_story_menu' not in h.state.scene_menu_seen

        # Intentional selection counts as a visit. Ask for the list explicitly on return.
        await h.button(7); await h.release(7)
        assert h.state.mode == 'fixed_story_choice_wave'
        await h.send('StoryChoiceWaveComplete')
        assert h.state.mode == 'fixed_story_choice_wave' and h.state.active_audio_id == 'PHRASE_066'
        await h.complete()  # The visual terminal cannot retire the question.
        assert h.state.mode == 'fixed_story_menu'
        assert h.state.active_audio_id == 'SECTION_FIXED_STORY'
        await h.complete()
        await h.send('SpeechReceived', text='Какие есть сказки?')
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert h.render.texts[-1] == h.state.scene_menu_descriptor['spoken_text']
        await h.complete()
        assert h.state.scene_menu_phase == 'ready' and not h.state.active_audio_id
        assert 'fixed_story_menu' in h.state.scene_menu_seen

        # Re-enter by voice -> short SECTION_FIXED_STORY only.
        await h.send('SpeechReceived', text='В главное меню')
        await h.send('SpeechReceived', text='Сказки')
        assert h.state.mode == 'fixed_story_menu'
        assert h.state.active_audio_id == 'SECTION_FIXED_STORY'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_voice_interrupt_in_schedule_weather_keeps_unseen_until_completed():
    h = Harness('3-5')
    try:
        await h.button(7); await h.release(7)
        assert h.state.mode == 'schedule_weather'
        assert h.state.active_audio_id == 'MENU_DAY'
        assert 'schedule_weather' not in h.state.scene_menu_seen
        res = await h.send('SpeechReceived', text='Какое сегодня число?')
        assert res['reason'] == 'typed_info_requested'
        assert 'schedule_weather' not in h.state.scene_menu_seen
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger', ['press', 'terminal'])
async def test_heard_catalogue_replay_revokes_old_audio_and_requires_new_mapping(tmp_path, trigger):
    """A replay may own a different verified numbered map, despite seen memory."""
    from app.foundation.canonical_services import BUTTON_ELEMENTS
    from app.foundation.lighting import FakeLightingOutput
    from app.foundation.stand import UARTLEDController
    from test_fixed_story_menu_stream_receipt import catalogue

    h = Harness('3-5')
    h.app.canonical_runtime.stories = catalogue(tmp_path)
    output = FakeLightingOutput()
    h.app.led = UARTLEDController(None, output=output, background_scheduler=False)
    h.app.audio.menu_cues_supported = h.app.audio.private_pcm_stream_supported = True
    streams = []
    h.app.audio.play_pcm_stream_owned = lambda handle, stream, *, on_cue: streams.append((handle, stream, on_cue))
    try:
        # A real first menu visit, then the explicit repeat request on a heard
        # catalogue. No fabricated scene/menu stage or playback owner.
        await h.button(2); await h.release(2)
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        await h.complete(); await h.complete()
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready' and 'fixed_story_menu' in h.state.scene_menu_seen
        await h.narrate()
        assert h.state.scene_menu_phase == 'narrating'
        old_lease = dict(h.app._active_audio[h.sid])
        _, _, old_cue = streams[-1]
        old_id = h.state.scene_menu_descriptor['items'][0]['id']
        old_cue((1,))
        assert {int(k) for k,v in output.snapshot().items() if v} == set(BUTTON_ELEMENTS[1])

        # Simulate the actual catalogue becoming unavailable (synthetic files).
        h.app.canonical_runtime.stories.stories[old_id]['availability'] = 'unavailable'
        fresh_id = h.app.canonical_runtime._menu_page(h.state).items[0].id
        assert fresh_id != old_id
        if trigger == 'press':
            result = await h.button(1); await h.release(1)
        else:
            result = await h.complete()
        assert h.state.mode == 'fixed_story_menu'
        assert h.state.scene_menu_descriptor['items'][0]['id'] == fresh_id
        assert not any(e.get('type') == 'play_fixed_story' for e in result['outputs'])
        assert h.state.scene_menu_refresh_required and h.state.scene_menu_phase == 'narrating'
        assert h.app._active_audio[h.sid]['playback_id'] != old_lease['playback_id']
        assert 'fixed_story_menu' in h.state.scene_menu_seen

        # A stale segment/terminal must not steal the new visual or audio owner.
        current = dict(h.app._active_audio[h.sid])
        frame = output.snapshot()
        old_cue((2,))
        assert output.snapshot() == frame
        await h.send('AudioCompleted', {**old_lease, 'response_id':old_lease['content_id']})
        assert h.app._active_audio[h.sid] == current
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_menu' and h.state.scene_menu_refresh_required
        # A failed replacement is not permission to interpret old slot numbers.
        await h.complete(failed=True)
        assert h.state.scene_menu_refresh_required
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_menu' and h.state.scene_menu_phase == 'narrating'
        await h.complete()
        assert not h.state.scene_menu_refresh_required
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == fresh_id
    finally:
        for _, stream, _ in streams:
            await stream.aclose()
        await h.close()


@pytest.mark.asyncio
async def test_explicit_replay_after_map_change_cannot_accept_previous_number_early(tmp_path):
    from test_fixed_story_menu_stream_receipt import catalogue
    h = Harness('3-5')
    h.app.canonical_runtime.stories = catalogue(tmp_path)
    try:
        await h.button(2); await h.release(2)
        await h.complete(); await h.complete()
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready' and 'fixed_story_menu' in h.state.scene_menu_seen
        old_id = h.state.scene_menu_descriptor['items'][0]['id']
        h.app.canonical_runtime.stories.stories[old_id]['availability'] = 'unavailable'
        fresh_id = h.app.canonical_runtime._menu_page(h.state).items[0].id
        assert fresh_id != old_id
        await h.narrate()
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert h.state.scene_menu_refresh_required
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_menu'
        await h.complete()
        assert not h.state.scene_menu_refresh_required
        await h.button(1); await h.release(1)
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == fresh_id
    finally:
        await h.close()
