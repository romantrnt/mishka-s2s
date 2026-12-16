"""Name entry has ambient light and any fresh key skips only the name."""
import pytest
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS
from test_panel_session_actions import PanelStand

async def name_step(h,phase):
    await h.simulator.action({'action':'handset','state':'up'})
    await h.harness.advance(5)
    assert h.state.mode=='exhibition_name_question' and h.state.active_audio_id=='PHRASE_099'
    if phase!='asking':
        await h.done()
        assert not h.state.active_audio_id
        await h.harness.advance(5.01)
        await h.app.flush_dialogue_hints()
        assert h.state.active_audio_id=='NAME_BUTTON_HINT'
    if phase=='listening': await h.done()
    assert h.state.mode==('exhibition_name_question' if phase=='asking' else 'exhibition_name_capture')

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['asking','hint','listening'])
@pytest.mark.parametrize('button',range(1,8))
async def test_any_key_skips_name_once_and_same_gesture_never_answers_age(tmp_path,phase,button):
    h=PanelStand(tmp_path)
    try:
        await name_step(h,phase)
        lights=h.app.led.exhibition_effects
        assert lights.effect=='breathing'
        assert lights._breathing_elements==frozenset(BUTTON_FILL_ELEMENTS.values())
        assert not lights._breathing_base_elements
        assert all(not h.app.led.output.snapshot()[str(BUTTON_DIGIT_ELEMENTS[b][1])]
                   for b in range(1,8))
        old=dict(h.app._active_audio.get('stand') or {})
        result=await h.edge(button)
        assert result['reason']=='exhibition_name_skipped_to_age'
        assert h.state.mode=='exhibition_age_prompt' and h.state.active_audio_id=='PHRASE_108'
        assert h.state.age_years is None and not h.state.onboarding_name_collected
        assert h.state.pending_name is None and h.state.display_name is None
        for press in ['press','hold','long_hold']:
            await h.simulator.action({'action':'button','button_id':button,'press':press,'duration_ms':1200})
            assert h.state.mode=='exhibition_age_prompt' and h.state.age_years is None
        if old:
            await h.done(old)
            assert h.state.active_audio_id=='PHRASE_108'
        await h.edge(button,'release')
        assert h.state.age_years is None
        await h.key(button)
        assert h.state.age_years==button and h.state.mode=='exhibition_age_complete'
        assert not any(item.get('kind')=='name' for item in h.state.dialogue_memory.bounded_turns)
    finally: await h.close()

@pytest.mark.asyncio
async def test_name_hint_keeps_the_same_ambient_breathing_cycle(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await name_step(h,'asking')
        lights=h.app.led.exhibition_effects
        began=lights.started_at_monotonic
        await h.harness.advance(.3)
        await h.done()
        assert lights.started_at_monotonic==began and lights.effect=='breathing'
        await h.harness.advance(5.01)
        await h.app.flush_dialogue_hints()
        assert h.state.active_audio_id=='NAME_BUTTON_HINT'
        assert lights.started_at_monotonic==began and lights.effect=='breathing'
        await h.done()
        assert lights.started_at_monotonic==began and h.state.active_audio_id is None
    finally: await h.close()
