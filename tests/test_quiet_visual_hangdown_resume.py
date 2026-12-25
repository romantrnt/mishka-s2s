"""Clinical visual game continues after genuinely retiring audible continuation."""
import pytest
from app.foundation.game_engine import desired_buttons
from app.foundation.domain import Event
from test_quiet_game_continuity import choose, fills
from test_quiet_game_feedback_owner import phone
from test_voice_game_lighting_ux import StubVoice

pytestmark=pytest.mark.asyncio

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('slot',[2,4,5])
@pytest.mark.parametrize('failed',[False,True])
async def test_quiet_visual_hangdown_during_actual_owned_back_continuation(protocol,slot,failed):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        app=h.stand.application
        app.bounded_s2s.tts=app.bounded_s2s.voice=StubVoice()
        app.audio._private_available=lambda:True
        app.audio.play_pcm_owned=lambda *a,**k:None
        state().age_band='1-3';await choose(slot,tap,advance);await advance(.55)
        initial=state().game_engine_state
        if slot==4:
            target=desired_buttons(initial)[0]
            assert (await tap(target))[0]['reason']=='game_pair_partial'
        elif slot==2:
            assert (await tap(desired_buttons(initial)[0]))[0]['reason']=='game_progress'
        else:
            a,b=desired_buttons(initial)
            await edge(a,True);await advance(.08);assert (await edge(b,True))['reason']=='game_progress'
            await advance(.08);await edge(a,False);await advance(.08);await edge(b,False)
        await advance(.65)
        before=state().game_engine_state
        assert before.run_id==initial.run_id and before.phase=='playing'
        await edge(0,False)
        assert state().audio_open and state().game_engine_state.run_id==before.run_id
        assert app._active_audio['stand']['content_id']=='WELCOME_RING'
        assert (await h.audio_completed('WELCOME_RING'))['reason']=='pickup_ring_finished'
        await advance(2.4)
        # Actual short Back does not leave; a recognized-but-aborted preview
        # deliberately takes a new owned voice continuation while handset up.
        assert (await edge(7,True))['reason']=='game_exit_pending'
        await advance(.65)
        assert state().game_engine_state.seven_exit_phase=='progress'
        assert (await edge(7,False))['reason']=='game_exit_aborted'
        prompt=dict(app._active_audio['stand'])
        assert prompt['content_id']=='GAME_PROMPT'
        identity=h.audio_identity('GAME_PROMPT')
        if failed:
            for want in ('game_prompt_retried','game_prompt_audio_failed'):
                identity=h.audio_identity('GAME_PROMPT')
                seq=h.stand._audio_event_sequence+1;h.stand._audio_event_sequence=seq;t=h.clock.now()
                r=await app.receive_async(Event('AudioFailed','stand',seq,t,'simulator_audio',
                    {**identity,'error_code':'synthetic_prompt_failed'},f'qa:audio-failed:{seq}',t))
                assert r['reason']==want
        pre=state().game_engine_state
        assert pre.phase=='awaiting_prompt' and state().game_audio_stage==('prompt_failed' if failed else 'prompt')
        assert pre.run_id==before.run_id and pre.round==before.round and pre.found==before.found
        key=desired_buttons(before)[0]
        # A current contact while the audible continuation owned input is
        # physically held but cannot become a gameplay anchor on the handoff.
        assert (await edge(key,True))['reason']=='game_prompt_waiting'
        await advance(.08)
        assert state().game_engine_state.round==pre.round and key in state().game_engine_state.held
        assert not state().game_engine_state.down_times
        # Actual handset return legitimately cancels that audio producer;
        # the same visual puzzle must become playable, not wait forever for
        # its now-revoked speech terminal.
        r=await edge(0,True);assert r['reason']=='handset_down'
        await advance(.15)
        assert not app._active_audio and state().handset=='down'
        after=state().game_engine_state
        assert state().mode=='game_active' and after.run_id==pre.run_id and after.round==pre.round
        assert after.found==pre.found and not after.down_times and after.held==(key,)
        assert after.phase=='playing' and state().game_audio_stage=='playing',(after.phase,state().game_audio_stage)
        # The retired audio completion cannot reopen/re-time this visual run.
        old=state().game_engine_state
        await h.audio_completed('GAME_PROMPT',identity=identity)
        assert state().game_engine_state==old and not app._active_audio
        await edge(key,False);await advance(.18)
        assert state().game_engine_state.round==before.round and not state().game_engine_state.held
        # Same real current clue; no fake score and no changed age/puzzle.
        assert desired_buttons(after)==desired_buttons(before)
        if slot in (2,4):
            assert (await tap(desired_buttons(after)[0]))[0]['reason']=='game_progress'
        else:
            a,b=desired_buttons(after)
            await edge(a,True);await advance(.08);assert (await edge(b,True))['reason']=='game_progress'
            await advance(.08);await edge(a,False);await advance(.08);await edge(b,False)
        await advance(.65)
        assert state().game_engine_state.round==before.round+1 and state().game_engine_state.run_id==before.run_id
        await silence()

@pytest.mark.parametrize('slot,game',[(2,'quiz'),(4,'odd_one_out'),(5,'word_game')])
async def test_clinical_hangdown_never_silently_opens_voice_only_question(slot,game):
    from test_game_exit_affordance import GameHarness
    h=GameHarness()
    try:
        await h.start(slot);await h.terminal()
        assert h.state.active_game_id==game and h.state.game_audio_stage=='prompt'
        old=dict(h.app._active_audio[h.sid])
        assert (await h.send('HandsetPlaced'))['reason']=='handset_down'
        assert h.state.mode=='root_menu' and h.state.game_engine_state is None
        assert h.sid not in h.app._active_audio
        await h.terminal('AudioCompleted',old)
        assert h.state.mode=='root_menu' and h.state.game_engine_state is None
    finally:await h.close()
