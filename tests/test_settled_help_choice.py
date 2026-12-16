"""Quiet Home 5 only asks; 5 then 7 opens the existing local alert."""
import asyncio

import pytest

from app.foundation.input_adapters import KeyboardHIDInputAdapter, NormalizedInputEvent
from test_hid_dispatch_races import settle_physical_inputs
from test_panel_session_actions import PanelStand
from test_settled_local_relift import alarm, changes


@pytest.mark.asyncio
@pytest.mark.parametrize('confirm', [False, True])
async def test_quiet_help_choice_survives_duplicate_down_until_real_handset_return(tmp_path, confirm):
    h = PanelStand(tmp_path, identity=False)
    owner, clock = h.stand, h.harness.clock
    owner._admits_physical_users = lambda: True
    owner._physical_loop = asyncio.get_running_loop()
    owner._hid_generation = 3
    keys = KeyboardHIDInputAdapter('/synthetic-only', lambda e: owner._on_physical_input(e, 3))
    keys._known_levels.add(57)
    keys._pressed.add(57)

    async def edge(key, down):
        keys.feed_key(key + 1 if key else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(owner)

    async def tap(key, duration=.08):
        await edge(key, True)
        target = clock.now() + duration
        while clock.now() < target - 1e-8:
            clock.advance(min(.05, target - clock.now()))
            await h.app.expire_identity_leases()
            h.app.led.advance_effects(clock.now())
            await h.app.flush_welcome_timers()
            await h.app.flush_silent_hold_timers()
            await h.app.flush_game_timers()
        await edge(key, False)

    try:
        await tap(6, 5.2)
        assert h.state.mode == 'menu_ready'
        await tap(5)
        first = h.state
        assert first.mode == 'wellbeing_check' and first.handset == 'down'
        assert alarm(owner) is None and not changes(owner)
        if confirm:
            await tap(7)
        active = alarm(owner)
        if confirm:
            assert first.mode == 'safety_stop' and active['kind'] == 'help_requested'
            assert active['adult_acknowledged'] is active['delivery_confirmed'] is False
            appeared = ('alert_opened', 'help_requested', active['episode'])
            ended = ('alert_ended', 'help_requested', active['episode'])
        else:
            assert active is None
        await edge(0, True)  # Handset already down.
        owner._on_physical_input(NormalizedInputEvent('SpacePressed', {}), 2)
        await settle_physical_inputs(owner)
        assert h.state is first and first.handset == 'down'
        assert alarm(owner) == active
        await edge(0, False)
        assert h.state is first and first.handset == 'up'
        assert first.mode == ('safety_stop' if confirm else 'wellbeing_check')
        assert alarm(owner) == active
        assert changes(owner) == ([appeared] if confirm else [])
        await edge(0, True)
        assert h.state is None and alarm(owner) is None
        assert changes(owner) == ([appeared, ended] if confirm else [])
        await edge(0, False)
        assert h.state is not None and h.state is not first
        assert h.state.mode == 'voice_welcome' and h.state.handset == 'up'
        assert h.state.safety_severity == 'none' and not h.state.support_alert_kind
        assert changes(owner) == ([appeared, ended] if confirm else [])
    finally:
        await h.close()
