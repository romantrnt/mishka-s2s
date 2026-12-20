"""Saved light timings reach the actual APP effect owner and its completion timer."""
import pytest
from app.foundation.lighting import EXHIBITION_MENU_WAVE_GROUPS
from app.foundation.stand import UARTLEDController
from test_menu_heard_session_memory import child_harness, key
from test_contextual_game_flow import Harness


class Controls:
    def __init__(self, **values):
        self.values = values
        self.captured = []

    def effect_value(self, key, default):
        value = self.values.get(key, default)
        self.captured.append((key, value))
        return value


@pytest.mark.asyncio
async def test_menu_wave_controller_and_completion_share_one_parameter_snapshot():
    h = child_harness()
    captured = []
    controls = Controls(**{'lighting.menu_wave_stage_ms': 300})
    h.app.runtime_controls = controls
    h.app._schedule_lighting_wave_completion = lambda sid, token, event, delay: captured.append((event, delay))
    try:
        await h.name(hint=False)
        await key(h, 5)
        await key(h, 6)
        await h.complete()
        await h.send('ExhibitionOnboardingComplete')
        assert h.state.active_audio_id == 'SECTION_ROOT' and h.state.root_listing_pending
        assert [name for name, _ in captured] == ['ExhibitionOnboardingComplete']
        await h.complete()
        assert h.state.active_audio_id == 'PHRASE_008' and not h.state.root_listing_pending
        assert [name for name, _ in captured] == ['ExhibitionOnboardingComplete']
        await h.complete()
        assert h.app.led.effect_snapshot()['wave_stage_ms'] == 300
        assert [name for name, _ in captured].count('ExhibitionMenuWaveComplete') == 1
        assert captured[-1] == ('ExhibitionMenuWaveComplete', len(EXHIBITION_MENU_WAVE_GROUPS) * 300)
        generation = h.app.led.effect_snapshot()['generation']
        controls.values['lighting.menu_wave_stage_ms'] = 400
        assert h.app.led.effect_snapshot()['wave_stage_ms'] == 300
        assert h.app.led.effect_snapshot()['generation'] == generation
        await h.send('HandsetPlaced')
        assert not h.app.led.effect_snapshot()['active']
    finally:
        h.app.led.cancel_effects()
        await h.close()


@pytest.mark.asyncio
async def test_dialogue_new_effects_capture_changed_phase_without_mutating_previous_effect():
    h = Harness()
    h.app.led = UARTLEDController(None, monotonic_now=lambda: h.clock, background_scheduler=False)
    controls = Controls(**{'lighting.dialogue_wait_stage_ms': 880, 'lighting.breathing_phase_ms': 2500})
    h.app.runtime_controls = controls
    try:
        await h.app._set_dialogue_lighting_phase(h.state.session_id, 'processing')
        assert h.app.led.effect_snapshot()['wave_stage_ms'] == 880
        controls.values['lighting.dialogue_wait_stage_ms'] = 1000
        assert h.app.led.effect_snapshot()['wave_stage_ms'] == 880
        await h.app._set_dialogue_lighting_phase(h.state.session_id, 'listening')
        assert h.app.led.effect_snapshot()['breathing_phase_ms'] == 2500
        assert ('lighting.breathing_phase_ms', 2500) in controls.captured
    finally:
        h.app.led.cancel_effects()
        await h.close()
        await h.app.shutdown_identity()
