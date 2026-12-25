"""A genuine owned spoken reward must not swallow the next visual/input cue.

Real canonical application and UART encoder, synthetic clock and mock PCM.
"""
from contextlib import asynccontextmanager

import pytest
from test_owned_sequence_game import sequence_game
from app.foundation.game_engine import next_deadline, game_answer_buttons, DEMONSTRATION_LEAD_IN_S
from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput
from app.foundation.stand import UARTLEDController
from test_lighting_scenario_wire import Wire
from test_quiet_game_continuity import fills, digits


@asynccontextmanager
async def praise_owner(sequence_game,protocol,band):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    wire=Wire();serial=SerialLightingAdapter('/synthetic-only',transport=wire,digit_mode=protocol);serial.open()
    output=PhysicalLightingOutput(serial)
    app.led=UARTLEDController(None,output=output,monotonic_now=lambda:clock[0],background_scheduler=False)
    try:
        await send('HandsetLifted')
        state=app.canonical_runtime.sessions['sequence']; state.age_band=band
        await choose(seed=20)
        state=app.canonical_runtime.sessions['sequence']
        await terminal(); await terminal()
        pattern=state.game_engine_state.pattern
        for _ in range(1+2*len(pattern)): await tick()
        assert state.active_audio_id=='PHRASE_042'
        await terminal()
        for b in pattern:
            p=await send('ButtonPressed',b); clock[0]+=.06
            q=await send('ButtonReleased',b)
        assert (q if b==7 else p)['reason']=='game_progress'
        assert state.active_audio_id=='GAME_PRAISE' and state.playback_lease
        owner=dict(app._active_audio['sequence'])
        assert owner['content_id']=='GAME_PRAISE'
        await send('AudioStarted', **owner,response_id=owner['content_id'])
        assert state.active_audio_id=='GAME_PRAISE' and state.playback_lease==owner['playback_lease']
        assert state.game_engine_state.round==1 and state.game_engine_state.phase=='demonstrate'
        assert state.game_engine_state.demonstration_index==-1
        output.flush()
        yield state,owner,wire,output
    finally:
        output.close();serial.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('band',['1-3','6-7'])
@pytest.mark.parametrize('delay,terminal_kind',[(.01,'AudioCompleted'),(3.2,'AudioCompleted'),(3.2,'AudioFailed')])
async def test_owned_praise_waits_for_matching_disposition_and_the_real_input_cue(sequence_game,protocol,band,delay,terminal_kind):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    async with praise_owner(sequence_game,protocol,band) as (state,owner,wire,output):
        engine=state.game_engine_state; pattern=engine.pattern; original_due=next_deadline(engine)
        assert engine.age_band==band
        assert 'sequence' not in app._game_timer_scopes
        clock[0]+=delay
        app.led.advance_effects(clock[0],force=True);output.flush()
        assert await app.flush_game_timers()==[]
        assert state.game_engine_state.demonstration_index==-1
        assert state.game_engine_state.run_id==engine.run_id
        assert state.active_audio_id=='GAME_PRAISE'
        if delay>1: assert not fills(wire) and not digits(wire)
        await terminal(owner={**owner,'playback_lease':'stale-reward-lease'})
        assert state.active_audio_id=='GAME_PRAISE' and state.playback_lease==owner['playback_lease']
        assert 'sequence' not in app._game_timer_scopes
        timestamp=clock[0]
        if terminal_kind=='AudioFailed':
            await send(terminal_kind,**owner,response_id=owner['content_id'],error_code='synthetic_playback_failure')
        else:
            await terminal(owner=owner)
        assert state.active_audio_id is None and state.game_engine_state.pattern==pattern
        assert state.game_engine_state.round==1
        due=next_deadline(state.game_engine_state)
        assert due==pytest.approx(max(original_due,timestamp+DEMONSTRATION_LEAD_IN_S))
        scope=app._game_timer_scopes['sequence']
        await terminal(owner=owner)  # duplicate natural terminal cannot restart the demo
        assert app._game_timer_scopes['sequence']==scope
        clock[0]=due-.002
        app.led.advance_effects(clock[0],force=True);output.flush()
        assert await app.flush_game_timers()==[] and not fills(wire) and not digits(wire)
        for b in pattern:
            await tick();output.flush()
            assert fills(wire)=={b} and not digits(wire)
            await tick();output.flush()
            assert not fills(wire) and not digits(wire)
        await tick();output.flush()
        assert state.game_engine_state.phase=='playing' and state.game_engine_state.answer_index==0
        assert fills(wire)==set(game_answer_buttons(state.game_engine_state))
        cue=dict(app._active_audio['sequence'])
        assert state.active_audio_id=='PHRASE_042' and cue['content_id']=='PHRASE_042'
        assert cue['playback_lease']!=owner['playback_lease']
        await terminal(owner=owner)
        assert app._active_audio['sequence']['playback_lease']==cue['playback_lease']
        await terminal(owner=cue)
        assert state.active_audio_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('handoff',['onhook','back','urgent'])
async def test_praise_pending_never_blocks_new_physical_or_safety_owner(sequence_game,protocol,handoff):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    async with praise_owner(sequence_game,protocol,'6-7') as (state,owner,wire,output):
        run=state.game_engine_state.run_id; clock[0]+=3.2
        app.led.advance_effects(clock[0],force=True);output.flush()
        assert await app.flush_game_timers()==[]
        if handoff=='onhook':
            now=clock[0];await send('HandsetPlaced')
            assert state.handset=='down' and state.game_engine_state.run_id==run
            assert state.active_audio_id is None
            assert next_deadline(state.game_engine_state)==pytest.approx(now+DEMONSTRATION_LEAD_IN_S)
            scope=app._game_timer_scopes['sequence']
            await terminal(owner=owner)
            assert app._game_timer_scopes['sequence']==scope
            for b in state.game_engine_state.pattern:
                await tick();output.flush(); assert fills(wire)=={b}
                await tick();output.flush(); assert not fills(wire)
            await tick();output.flush()
            assert state.game_engine_state.phase=='playing' and state.active_audio_id is None
        elif handoff=='back':
            result=await send('ButtonPressed',7)
            assert result['reason']=='game_exit_pending'
            for _ in range(8):
                if state.mode!='game_active':break
                await tick()
            assert state.mode=='game_menu' and state.game_engine_state is None
            lease=state.playback_lease
            await terminal(owner=owner)
            assert state.mode=='game_menu' and state.playback_lease==lease
            assert 'sequence' not in app._game_timer_scopes
        else:
            await send('SpeechReceived',text='Мне трудно дышать')
            assert state.mode=='safety_stop' and state.support_alert_kind=='urgent_safety'
            assert 'sequence' not in app._game_timer_scopes
            lease=state.playback_lease
            await terminal(owner=owner)
            assert state.mode=='safety_stop' and state.playback_lease==lease
            assert 'sequence' not in app._game_timer_scopes
