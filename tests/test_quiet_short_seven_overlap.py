"""Actual synthetic HID->canonical->serial projected quiet target/sequence.
No devices, native audio, user data or real-time waits."""
import pytest
from app.foundation.game_engine import advance, begin_demonstration, start, timer_step
from test_quiet_game_feedback_owner import phone
from test_quiet_game_continuity import fills

async def _watch(state, clock):
    for _ in range(160):
        if state().game_engine_state.phase == 'playing':
            return
        await clock(.07)
    pytest.fail('actual sequence demonstration did not finish')

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('slot',[2,3])
async def test_quiet_correct_last_seven_short_overlap_counts_once_without_exit(protocol,slot):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band='6-7'
        await tap(1)
        await clock(.20)
        state().game_entry_seed=20
        assert (await tap(slot))[0]['reason']=='game_started'
        await _watch(state,clock)
        s=state().game_engine_state
        if slot==3:
            assert s.pattern==(6,7)
        else:
            for n in range(1,6):
                assert state().game_engine_state.target==n
                await tap(n)
            assert state().game_engine_state.target==6
        before=state().game_engine_state
        first=await edge(6,True)
        assert first['reason']==('game_sequence_partial' if slot==3 else 'game_progress')
        admitted=state().game_engine_state
        assert admitted.held==(6,)
        assert admitted.answer_index==1 if slot==3 else admitted.target==7
        assert (await edge(7,True))['reason']=='game_held'
        assert state().game_engine_state.seven_exit_phase=='idle'
        await clock(.09)
        await edge(6,False)
        done=await edge(7,False)
        assert done['reason']=='game_progress'
        after=state().game_engine_state
        assert after.run_id==before.run_id and after.round==admitted.round+1 and after.held==()
        assert state().mode=='game_active' and after.seven_exit_phase=='idle'
        if slot==2:
            await clock(.40)
            assert fills(wire)=={state().game_engine_state.target}
        else:
            assert after.phase=='demonstrate' and not after.demonstration_on
            await clock(.32)
            assert not state().game_engine_state.demonstration_on
            await clock(.52)
            current=state().game_engine_state
            assert current.demonstration_on and fills(wire)=={current.pattern[current.demonstration_index]}
        assert state().game_engine_state.round==after.round
        await silence()

def _edge(s,kind,b,t,**kwargs):
    return advance(s,edge=kind,button=b,sequence=s.last_sequence+1,now=t,**kwargs)

@pytest.mark.asyncio
async def test_real_gate_denied_release_retires_pending_short_answer_without_scoring():
    async with phone('fill_color') as (h,wire,state,edge,clock,tap,silence):
        state().age_band='6-7'
        await tap(1); await clock(.20); state().game_entry_seed=20
        await tap(3); await _watch(state,clock)
        assert state().game_engine_state.pattern==(6,7)
        await edge(6,True); await edge(7,True)
        assert state().game_engine_state.seven_overlap_answer is not None
        h.stand._admits_physical_users=lambda:False
        retired=await edge(6,False)
        assert retired['reason']=='runtime_unavailable' and retired['button_release_retired'] is True
        assert state().game_engine_state.seven_overlap_answer is None
        h.stand._admits_physical_users=lambda:True
        await clock(.09)
        done=await edge(7,False)
        assert done['reason']=='game_released'
        assert state().game_engine_state.round==0 and state().game_engine_state.answer_index==1
        await silence()

def _sequence():
    s=begin_demonstration(start('repeat_pattern', now=0.,sequence=0,selection_button=0,age_band='6-7',
                                immersive=True,quiet_start=True,seed=20),0.)
    while s.phase=='demonstrate':
        s=timer_step(s,s.demonstration_deadline).state
    assert s.pattern==(6,7)
    s=_edge(s,'ButtonPressed',6,s.last_time+.1).state
    return s

@pytest.mark.parametrize('bad',['long','cancelled','unowned','paused','third'])
def test_overlap_receipt_only_short_same_current_unpaused_accepted_contact(bad):
    s=_sequence();started=s.last_time+.07
    s=_edge(s,'ButtonPressed',7,started,allow_short_seven_overlap=True).state
    assert s.seven_exit_phase=='idle' and s.answer_index==1
    if bad=='third':
        s=_edge(s,'ButtonPressed',4,started+.03).state
    r=_edge(s,'ButtonReleased',7,started+(1.6 if bad=='long' else .12),
            allow_short_seven_overlap=bad!='unowned',cancelled=bad=='cancelled',paused=bad=='paused')
    assert r.status!='progress' and r.status!='exit_requested' and r.state.round==0 and r.state.seven_overlap_answer is None

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_passive_reminder_inherited_key_cannot_authorize_short_seven_overlap(protocol):
    async with phone(protocol) as (h,wire,state,edge,clock,tap,silence):
        state().age_band='6-7'
        await tap(1); await clock(.20); state().game_entry_seed=20
        await tap(3); await _watch(state,clock)
        assert state().game_engine_state.pattern==(6,7)
        await tap(6)
        before=state().game_engine_state
        assert before.answer_index==1 and before.held==() and before.hint_deadline is not None
        await clock(before.hint_deadline-h.clock.now()+.02)
        reminded=state().game_engine_state
        assert reminded.phase=='demonstrate' and reminded.demonstration_resume_index==1
        await edge(6,True)  # Newly held during a reminder, not the accepted first answer.
        await _watch(state,clock)
        current=state().game_engine_state
        assert current.answer_index==1 and current.held==(6,) and current.down_times==()
        await edge(7,True); await clock(.08)
        result=await edge(7,False)
        assert result['reason']=='game_released'
        assert state().game_engine_state.round==before.round and state().game_engine_state.answer_index==1
        await edge(6,False)
        await clock(.10)  # A genuinely fresh tap, beyond the 35 ms native debounce.
        press, release=await tap(7)
        assert press['reason']=='game_exit_pending' and release['reason']=='game_progress'
        assert state().game_engine_state.round==before.round+1
        await silence()
