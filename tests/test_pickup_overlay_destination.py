"""Pickup is an overlay, not an owner of a future game/speech frame."""
import asyncio
import pytest

from app.foundation.lighting import BUTTON_FILL_ELEMENTS, ExhibitionLightingEngine, FakeLightingOutput
from app.foundation.lighting import LightingCommand, LIGHTING_ELEMENT_IDS

def pair(engine, now, keys, phase):
    engine.start_breathing(now=now, elements=tuple(BUTTON_FILL_ELEMENTS[k] for k in keys),
                           phase=phase, phase_duration_ms=1000, follow_fill=False)

@pytest.fixture(params=["legacy", "fill_color"])
def firmware(request):
    from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
    from test_onboarding_age_wire_frame import Wire
    wire = Wire()
    adapter = SerialLightingAdapter('/synthetic-only', transport=wire, digit_mode=request.param)
    adapter.open()
    output = PhysicalLightingOutput(adapter)
    try:
        yield output, wire
    finally:
        output.close()
        adapter.close()

@pytest.mark.parametrize("destination", ["speech", "next_pair", "direct"])
def test_game_moves_on_during_handset_animation(destination, firmware):
    clock = [4.]
    output, wire = firmware
    engine = ExhibitionLightingEngine(output, monotonic_now=lambda: clock[0], background_scheduler=False)
    pair(engine, clock[0], [1,2], "press_together")
    output.flush()
    engine.start_pickup(now=clock[0], keep_controls=True)
    clock[0] += .14
    engine.advance()
    keys = [4,5]
    channels = tuple(BUTTON_FILL_ELEMENTS[k] for k in keys)
    if destination == "speech":
        engine.set_steady(now=clock[0], elements=channels, phase="speech")
    elif destination == "next_pair":
        pair(engine,clock[0],keys,"press_together")
    else:
        engine.cancel_effects(clear=False)
        engine.set_targets(tuple(LightingCommand(c,int(c in channels),160,follow_fill=False)
                                 for c in LIGHTING_ELEMENT_IDS))
    clock[0] += .24
    engine.advance()
    output.flush()
    assert not engine.pickup_active
    assert {ch for ch,v in wire.snapshot().items() if v} == set(channels)
    if destination == "next_pair":
        clock[0] += 1.
        engine.advance()
        output.flush()
        assert not any(wire.snapshot().values())

@pytest.mark.asyncio
async def test_real_scheduler_finishes_pickup_when_new_scene_is_steady():
    output = FakeLightingOutput()
    engine = ExhibitionLightingEngine(output, background_scheduler=True)
    try:
        pair(engine,engine.monotonic_now(),[1,2],"press_together")
        engine.start_pickup(now=engine.monotonic_now(), keep_controls=True)
        engine.set_steady(elements=(BUTTON_FILL_ELEMENTS[4],), phase="speech")
        # No manual advance: the actual production scheduler owns the handoff.
        async with asyncio.timeout(2.):
            while engine.pickup_active:
                await asyncio.sleep(.02)
        assert [int(k) for k,v in output.snapshot().items() if v] == [BUTTON_FILL_ELEMENTS[4]]
    finally:
        engine.cancel_effects(clear=True)
