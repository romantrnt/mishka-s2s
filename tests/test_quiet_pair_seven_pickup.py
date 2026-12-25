import pytest
from test_quiet_pair_seven_anchor import _next_seven_pair
from test_quiet_game_continuity import choose, digits
from test_quiet_game_feedback_owner import phone
from app.foundation.game_engine import desired_buttons
from app.foundation.input_adapters import NormalizedInputEvent
from test_hid_dispatch_races import settle_physical_inputs

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('runtime',['clinical','exhibition'])
async def test_real_pickup_during_first_seven_then_cancel_restores_unheld_pair(protocol,runtime):
    async with phone(protocol,runtime_mode=runtime) as (h,wire,state,edge,clock,tap,silence):
        # The repository's synthetic voice fixture exercises ownership only;
        # no device opens, model/network generation, or sound is played.
        from test_voice_game_lighting_ux import StubVoice
        app=h.stand.application
        app.bounded_s2s.tts=app.bounded_s2s.voice=StubVoice()
        app.audio._private_available=lambda: True
        app.audio.play_pcm_owned=lambda *a, **k: None
        state().age_band='6-7'
        await choose(5,tap,clock)
        before,partner=await _next_seven_pair(state,edge,clock,tap,'press_together')
        await edge(7,True);await clock(.08)
        assert digits(wire)=={7}
        await edge(0,False)
        assert state().handset=='up' and state().audio_open
        assert state().game_engine_state.run_id==before.run_id
        app=h.stand.application
        ring=dict(app._active_audio['stand'])
        assert ring['content_id']=='WELCOME_RING' and state().pickup_ring_pending
        old_generation=0
        h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':7,'cancelled':True},'hid',h.clock.now()),old_generation)
        await settle_physical_inputs(h.stand);await clock(.01)
        assert state().game_engine_state.held==(7,) and digits(wire)=={7}
        assert app._active_audio['stand']==ring
        h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':7,'cancelled':True},'hid',h.clock.now()),1)
        await settle_physical_inputs(h.stand); await clock(.01)
        after=state().game_engine_state
        assert after.round==before.round and after.seven_exit_phase=='idle' and not after.down_times
        assert digits(wire)==set()
        assert app._active_audio['stand']==ring and state().pickup_ring_pending
        terminal=await h.audio_completed('WELCOME_RING')
        assert terminal['reason']=='pickup_ring_finished'
        # Observe settled actual pair, not the pickup wave.
        await clock(2.4)
        assert state().game_engine_state.run_id==before.run_id and state().game_engine_state.round==before.round
        assert set(desired_buttons(state().game_engine_state))=={7,partner}
        assert not digits(wire), 'released former anchor must not continue through pickup'

        # Release the stale HID level in the test adapter, then make a new
        # physical contact under the joined (handset-up) game owner.
        await edge(7,False);await clock(.18)
        assert state().game_engine_state.round==before.round
        assert (await edge(7,True))['reason']=='game_exit_pending'
        assert digits(wire)=={7}
        # A retired reader cannot erase this genuine new contact.
        h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':7,'cancelled':True},'hid',h.clock.now()),old_generation)
        await settle_physical_inputs(h.stand);await clock(.06)
        assert state().game_engine_state.held==(7,) and digits(wire)=={7}
        assert (await edge(partner,True))['reason']=='game_progress'
        assert state().game_engine_state.round==before.round+1
        praise=dict(app._active_audio['stand'])
        assert praise['content_id']=='GAME_PRAISE' and praise['playback_lease']!=ring['playback_lease']
        await clock(.08);await edge(partner,False);await edge(7,False)
        assert app._active_audio['stand']==praise
        await h.audio_completed('GAME_PRAISE');await clock(.65)
        assert state().game_engine_state.round==before.round+1 and not digits(wire)
        # Real exhibition hangdown is an actual new visit boundary; clinical
        # keeps the same visual game. Both must retire the old anchor.
        await edge(0,True);await clock(.65)
        if runtime=='exhibition':
            # Exhibition reset destroys the whole session, rather than
            # merely keeping an idle CanonicalState for the retired visitor.
            assert 'stand' not in app.canonical_runtime.sessions
            assert not app._active_audio and not digits(wire)
            await tap(6,5.2);await choose(5,tap,clock);await clock(.55)
            fresh=state().game_engine_state
            assert fresh.run_id!=before.run_id
            assert fresh.round==0 and not digits(wire)
            h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':7,'cancelled':True},'hid',h.clock.now()),old_generation)
            await settle_physical_inputs(h.stand);await clock(.03)
            assert state().game_engine_state==fresh and not digits(wire)
        else:
            assert state().mode=='game_active' and state().game_engine_state.run_id==before.run_id
            assert state().game_engine_state.round==before.round+1 and not digits(wire)
        await silence()
