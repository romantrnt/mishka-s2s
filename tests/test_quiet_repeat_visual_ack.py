"""Synthetic physical HID, fake clock and actual native serial frames.

Silent memory play acknowledges the hit, never flashes every other candidate
on release, and gives the final accepted key the same local color+digit cue.
"""
import uuid

import pytest
from app.foundation.game_engine import (begin_demonstration, start, game_answer_buttons, next_deadline)
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS
from test_quiet_game_continuity import choose, fills, digits, levels
from test_quiet_game_feedback_owner import phone


def starter(band, predicate):
    for seed in range(500):
        pattern = begin_demonstration(start('repeat_pattern', now=0., sequence=0, selection_button=0,
            age_band=band, seed=seed, immersive=True, quiet_start=True), 0.).pattern
        if predicate(pattern):
            return seed, pattern
    pytest.fail('no deterministic real starter in the seed deck')


def commands_since(wire, cursor):
    return [tuple(map(int, line.split(b','))) for line in wire.lines[cursor:]]


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
@pytest.mark.parametrize('band,role', [('1-3', 'ordinary'), ('6-7', 'ordinary'),
                                      ('6-7', 'seven-first'), ('6-7', 'seven-last')])
async def test_quiet_memory_keeps_candidate_frame_and_acknowledges_final_button(protocol,runtime,band,role, monkeypatch):
    predicate = {'ordinary': lambda p: 7 not in p, 'seven-first': lambda p:p[0]==7,
                 'seven-last': lambda p:p[-1]==7}[role]
    seed, pattern = starter(band,predicate)
    real_uuid=uuid.uuid4
    async with phone(protocol,runtime_mode=runtime) as (h,wire,state,edge,advance,tap,silence):
        state().age_band=band
        with monkeypatch.context() as patch:
            patch.setattr(uuid,'uuid4',lambda: uuid.UUID(int=(real_uuid().int >> 64 << 64)|seed))
            await choose(3,tap,advance)
        engine=state().game_engine_state
        assert engine.pattern==pattern
        assert state().active_game_id=='repeat_pattern'
        while state().game_engine_state.phase=='demonstrate':
            due=next_deadline(state().game_engine_state)
            await advance(max(0.,due-h.clock.now())+.002)
        assert state().game_engine_state.phase=='playing'
        all_keys=set(game_answer_buttons(state().game_engine_state))
        assert fills(wire)==all_keys and not digits(wire)
        first,last=pattern
        cursor=len(wire.lines)
        down=await edge(first,True)
        assert fills(wire)==all_keys
        if first==7:
            assert down['reason']=='game_exit_pending' and not digits(wire)
        else:
            assert down['reason']=='game_sequence_partial' and digits(wire)=={first}
        await advance(.07)
        release=await edge(first,False)
        assert (release if first==7 else down)['reason']=='game_sequence_partial'
        assert state().game_engine_state.answer_index==1 and state().game_engine_state.round==0
        assert fills(wire)==all_keys and digits(wire)=={first}
        # Not even a momentary zero command to other available color channels.
        assert not any(ch in {BUTTON_FILL_ELEMENTS[b] for b in all_keys} and value==0
                       for ch,value,_ in commands_since(wire,cursor))
        await advance(.04)
        # The next hit may be immediate, including the dual-role key seven.
        cursor=len(wire.lines)
        p=await edge(last,True)
        if last==7:
            assert p['reason']=='game_exit_pending' and digits(wire)=={first}
            assert state().game_engine_state.round==0 and fills(wire)==all_keys
            await advance(.07)
            p=await edge(last,False)
        assert p['reason']=='game_progress'
        assert state().game_engine_state.round==1 and state().game_engine_state.phase=='demonstrate'
        began=h.clock.now()
        assert fills(wire)=={last} and digits(wire)=={last}
        fade=[(ch,value,ms) for ch,value,ms in commands_since(wire,cursor)
              if ch in {BUTTON_FILL_ELEMENTS[b] for b in all_keys-{last}}]
        assert {ch for ch,value,ms in fade if value==0 and ms>=140}=={BUTTON_FILL_ELEMENTS[b] for b in all_keys-{last}}
        assert not any(ch==BUTTON_FILL_ELEMENTS[last] and value==0 for ch,value,_ in commands_since(wire,cursor))
        if last!=7:
            await advance(.07); await edge(last,False)
        await advance(.21-(h.clock.now()-began))
        assert fills(wire)=={last} and digits(wire)=={last}
        await advance(.12)
        assert not fills(wire) and not digits(wire)
        due=next_deadline(state().game_engine_state)
        assert due>=began+.45+.32
        await advance(max(0.,due-h.clock.now()-.02))
        assert not fills(wire) and not digits(wire)
        await advance(.025)
        assert fills(wire)=={state().game_engine_state.pattern[0]} and not digits(wire)
        assert state().game_engine_state.run_id==engine.run_id
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('handoff',['back','pickup'])
async def test_last_memory_ack_cannot_overwrite_fresh_handset_or_back_owner(protocol,handoff,monkeypatch):
    seed,pattern=starter('6-7',lambda p:7 not in p)
    real_uuid=uuid.uuid4
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band='6-7'
        app=h.stand.application
        with monkeypatch.context() as patch:
            patch.setattr(uuid,'uuid4',lambda: uuid.UUID(int=(real_uuid().int >> 64 << 64)|seed))
            await choose(3,tap,advance)
        while state().game_engine_state.phase=='demonstrate':
            await advance(max(0.,next_deadline(state().game_engine_state)-h.clock.now())+.002)
        assert state().game_engine_state.pattern==pattern
        await tap(pattern[0]); await tap(pattern[-1])
        assert fills(wire)=={pattern[-1]} and digits(wire)=={pattern[-1]}
        run=state().game_engine_state.run_id
        old_scope=app._game_timer_scopes['stand']
        if handoff=='back':
            await edge(7,True); await advance(1.6); await edge(7,False); await advance(.7)
            assert state().mode=='game_menu' and state().game_engine_state is None
            snapshot=levels(wire)
            assert fills(wire)==set(range(1,6))
            assert await app._fire_game_timer('stand',old_scope) is None
            await advance(1.)
            assert levels(wire)==snapshot
            await silence()
        else:
            await edge(0,False)
            assert state().handset=='up' and state().game_engine_state.run_id==run
            # The pickup owner may show its own bear emblems, but must never
            # restore the completed answer's old numeric marker afterwards.
            await advance(.42)
            assert pattern[-1] not in digits(wire)
            for _ in range(1+2*len(state().game_engine_state.pattern)):
                current=state().game_engine_state
                if current.phase!='demonstrate': break
                due=next_deadline(current)
                if due is None: break
                await advance(max(0.,due-h.clock.now())+.002)
                assert pattern[-1] not in digits(wire)
            assert state().game_engine_state.run_id==run
