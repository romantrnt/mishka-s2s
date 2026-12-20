"""Actual dialogue handlers, including invitation audio, own panel controls.

Synthetic providers exercise canonical/application paths; no microphone or board claim.
"""
import pytest

from app.foundation.domain import Event
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.stand import UARTLEDController
from test_dialogue_initiative_app import model, proposal
from test_lighting_scenario_wire import Wire
from test_stand_menu_enabled_buttons import MenuStand


def assert_buttons(h, expected):
    panel = h.stand.panel_snapshot()
    assert panel['session']['enabled_buttons'] == expected
    assert [b['id'] for b in panel['simulator']['devices']['buttons'] if b['enabled']] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('root', [4, 6])
async def test_ordinary_dialogue_advertises_only_return_and_five_stays_at_home(tmp_path, root):
    h = MenuStand(tmp_path)
    try:
        await h.key(root)
        if root == 4:
            assert h.state.mode == 'support_menu'
            assert_buttons(h, [1, 2, 3, 7])
            await h.key(2)
        assert h.state.mode == 'bear_dialogue'
        assert_buttons(h, [7])
        await h.done()
        for key in (1, 5):
            await h.key(key)
            assert h.state.mode == 'bear_dialogue'
            assert_buttons(h, [7])
        await h.key(7)
        assert h.state.mode == 'root_menu'
        assert_buttons(h, list(range(1, 8)))
        await h.key(5)
        assert h.state.mode == 'wellbeing_check'
        assert_buttons(h, [7])
    finally:
        await h.close()


def attach_wire(h):
    wire = Wire()
    adapter = SerialLightingAdapter('/synthetic-only', transport=wire)
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    h.app.led = UARTLEDController(None, output=out, monotonic_now=h.app.monotonic_now,
                                  background_scheduler=False)

    def lit():
        out.flush()
        return wire.snapshot()
    return lit


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['AudioCompleted', 'AudioFailed'])
@pytest.mark.parametrize('answer', [1, 7])
async def test_game_invitation_exposes_consent_only_after_its_owned_terminal(tmp_path, terminal, answer):
    h = MenuStand(tmp_path, "6-7")
    lit = attach_wire(h)
    model(h, proposal('game', 'quiz', 'Хочешь викторину Вопросы Мишки?'))
    try:
        await h.key(6)
        await h.done()
        await h.harness.speech_result('Мне нравится лес')
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'INITIATIVE_OFFER'
        assert not h.state.pending_initiative.ready
        assert lit() == {3, 4}
        assert_buttons(h, [7])
        await h.key(1)
        assert h.state.mode == 'bear_dialogue' and not h.app._game_callers
        assert_buttons(h, [7])
        owner = dict(h.app._active_audio['stand'])
        h.stand._audio_event_sequence += 1
        await h.app.receive_async(Event(terminal, 'stand', h.stand._audio_event_sequence,
            h.app.now(), 'synthetic_pcm_port', {**owner, 'response_id': owner['content_id']}))
        if terminal == 'AudioFailed':
            assert not h.state.pending_initiative and not h.state.active_audio_id
            assert not lit().intersection({0, 15, 17})
            assert_buttons(h, [7])
            await h.done(owner)
            assert_buttons(h, [7])
            await h.key(answer)
            assert h.state.active_game_id is None and not h.app._game_callers
            await h.simulator.action({'action': 'reset'})
            assert h.stand.panel_snapshot()['canonical_state'].get('mode') != 'bear_dialogue'
            return
        assert h.state.pending_initiative.ready and not h.state.active_audio_id
        assert lit() == {14, 15}
        await h.done(owner)
        assert lit() == {14, 15}
        await h.app._set_dialogue_lighting_phase('stand', 'listening')
        assert lit() == {14, 15}
        h.app.led.advance_effects(h.app.monotonic_now() + 1.2)
        assert lit() == {15}
        assert_buttons(h, [1, 7])
        await h.key(answer)
        if answer == 1:
            assert h.state.mode == 'game_active' and h.state.active_game_id == 'quiz'
        else:
            assert h.state.mode == 'bear_dialogue' and not h.state.pending_initiative
            assert_buttons(h, [7])
            await h.done(owner)
            assert_buttons(h, [7])
            assert not lit().intersection({0, 15, 17})
        await h.simulator.action({'action': 'reset'})
        assert h.stand.panel_snapshot()['canonical_state'].get('mode') != 'bear_dialogue'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_concern_does_not_open_help_with_five_or_erase_a_notice_on_back(tmp_path):
    h = MenuStand(tmp_path)
    try:
        await h.key(4)
        await h.harness.speech_result('Мне страшно')
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'FEAR_CLARIFY'
        assert h.state.non_critical_alert_kind == 'ambiguous_distress'
        assert_buttons(h, [7])
        await h.key(5)
        assert h.state.mode == 'bear_dialogue'
        assert_buttons(h, [7])
        await h.key(7)
        assert h.state.mode == 'root_menu'
        assert h.state.non_critical_alert_kind == 'ambiguous_distress'
    finally:
        await h.close()
