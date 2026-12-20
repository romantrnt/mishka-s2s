"""The normal panel and hardware ingress share handset-dependent controls."""
import pytest

from app.foundation.lighting import BUTTON_WAVE_ELEMENTS, BUTTON_FILL_ELEMENTS
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', [False, True])
async def test_silent_story_menu_invites_pickup_and_lift_preserves_current_visit(tmp_path, identity):
    from test_handset_menu_refresh import buffered_stand
    h = buffered_stand(tmp_path, identity=identity)
    try:
        if identity:
            await h.ready()
        await h.control('start')
        before = (h.state.session_id, h.state.identity_request_id, h.state.profile_status)
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == list(range(1, 8))
        assert not h.state.audio_open and not h.app._active_audio
        await h.key(2)
        assert h.state.mode == 'fixed_story_menu'
        assert h.state.scene_menu_descriptor['buttons'] == [1, 2, 3, 4, 5, 7]
        assert not h.app._active_audio
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert h.state.mode == 'fixed_story_menu' and h.state.audio_open
        assert (h.state.session_id, h.state.identity_request_id, h.state.profile_status) == before
        assert h.app._active_audio['stand']['content_id'] == 'WELCOME_RING'
        await h.done()
        assert h.app._active_audio['stand']['content_id'] == 'MENU_FIXED_STORY'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_silent_game_slots_stay_stable_and_rejoin_without_reset(tmp_path):
    from test_handset_menu_refresh import buffered_stand
    h = buffered_stand(tmp_path)
    try:
        await h.control('start')
        await h.key(1)
        assert h.state.mode == 'game_menu'
        page = h.state.scene_menu_descriptor
        assert page['buttons'] == [1, 2, 3, 4, 5, 7]
        assert [(x['slot'], x['id']) for x in page['items']] == [
            (1, 'free_lights'), (2, 'catch_light'), (3, 'repeat_pattern'),
            (4, 'find_pair'), (5, 'press_together')]
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == [1, 2, 3, 4, 5, 7]
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert h.state.mode == 'game_menu'
        assert h.state.scene_menu_descriptor['buttons'] == [1, 2, 3, 4, 5, 7]
        assert h.app._active_audio['stand']['content_id'] == 'WELCOME_RING'
        await h.done()
        assert h.app._active_audio['stand']['content_id'] == 'MENU_GAME'
        await h.done()  # MENU_GAME -> PHRASE_009
        await h.done()  # PHRASE_009 -> repeat_listen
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


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', [False, True])
async def test_silent_entry_hold_stays_available_after_end_without_enabling_talk(tmp_path, identity):
    h = PanelStand(tmp_path, identity=identity)
    try:
        await h.control('start')
        await h.control('end')
        if identity:
            await h.ready()
        panel = h.stand.panel_snapshot()
        assert panel['session']['enabled_buttons'] == [6]
        assert next(button for button in panel['simulator']['devices']['buttons'] if button['id'] == 6)['enabled']
        await h.edge(6)
        await h.harness.advance(5.5)
        await h.app.flush_silent_hold_timers()
        await h.edge(6, 'release')
        assert h.state.mode == 'menu_ready' and h.state.silent_mode and not h.state.audio_open
        assert not h.app._active_audio
        assert h.state.profile_status == ('identified' if identity else 'anonymous')
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == list(range(1, 8))
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_next_panel_visit_can_enter_conversation_again_with_one_button_press(tmp_path):
    h = PanelStand(tmp_path)
    try:
        for _ in range(2):
            await h.control('start')
            await h.simulator.action({'action': 'handset', 'state': 'up'})
            entered = await h.key(6)
            assert entered['reason'] == 'bear_dialogue_started'
            assert h.state.mode == 'bear_dialogue'
            await h.control('end')
            await h.simulator.action({'action': 'handset', 'state': 'down'})
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('slot', [1, 3])
async def test_silent_light_game_early_exit_release_resumes_without_waiting_for_audio(tmp_path, slot):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.key(1)
        await h.key(slot)
        run_id = h.state.game_engine_state.run_id
        await h.stand.inject('button', {'button_id': 7, 'state': 'pressed'})
        await h.harness.advance(1.2)
        await h.app.flush_game_timers()
        released = await h.stand.inject('button_released', {'button_id': 7, 'state': 'released'})
        assert released['reason'] == 'game_exit_aborted'
        assert h.state.game_engine_state.phase == ('demonstrate' if slot == 3 else 'playing')
        assert h.state.game_audio_stage == 'playing' and not h.app._active_audio
        if slot == 3:
            from app.foundation.game_engine import next_deadline
            # An aborted exit before the first demo frame must respect
            # the remaining visual lead, without waiting for audio.
            assert h.state.game_engine_state.demonstration_index == -1
            assert not any(h.app.led.output.snapshot().values())
            remaining = next_deadline(h.state.game_engine_state) - h.app.monotonic_now()
            assert 0 < remaining <= .450001
            await h.harness.advance(remaining + .001)
            await h.app.flush_game_timers()
            assert {int(element) for element, value in h.app.led.output.snapshot().items() if value} == {
                BUTTON_FILL_ELEMENTS[h.state.game_engine_state.pattern[0]]}
            for _ in range(20):
                if h.state.game_engine_state.phase != 'demonstrate':
                    break
                await h.harness.advance(next_deadline(h.state.game_engine_state) - h.app.monotonic_now())
                await h.app.flush_game_timers()
            assert h.state.game_engine_state.phase == 'playing'
            target = h.state.game_engine_state.pattern[0]
            played = await h.key(target)
            assert played['reason'] in ({'game_exit_pending'} if target == 7 else {'game_sequence_partial', 'game_progress'})
            assert h.state.game_engine_state.answer_index == 1
        else:
            played = await h.key(2)
            assert any(e.get('animation') == 'ripple' for e in played['outputs'])
        assert h.state.game_engine_state.run_id == run_id
        await h.stand.inject('button', {'button_id': 7, 'state': 'pressed'})
        await h.harness.advance(5.5)
        await h.app.flush_game_timers()
        assert h.state.mode == 'game_menu' and h.state.game_engine_state is None
        assert h.state.active_audio_id is None and not h.app._active_audio
        await h.stand.inject('button_released', {'button_id': 7, 'state': 'released'})
        assert h.state.mode == 'game_menu'
        assert h.state.scene_menu_descriptor['buttons'] == [1, 2, 3, 4, 5, 7]
    finally:
        await h.close()
