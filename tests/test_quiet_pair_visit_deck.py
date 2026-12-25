"""Quiet adjacent teaching and stable per-visit pair/chord decks.
Actual simulated HID/serial edges; no physical phone, audio, or visitor records.
"""
from itertools import combinations
import uuid
import pytest
from app.foundation.game_engine import advance, desired_buttons, start
from test_quiet_game_continuity import choose, fills
from test_quiet_game_feedback_owner import phone

ADJACENT = ((1,2), (3,4), (2,3))


def _seed_uuid(monkeypatch, seed):
    real = uuid.uuid4
    monkeypatch.setattr(uuid, 'uuid4', lambda: uuid.UUID(int=(real().int >> 64 << 64) | seed))


def _pure_chord(state, pair):
    for e,b in [('ButtonPressed',pair[0]),('ButtonPressed',pair[1]),
                ('ButtonReleased',pair[0]),('ButtonReleased',pair[1])]:
        out = advance(state, edge=e, button=b, sequence=state.last_sequence+1,
                      now=state.last_time+.1)
        state = out.state
    return state


def test_youngest_chord_has_seeded_variation_after_fixed_teaching_no_new_reach_or_seam_repeat():
    sequences=set()
    for seed in range(32):
        game=start('press_together',now=0.,sequence=0,selection_button=0,age_band='1-3',
                   immersive=True,quiet_start=True,seed=seed)
        seen=[]
        for i in range(30):
            pair=tuple(sorted(desired_buttons(game)))
            assert pair in ADJACENT and (not seen or pair!=seen[-1])
            seen.append(pair)
            game=_pure_chord(game,pair)
            assert game.round==i+1
        assert tuple(seen[:3])==ADJACENT
        for i in range(0,30,3):assert set(seen[i:i+3])==set(ADJACENT)
        sequences.add(tuple(seen[3:]))
    assert len(sequences)>8,'after three teaching examples, real seeds must change later order'


async def _solve(state, edge, clock, tap, game):
    await clock(.55)
    engine=state().game_engine_state
    pair=tuple(sorted(desired_buttons(engine)))
    assert len(pair)==2
    before=engine.round
    if game=='find_pair':
        await tap(pair[0]);await tap(pair[1])
    else:
        a,b=pair if before%2 else tuple(reversed(pair))
        await edge(a,True);await edge(b,True);await clock(.08)
        await edge(a,False);await edge(b,False)
    assert state().game_engine_state.round==before+1
    return pair


async def _cancel_back_without_score(state, edge, clock):
    before=state().game_engine_state
    await clock(.2);await edge(7,True);await clock(.72)
    assert state().game_engine_state.seven_exit_phase=='progress'
    assert (await edge(7,False))['reason']=='game_exit_aborted'
    after=state().game_engine_state
    assert after.run_id==before.run_id and after.round==before.round and after.level==before.level
    assert after.found==before.found and desired_buttons(after)==desired_buttons(before)
    assert after.seven_exit_phase=='idle' and after.phase=='playing'


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('seed',[0,37])
async def test_real_youngest_chord_alternates_and_cancelled_back_preserves_progress(monkeypatch,protocol,seed):
    async with phone(protocol,runtime_mode='exhibition') as (h,wire,state,edge,clock,tap,silence):
        state().age_band='1-3'
        with monkeypatch.context() as m:
            _seed_uuid(m,seed);await choose(5,tap,clock)
        initial=state().game_engine_state
        assert initial.seed==seed
        seen=[]
        for index in range(5):
            if index==4:await _cancel_back_without_score(state,edge,clock)
            seen.append(await _solve(state,edge,clock,tap,'press_together'))
        assert tuple(seen[:3])==ADJACENT
        await clock(.2)
        with monkeypatch.context() as m:
            _seed_uuid(m,seed+100);await tap(7,1.6);await clock(.65)
        assert state().mode=='game_menu' and state().game_entry_seed==seed+100
        assert (await tap(5))[0]['reason']=='game_started'
        resumed=state().game_engine_state
        assert resumed.seed==seed and resumed.level==5 and resumed.round==0
        assert resumed.run_id!=initial.run_id
        for _ in range(7):seen.append(await _solve(state,edge,clock,tap,'press_together'))
        for index in range(0,12,3):assert set(seen[index:index+3])==set(ADJACENT)
        assert all(a!=b for a,b in zip(seen,seen[1:]))
        assert 'quiet_pair_seeds' not in state().snapshot()
        assert 'quiet_pair_seeds' not in h.stand.panel_snapshot()['canonical_state']
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('band',['4-5','6-7'])
@pytest.mark.parametrize('game,slot',[('find_pair',4),('press_together',5)])
async def test_real_advanced_cycle_keeps_all_21_pairs_through_midcycle_reentry(monkeypatch,band,game,slot):
    async with phone('fill_color',runtime_mode='exhibition') as (h,wire,state,edge,clock,tap,silence):
        state().age_band=band
        with monkeypatch.context() as m:
            _seed_uuid(m,11);await choose(slot,tap,clock)
        first=state().game_engine_state
        seen=[]
        for _ in range(10):seen.append(await _solve(state,edge,clock,tap,game))
        await _cancel_back_without_score(state,edge,clock)
        await clock(.2)
        with monkeypatch.context() as m:
            _seed_uuid(m,47);await tap(7,1.6);await clock(.65)
        assert state().mode=='game_menu' and state().game_entry_seed==47
        assert (await tap(slot))[0]['reason']=='game_started'
        second=state().game_engine_state
        assert second.seed==first.seed==11 and second.level==10 and second.run_id!=first.run_id
        for _ in range(17):seen.append(await _solve(state,edge,clock,tap,game))
        assert len(set(seen[6:]))==21 and set(seen[6:])==set(combinations(range(1,8),2))
        assert all(a!=b for a,b in zip(seen,seen[1:]))
        assert state().game_engine_state.level==27
        await silence()
