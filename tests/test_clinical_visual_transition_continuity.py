"""Meaningful, pace-preserving light targets on the native HID/UART route.

These are host CSV/fade-command assertions, not claims about optical hardware.
"""
import pytest
from app.foundation.game_engine import desired_buttons
from app.foundation.lighting import (
    BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS, PICTOGRAM_ELEMENTS,
    LIGHTING_ELEMENT_IDS, LightingCommand, PhysicalLightingOutput,
    SerialLightingAdapter, ExhibitionLightingEngine, READINESS_WAVE_GROUPS,
)
from test_quiet_game_feedback_owner import phone
from test_quiet_game_continuity import choose, fills, digits, levels
from test_lighting_scenario_wire import Wire


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('slot', [2, 4, 5])
async def test_quiet_success_never_replaces_next_real_answers_with_neighbouring_fills(protocol, slot):
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        state().age_band = '1-3'
        await choose(slot, tap, advance)
        targets = desired_buttons(state().game_engine_state)
        if slot == 2:
            result = await edge(targets[0], True)
        elif slot == 4:
            await tap(targets[0])
            result = await edge(targets[1], True)
        else:
            await edge(targets[0], True)
            result = await edge(targets[1], True)
        assert result['reason'] == 'game_progress'
        next_targets = set(desired_buttons(state().game_engine_state))
        assert next_targets
        # Observe the actual wire immediately and across the full four-frame acknowledgement.
        for dt in (0., .079, .002, .079, .002, .079, .002):
            if dt: await advance(dt)
            assert fills(wire) == next_targets, (slot, dt, fills(wire), next_targets)
            assert not ({5, 16} & {ch for ch, level in levels(wire).items() if level})
            await silence()
        await advance(.25)
        assert fills(wire) == next_targets
        assert not digits(wire)


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_find_pair_retry_keeps_collected_digit_and_never_illuminates_wrong_target(protocol):
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        state().age_band = '1-3'
        await choose(4, tap, advance)
        targets = tuple(desired_buttons(state().game_engine_state))
        await tap(targets[0])
        remaining = set(desired_buttons(state().game_engine_state))
        wrong = next(b for b in range(1,5) if b not in targets)
        result = await edge(wrong,True)
        assert result['reason']=='game_retry'
        assert fills(wire)==remaining and digits(wire)=={targets[0]}
        # A gentle retry may briefly dim only the remaining target. No wrong fill,
        # fake found numeral, compensation channel or phantom answer can appear.
        for _ in range(8):
            await advance(.045)
            assert fills(wire) <= remaining
            assert digits(wire)=={targets[0]}
            assert not ({5,16} & {ch for ch, level in levels(wire).items() if level})
        await edge(wrong,False)
        await advance(.2)
        assert fills(wire)==remaining and digits(wire)=={targets[0]}
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_clinical_silent_hold_and_chooser_have_no_instant_lit_channel(protocol):
    async with phone(protocol) as (_, wire, state, edge, advance, tap, silence):
        # The whole first physical hold and root entry occurred before fixture yield.
        lit = [tuple(map(int,line.split(b','))) for line in wire.lines if int(line.split(b',')[1])]
        assert lit and all(duration > 0 for _,_,duration in lit), lit
        cursor=len(wire.lines)
        await tap(1) # ordinary quiet game chooser
        lit = [tuple(map(int,line.split(b','))) for line in wire.lines[cursor:] if int(line.split(b',')[1])]
        assert lit and all(duration > 0 for _,_,duration in lit), lit
        await silence()


@pytest.mark.parametrize('protocol',['legacy','fill_color'])
def test_handset_join_preserves_existing_per_channel_fade_and_follow_policy(protocol):
    wire = Wire(); serial=SerialLightingAdapter('/synthetic-only',transport=wire,digit_mode=protocol);serial.open()
    output=PhysicalLightingOutput(serial)
    clock=[100.]
    try:
        effect=ExhibitionLightingEngine(output,monotonic_now=lambda:clock[0],background_scheduler=False)
        frame=tuple(LightingCommand(ch,int(ch in (13,3,14,12)),140,follow_fill=ch not in (2,4)) for ch in LIGHTING_ELEMENT_IDS)
        output.set_elements(frame);output.flush()
        baseline=levels(wire)
        effect.start_pickup(now=clock[0],keep_controls=True);output.flush()
        current=levels(wire)
        assert all(current[ch]==baseline[ch] for ch in LIGHTING_ELEMENT_IDS if ch!=PICTOGRAM_ELEMENTS[6]), (baseline,current)
        assert {c.element_id:c for c in output.desired_frame()}[14]==frame[14]
        clock[0]+=.36;effect.advance(clock[0]);output.flush()
        assert levels(wire)==baseline
        assert output.desired_frame()==frame
    finally:
        output.close();serial.close()


@pytest.mark.asyncio
async def test_delayed_physical_event_starts_visual_wave_at_actual_emission():
    from app.foundation.config import Settings
    from app.foundation.simulator import SimulatorAcceptanceHarness
    from app.foundation.domain import Event
    h=SimulatorAcceptanceHarness(Settings(profile='mock',runtime_mode='clinical',hardware_mode='simulator',content_root='content'))
    app=h.stand.application; led=app.led.exhibition_effects
    try:
        h.clock.advance(1.)
        # Event was accepted from an older real edge; visual time must not be
        # consumed before its very first physical frame is even submitted.
        now=h.clock.now()
        result=await app.receive_async(Event('HandsetLifted','stand',1,now-.5,'simulator',{},'delayed',now-.5))
        assert result['reason']=='exhibition_handset_lifted'
        assert led.started_at_monotonic == now
        assert set(int(k) for k,v in led.output.snapshot().items() if v)==set(READINESS_WAVE_GROUPS[0])
        led.advance(now+.115)
        assert led.wave_stage==0
        led.advance(now+.121)
        assert led.wave_stage==1
    finally:
        await h.stand.aclose()
