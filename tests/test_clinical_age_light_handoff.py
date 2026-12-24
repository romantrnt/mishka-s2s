"""Canonical button edge to firmware frames. No real I/O or visitor data."""
from __future__ import annotations

import asyncio
import pytest

from app.foundation.lighting import BUTTON_FILL_ELEMENTS, EXHIBITION_WAVE_STAGE_MS
from clinical_menu_guide_helpers import complete, playback_started, sync_sequence
from test_onboarding_age_wire_frame import (
    FILLS, detach, install, instrument, name_capture, prep, settled_digits, tones,
)

@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
async def test_age_four_bounded_ack_and_full_closing_wire(proto, tones):
    async with name_capture(hint=False) as (h, s, _):
        wire, adapter, physical, led, old = install(h, proto)
        release, press = None, None
        try:
            await prep(h,s,True)
            await settled_digits(h,s,led,physical,wire)
            _,_,_,held,release = instrument(h,s,tones)
            sync_sequence(h,s)
            press = asyncio.create_task(h.button(4))
            await asyncio.wait_for(held.wait(),2)
            physical.flush()
            start = h.clock[0]

            def lit_fills():
                return {c for c,v in wire.snapshot().items() if c in FILLS and v}

            assert lit_fills() == {BUTTON_FILL_ELEMENTS[4]}
            # Cold voice renderer remains pending; the age is committed already.
            # The selected age gets a readable acknowledgment, not a latched selection.
            for elapsed in (0.24, 0.60, 2.4):
                h.clock[0] = start + elapsed
                led.advance_effects(h.clock[0])
                physical.flush()
                if elapsed == .24:
                    assert lit_fills() == {BUTTON_FILL_ELEMENTS[4]}
                else:
                    assert lit_fills() == FILLS, (elapsed, lit_fills())
            release.set()
            await asyncio.wait_for(press,3)
            await h.release(4)
            assert h.state.active_audio_id == 'NAME_GREETING'
            await playback_started(h)
            await complete(h,s)
            assert h.state.mode == 'exhibition_onboarding_complete'
            start = h.clock[0]
            for i in range(8):
                h.clock[0] = start + i*EXHIBITION_WAVE_STAGE_MS/1000
                led.advance_effects(h.clock[0])
                physical.flush()
                expected = {BUTTON_FILL_ELEMENTS[i+1]} if i<7 else set()
                assert lit_fills() == expected, (i,lit_fills())
        finally:
            if release:
                release.set()
            if press is not None:
                await asyncio.gather(press,return_exceptions=True)
            detach(h,adapter,physical,led,old)
            await h.app._cleanup_session_resources(h.sid)

@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
@pytest.mark.parametrize("interruption", ["hangup", "new_wave"])
def test_age_ack_never_restores_over_next_owner(proto, interruption):
    from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
    from app.foundation.stand import UARTLEDController
    from test_onboarding_age_wire_frame import Wire

    wire = Wire()
    adapter = SerialLightingAdapter('/synthetic-only', transport=wire, digit_mode=proto)
    adapter.open()
    physical = PhysicalLightingOutput(adapter)
    led = UARTLEDController(None, output=physical, background_scheduler=False)
    try:
        led.start_age_confirmation(4, now=0.)
        physical.flush()
        if interruption == "hangup":
            led.clear_all()
        else:
            led.start_wave(now=.2, groups=((BUTTON_FILL_ELEMENTS[2],),),
                           stage_duration_ms=1000, hold_on_complete=True)
        for t in (.48, .6, 1.4, 3.):
            led.advance_effects(t)
            physical.flush()
            assert {ch for ch,v in wire.snapshot().items() if ch in FILLS and v} == (
                set() if interruption == "hangup" else {BUTTON_FILL_ELEMENTS[2]})
    finally:
        physical.close()
        adapter.close()
