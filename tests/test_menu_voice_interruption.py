"""A heard root choice may interrupt its first tour without a late cue."""
import pytest
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_voice_entry_continuation import recognized


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'])
@pytest.mark.parametrize('text,target', [('Поиграть', 'game_menu'), ('Хочу сказочку', 'fixed_story_menu'),
    ('В главное меню', 'root_menu'), ('Повтори меню', 'root_menu')])
async def test_voice_selection_interrupts_the_current_tour_and_rejects_late_steps(mode, text, target):
    h = Harness(mode=mode)
    quick_public_audio(h)
    try:
        h.state.substate = 'explaining_button_1'
        h.state.menu_tutorial_phase = 'fill'
        await recognized(h, text)
        assert h.state.mode == target
        assert not h.state.root_menu_heard
        version, audio = h.state.state_version, h.state.active_audio_id
        await h.send('MenuTutorialStep', {'step': 'menu_audio'})
        assert h.state.mode == target and h.state.state_version == version
        assert h.state.active_audio_id == audio
        assert h.state.session_id not in h.app._menu_tutorial_tasks
    finally:
        await h.close()
        await h.app.shutdown_identity()
