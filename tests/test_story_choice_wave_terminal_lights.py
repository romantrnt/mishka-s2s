"""Actual story completion and fake UART with callback scheduling decoupled."""
import pytest
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
from test_clinical_story_audio_recovery import start
from test_pickup_owner_page_two import phone, lease

@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy","fill_color"])
@pytest.mark.parametrize("exit_kind", ["finished","back"])
async def test_story_offered_digits_do_not_disappear_before_menu_handoff(protocol,exit_kind,tmp_path):
    async with phone(tmp_path) as (h,tap,edge,advance,_):
        output=h.app.led.output
        output.adapter.digit_mode=protocol
        await start(h,tap,edge)
        if exit_kind=="finished":
            await h.done()
        else:
            await tap(7)
        assert h.state.mode=="fixed_story_choice_wave"
        assert h.state.active_audio_id=="PHRASE_066"
        chosen=lease(h)
        led=h.app.led.exhibition_effects
        items=h.state.scene_menu_descriptor["items"]
        digits={BUTTON_DIGIT_ELEMENTS[item["slot"]][1] for item in items}
        assert digits and led.effect=="wave"
        # Deliberately keep the independently scheduled application event
        # pending. Firmware targets must remain useful at the end of the
        # visual wave, not disappear until the delayed handoff callback.
        await advance(len(items)*led._wave_stage_ms/1000+.1)
        assert h.state.mode=="fixed_story_choice_wave" and lease(h)==chosen
        assert {ch for ch,v in enumerate(output.adapter.known_wire_targets()) if v}==digits
        await advance(.8)
        assert {ch for ch,v in enumerate(output.adapter.known_wire_targets()) if v}==digits
        await edge(0,True)
        await advance(.3)
        assert not any(output.adapter.known_wire_targets())
