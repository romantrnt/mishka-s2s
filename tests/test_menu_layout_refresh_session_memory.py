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
