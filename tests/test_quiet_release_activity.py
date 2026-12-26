"""Actual short-seven reply is a genuine engagement boundary; synthetic only."""
import pytest
from app.foundation.input_adapters import NormalizedInputEvent
from test_hid_dispatch_races import settle_physical_inputs
from test_quiet_game_continuity import choose
from test_quiet_game_feedback_owner import phone
from test_quiet_pair_seven_anchor import _next_seven_pair
pytestmark=pytest.mark.asyncio

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('kind',['accepted','cancelled','stale'])
@pytest.mark.parametrize('complete',[False,True])
async def test_short_seven_real_pair_commit_renews_wait_only_if_accepted(protocol,kind,complete):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band='6-7';await choose(4,tap,advance)
        before,partner=await _next_seven_pair(state,edge,advance,tap,'find_pair')
        if complete:
            p,_=await tap(partner);assert p['reason']=='game_pair_partial'
        app=h.stand.application;owner=app._engagement_owners['stand']
        nonce,deadline=owner['nonce'],owner['deadline']
        h.clock.advance(deadline-h.clock.now()-.40);await app.flush_game_timers()
        assert state().mode=='game_active' and state().game_engine_state.round==before.round
        assert app._engagement_owners['stand']['nonce']==nonce
        old=await edge(7,True);assert old['reason']=='game_exit_pending'
        await advance(.12);assert h.clock.now()<deadline
        assert app._engagement_owners['stand']['nonce']==nonce, 'pending exit is not accepted gameplay'
        if kind=='accepted':
            r=await edge(7,False);assert r['reason']==('game_progress' if complete else 'game_pair_partial')
            assert state().game_engine_state.round==before.round+int(complete)
            if not complete:assert state().game_engine_state.found==(7,)
            new=app._engagement_owners['stand']
            if new['nonce']==nonce:
                h.clock.advance(deadline-h.clock.now()+.001)
                result=await app.expire_engagement_sessions()
                pytest.fail(f'Accepted seven answer did not renew waiting: previous deadline expired with {[x["reason"] for x in result]} and mode {state().mode}')
            assert new['deadline']>=h.clock.now()+119.99
            h.clock.advance(deadline-h.clock.now()+.001)
            assert await app.expire_engagement_sessions()==[]
            assert state().mode=='game_active' and state().interaction_open
            await silence()
        else:
            h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':7,'cancelled':True},
                'hid',h.clock.now()),0 if kind=='stale' else 1)
            await settle_physical_inputs(h.stand);await advance(.03)
            assert state().game_engine_state.round==before.round
            assert app._engagement_owners['stand']['nonce']==nonce and app._engagement_owners['stand']['deadline']==deadline

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_duplicate_found_seven_is_not_new_progress_or_engagement(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band='6-7';await choose(4,tap,advance)
        before,partner=await _next_seven_pair(state,edge,advance,tap,'find_pair')
        _,r=await tap(7);assert r['reason']=='game_pair_partial'
        assert state().game_engine_state.found==(7,)
        app=h.stand.application;owner=app._engagement_owners['stand'];nonce=owner['nonce'];deadline=owner['deadline']
        await advance(.18);_,r=await tap(7);assert r['reason']=='game_pair_already_collected'
        assert state().game_engine_state.found==(7,) and state().game_engine_state.round==before.round
        assert app._engagement_owners['stand']['nonce']==nonce and app._engagement_owners['stand']['deadline']==deadline
        assert (await tap(partner))[0]['reason']=='game_progress'
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_actual_sequence_seven_partial_renews_wait_without_replacing_pattern(protocol,monkeypatch):
    import uuid
    from dataclasses import replace
    from app.foundation.game_engine import begin_demonstration,start
    base=start('repeat_pattern',sequence=0,now=0,selection_button=3,age_band='4-5',immersive=True,quiet_start=True)
    seed=next(i for i in range(200) if begin_demonstration(replace(base,seed=i),0).pattern[0]==7)
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band='4-5';actual=uuid.uuid4
        with monkeypatch.context() as m:
            m.setattr(uuid,'uuid4',lambda:uuid.UUID(int=(actual().int>>64<<64)|seed))
            await choose(3,tap,advance)
        for _ in range(40):
            if state().game_engine_state.phase=='playing':break
            await advance(.10)
        before=state().game_engine_state;assert before.phase=='playing' and before.pattern[0]==7
        app=h.stand.application;owner=app._engagement_owners['stand'];nonce=owner['nonce']
        await edge(7,True);await advance(.12)
        assert app._engagement_owners['stand']['nonce']==nonce
        r=await edge(7,False);assert r['reason']=='game_sequence_partial'
        e=state().game_engine_state
        assert e.run_id==before.run_id and e.pattern==before.pattern and e.round==before.round and e.answer_index==1
        assert app._engagement_owners['stand']['nonce']!=nonce
        assert app._engagement_owners['stand']['deadline']>=h.clock.now()+119.99
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_actual_extra_release_chord_commit_at_old_deadline_renews_existing_wait(protocol):
    from test_quiet_chord_extra_release import triple
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance);await advance(.55)
        before,a,b=await triple(state,edge,advance,3)
        app=h.stand.application;owner=app._engagement_owners['stand']
        nonce,deadline=owner['nonce'],owner['deadline']
        h.clock.advance(deadline-h.clock.now()-.15);await app.flush_game_timers()
        assert state().game_engine_state.round==before.round
        r=await edge(3,False);assert r['reason']=='game_progress'
        assert state().game_engine_state.round==before.round+1
        assert app._engagement_owners['stand']['nonce']!=nonce
        h.clock.advance(deadline-h.clock.now()+.001)
        assert await app.expire_engagement_sessions()==[]
        assert state().mode=='game_active'
        await edge(a,False);await advance(.08);await edge(b,False)
        await silence()
