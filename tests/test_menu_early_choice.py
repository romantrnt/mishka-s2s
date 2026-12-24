"""A fresh physical edge chooses once, even before the tutorial lights it."""
import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer


PHASES = (
    'exhibition_menu_tutorial_intro', 'exhibition_menu_tutorial_prompt',
    'exhibition_menu_tutorial_buttons', 'exhibition_menu_wave',
    'exhibition_menu_repeat_prompt', 'exhibition_menu_repeat_listen',
    'exhibition_menu_replay_buttons',
)
TARGETS = {1: 'game_menu', 2: 'fixed_story_menu', 3: 'personal_story_theme',
           4: 'support_menu', 5: 'wellbeing_check', 6: 'bear_dialogue', 7: 'schedule_weather'}


def setup(phase):
    runtime = CanonicalRuntime(exhibition_mode=True)
    runtime.sessions['early-choice'] = CanonicalState('early-choice', mode=phase,
        handset='up', menu_lit_buttons=[], active_audio_id='PHRASE_008', playback_lease='old-tutorial')
    def send(kind, payload=None):
        state = runtime.sessions['early-choice']
        seq = state.last_sequence_by_source.get('test', 0) + 1
        return runtime.handle(CanonicalEvent(kind, state.session_id, seq, state.state_version,
            'test', payload or {}, str(seq), float(seq)))
    return runtime, send


@pytest.mark.parametrize('phase', PHASES)
@pytest.mark.parametrize('button', range(1, 8))
def test_unlit_tutorial_button_selects_its_root_action_once(phase, button):
    runtime, send = setup(phase)
    result = send('ButtonPressed', {'button_id': button})
    state = runtime.sessions['early-choice']
    assert state.mode == TARGETS[button]
    selected = [e for e in result['effects'] if e['type'] == 'exhibition_menu_selected']
    assert len(selected) == 1 and selected[0]['button_number'] == button
    if button == 5:
        assert state.support_alert_kind == 'help_button' and state.active_audio_id == 'HELP_INTRO'
        assert state.safety_severity == 'none'
    assert any(e['type'] == 'audio_stop' for e in result['effects'])
    assert any(e['type'] == 'exhibition_effects_cancelled' for e in result['effects'])
    assert any(e['type'] == 'exhibition_menu_tutorial_skip' for e in result['effects'])
    assert CanonicalLangGraphAuthorizer().authorize(phase, state.mode, 'ButtonPressed')['ok']
    version = state.state_version
    for edge in ('ButtonPressed', 'ButtonHeld', 'ButtonLongHeld'):
        held = send(edge, {'button_id': button})
        assert state.mode == TARGETS[button]
        assert not held['effects'] and state.state_version == version
    send('ButtonReleased', {'button_id': button})
    assert button not in state.accepted_buttons_down
    stale = send('AudioCompleted', {'response_id': 'PHRASE_008', 'playback_lease': 'old-tutorial'})
    assert not stale['effects'] and state.mode == TARGETS[button]
    assert not send('MenuTutorialStep', {'step': 1})['effects']
    assert send('HandsetPlaced')['state']['mode'] == 'idle'
    assert not send('MenuTutorialStep', {'step': 2})['effects']


@pytest.mark.parametrize("phase", [
    "idle", "profile_ready", "voice_welcome", "visual_welcome", "exhibition_onboarding_complete",
    "exhibition_age_complete", "awaiting_handset", "fixed_story_choice_wave", "story_pause_announcement",
])
def test_unrelated_tours_and_wait_states_are_not_the_home_chooser(phase):
    runtime, send = setup(phase)
    state = runtime.sessions["early-choice"]
    assert not state.five_available()
    send("ButtonPressed", {"button_id": 5})
    assert state.mode != "wellbeing_check" and not state.support_alert_kind


@pytest.mark.parametrize("phase", PHASES)
def test_a_closed_handset_or_parked_home_tour_cannot_offer_help(phase):
    runtime, _ = setup(phase)
    state = runtime.sessions["early-choice"]
    state.handset = "down"
    assert not state.five_available()
    state.handset = "up"
    state.interaction_idle = True
    assert not state.five_available()


def test_unchosen_tutorial_still_advances_its_owned_lighting_tour():
    runtime, send = setup('exhibition_menu_tutorial_buttons')
    first = send('MenuTutorialStep', {'button': 1, 'phase': 'digit'})
    assert first['reason'] == 'menu_tutorial_digit_lit'
    assert runtime.sessions['early-choice'].mode == 'exhibition_menu_tutorial_buttons'
    assert runtime.sessions['early-choice'].menu_lit_buttons == []
    full = send('MenuTutorialStep', {'button': 1, 'phase': 'full'})
    assert full['reason'] == 'menu_tutorial_button_lit'
    assert runtime.sessions['early-choice'].menu_lit_buttons == [1]


def test_early_choice_release_allows_one_fresh_submenu_selection():
    runtime, send = setup('exhibition_menu_wave')
    send('ButtonPressed', {'button_id': 1})
    assert runtime.sessions['early-choice'].mode == 'game_menu'
    send('ButtonPressed', {'button_id': 1})
    send('ButtonReleased', {'button_id': 1})
    selected = send('ButtonPressed', {'button_id': 1})
    assert selected['state']['mode'] == 'game_active'
    assert not any(e['type'] == 'exhibition_menu_selected' for e in selected['effects'])


