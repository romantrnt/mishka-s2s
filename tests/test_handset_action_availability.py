"""The normal panel and hardware ingress share handset-dependent controls."""
import pytest

from app.foundation.lighting import BUTTON_WAVE_ELEMENTS
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', [False, True])
async def test_silent_root_disables_voice_actions_and_lift_restores_current_visit(tmp_path, identity):
    h = PanelStand(tmp_path, identity=identity)
    try:
        if identity:
            await h.ready()
        await h.control('start')
        assert h.state.mode == 'menu_ready' and h.state.handset == 'down'
        before = (h.state.session_id, h.state.identity_request_id, h.state.profile_status)
        panel = h.stand.panel_snapshot()
        assert panel['session']['enabled_buttons'] == [1, 5, 7]
        for button in (2, 3, 4, 6):
            assert not any(panel['physical_lighting'][str(i)] for i in BUTTON_WAVE_ELEMENTS[button])
            # The real ingress must reject unavailable buttons too, not just the UI.
            await h.stand.inject('button', {'button_id': button, 'state': 'pressed'})
            await h.stand.inject('button_released', {'button_id': button, 'state': 'released'})
            assert h.state.mode == 'menu_ready' and h.state.pending_mode is None
            assert not h.app._active_audio
        result = await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert result['reason'] == 'panel_handset_lifted'
        assert h.state.mode == 'menu_ready'
        assert (h.state.session_id, h.state.identity_request_id, h.state.profile_status) == before
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == list(range(1, 8))
        assert h.state.audio_open and not h.state.silent_mode
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_silent_game_slots_stay_stable_and_rejoin_without_reset(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.key(1)
        assert h.state.mode == 'game_menu'
        page = h.state.scene_menu_descriptor
        assert page['buttons'] == [1, 3, 7]
        assert [(x['slot'], x['id']) for x in page['items']] == [
            (1, 'free_lights'), (2, 'quiz'), (3, 'repeat_pattern'),
            (4, 'odd_one_out'), (5, 'word_game')]
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == [1, 3, 7]
        for button in (2, 4, 5):
            await h.stand.inject('button', {'button_id': button, 'state': 'pressed'})
            await h.stand.inject('button_released', {'button_id': button, 'state': 'released'})
            assert h.state.mode == 'game_menu' and h.state.pending_game_id is None
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert h.state.mode == 'game_menu'
        assert h.state.scene_menu_descriptor['buttons'] == [1, 2, 3, 4, 5, 7]
        assert h.app._active_audio['stand']['content_id'] == 'SECTION_GAME'
        await h.done()
        await h.key(5)
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'word_game'
        old = dict(h.app._active_audio['stand'])
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        assert h.state is None and not h.app._active_audio
        await h.done(old)
        assert h.state is None and not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_panel_audio_control_cannot_bypass_handset_down(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        assert 'enable_audio' not in h.stand.panel_snapshot()['simulator']['session']['session_actions']
        result = await h.control('enable_audio', {**h.scope(), 'state_version': h.state.state_version})
        assert result['reason'] == 'panel_audio_unavailable'
        assert not h.state.audio_open and h.state.silent_mode and not h.app._active_audio
    finally:
        await h.close()