def test_unavailable_authored_library_keeps_its_honest_chooser_and_exit():
    runtime, send = setup('exhibition_menu_tutorial_buttons')
    runtime.personal_story_capable = False
    result = send('ButtonPressed', {'button_id': 3})
    page = result['state']['scene_menu_descriptor']
    assert result['state']['mode'] == 'personal_story_theme'
    assert not page['items'] and page['buttons'] == [7]
    assert 'нет доступных' in page['spoken_text']
    assert not any(e['type'] == 'generate_personal_story' for e in result['effects'])


def test_held_origin_cannot_reenter_after_another_key_returns_to_root():
    runtime, send = setup('exhibition_menu_wave')
    send('ButtonPressed', {'button_id': 1})
    send('ButtonPressed', {'button_id': 7})
    assert runtime.sessions['early-choice'].mode == 'root_menu'
    held = send('ButtonPressed', {'button_id': 1})
    assert not held['effects'] and runtime.sessions['early-choice'].mode == 'root_menu'
    send('ButtonReleased', {'button_id': 1})
    assert send('ButtonPressed', {'button_id': 1})['state']['mode'] == 'game_menu'


@pytest.mark.parametrize('button', range(1, 8))
def test_key_already_held_before_the_tutorial_needs_a_new_physical_edge(button):
    runtime, send = setup('exhibition_onboarding_complete')
    state = runtime.sessions['early-choice']
    send('ButtonPressed', {'button_id': button})
    send('ExhibitionOnboardingComplete')
    repeated = send('ButtonPressed', {'button_id': button})
    assert not repeated['effects'] and state.mode == 'exhibition_menu_tutorial_buttons'
    send('ButtonReleased', {'button_id': button})
    assert send('ButtonPressed', {'button_id': button})['state']['mode'] == TARGETS[button]


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['exhibition_menu_tutorial_buttons', 'exhibition_menu_wave'])
@pytest.mark.parametrize('button', range(1, 8))
async def test_shared_panel_phone_ingress_accepts_enabled_but_unlit_root_choice(tmp_path, button, phase):
    from app.foundation.application import EXHIBITION_MENU_PHASE_TIMINGS_MS
    from app.foundation.domain import Event
    from test_panel_session_actions import PanelStand

    h = PanelStand(tmp_path)
    h.app.canonical_runtime.exhibition_mode = True
    # The fixture has a complete owned PCM sink, not the browser stream sink.
    h.app.audio._private_stream_play = None
    try:
        # Open the visit through the actual shared phone boundary. A detached
        # CanonicalState alone is not an admitted panel session: the cold
        # projection must expose only the silent-start key.
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == [6]
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        await h.harness.advance(5)
        await h.done()
        assert h.state.mode == 'exhibition_name_capture'
        await h.control('skip_interview')
        await h.done()
        assert h.state.mode == 'exhibition_menu_tutorial_buttons'
        if h.state.root_listing_pending:
            assert h.state.active_audio_id == 'SECTION_ROOT'
            await h.done()
        assert h.state.active_audio_id == 'PHRASE_008'
        assert h.state.menu_lit_buttons == []

        if phase == 'exhibition_menu_wave':
            # Progress the current owned tutorial by its real stage timings;
            # keep the canonical menu and public session projection in sync.
            token = h.app.sessions.get('stand').cancellation_token
            started = h.harness.clock.now()
            for key, step, offset_ms in EXHIBITION_MENU_PHASE_TIMINGS_MS:
                await h.harness.advance(started + offset_ms / 1000 - h.harness.clock.now())
                h.stand._audio_event_sequence += 1
                sequence = h.stand._audio_event_sequence
                result = await h.app.receive_async(Event(
                    'MenuTutorialStep', 'stand', sequence, h.harness.clock.now(),
                    'simulator_tutorial', {'button': key, 'phase': step, 'token': token},
                    f'early-choice-tutorial:{sequence}', h.harness.clock.now()))
                assert result['reason'] == ('menu_tutorial_digit_lit' if step == 'digit'
                                            else 'menu_tutorial_button_lit')
            assert h.state.menu_lit_buttons == list(range(1, 8))
            await h.done()
        assert h.state.mode == phase and h.state.handset == 'up'

        # Emulate a wholly dark physical frame, not an unavailable action.
        # Do not edit the canonical state or the projected menu affordances.
        h.app.led.clear_all()
        before = h.stand.panel_snapshot()
        assert before['session']['node'] == phase and before['session']['handset_up']
        assert before['session']['enabled_buttons'] == list(range(1, 8))
        assert [item['id'] for item in before['simulator']['devices']['buttons'] if item['enabled']] == list(range(1, 8))
        assert len(before['physical_lighting']) == 18 and not any(before['physical_lighting'].values())
        result = await h.edge(button)
        assert h.state.mode == TARGETS[button]
        selections = [e for e in result['outputs'] if e.get('type') == 'exhibition_menu_selected']
        assert len(selections) == 1 and selections[0]['button_number'] == button
        repeated = await h.edge(button)
        assert h.state.mode == TARGETS[button]
        assert not repeated.get('outputs')
        await h.edge(button, 'release')
        assert button not in h.state.accepted_buttons_down
    finally:
        await h.close()
