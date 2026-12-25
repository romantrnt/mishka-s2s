"""Synthetic existing native HID->canonical->serial route, no physical I/O."""
import copy
from dataclasses import replace

import pytest
from app.foundation.domain import Event
from app.foundation.game_engine import cancel_exit_gesture
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from test_hid_dispatch_races import settle_physical_inputs
from test_quiet_game_feedback_owner import phone

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_real_rapid_12_34_edges_ordinary(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await tap(1); await advance(.08); await tap(1)
        assert state().active_game_id=='free_lights'
        await advance(.12)
        for _ in range(5):
            for b in (1,2):
                assert (await edge(b,True))['reason']=='game_free_play'
            await advance(.06)
            for b in (1,2):
                assert (await edge(b,False))['reason']=='game_released'
            for b in (3,4):
                assert (await edge(b,True))['reason']=='game_free_play'
            await advance(.06)
            for b in (3,4):
                assert (await edge(b,False))['reason']=='game_released'
            await advance(.06)
            assert not state().accepted_buttons_down
            assert not state().game_engine_state.held
        await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('failure',['admission','lighting'])
async def test_trusted_release_during_gate_does_not_leave_canonical_held(protocol,failure):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await tap(1);await advance(.08);await tap(1);assert state().active_game_id=='free_lights'
        await advance(.12)
        for b in (1,2): assert (await edge(b,True))['reason']=='game_free_play'
        await advance(.06)
        assert state().accepted_buttons_down==[1,2]
        stand=h.stand; app=stand.application; prior=state().game_engine_state
        before=(state().mode,state().state_version,state().substate,copy.deepcopy(app._active_audio),
                copy.deepcopy(app._game_timer_scopes),copy.deepcopy(app._engagement_owners),
                copy.deepcopy(app._session_revisions),len(wire.lines))
        if failure=='admission':stand._admits_physical_users=lambda:False
        else:stand._physical_output_faulted=lambda:True
        try:
            actual=[await edge(b,False) for b in (1,2)]
            assert all(x['reason']==('runtime_unavailable' if failure=='admission' else 'lighting_unavailable') and x['outputs']==[] and x['button_release_retired'] is True for x in actual)
            assert state().game_engine_state == replace(prior,held=(),down_times=())
            assert not state().accepted_buttons_down
            assert not state()._button_gesture_owners
            assert not app._engagement_pressed.get('stand',set()) & {1,2}
            assert before==(state().mode,state().state_version,state().substate,copy.deepcopy(app._active_audio),
                copy.deepcopy(app._game_timer_scopes),copy.deepcopy(app._engagement_owners),
                copy.deepcopy(app._session_revisions),len(wire.lines))
        finally:
            if failure=='admission':stand._admits_physical_users=lambda:True
            else:stand._physical_output_faulted=lambda:False
        # Observe independent later contacts; no synthetic repair or replay.
        for b in (3,4): assert (await edge(b,True))['reason']=='game_free_play'
        await advance(.06)
        for b in (3,4): await edge(b,False)
        await advance(.06)
        assert not state().accepted_buttons_down, (failure,actual,state().accepted_buttons_down,state().game_engine_state)
        await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_real_reader_exception_fences_game_and_new_edges(protocol):
    from test_hid_dispatch_races import settle_physical_inputs
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await tap(1); await advance(.08); await tap(1)
        assert state().active_game_id=='free_lights'
        await advance(.12)
        for b in (1,2): assert (await edge(b,True))['reason']=='game_free_play'
        await advance(.06)
        assert state().accepted_buttons_down==[1,2]
        for b in (3,4): assert (await edge(b,True))['reason']=='game_free_play'
        stand=h.stand;app=stand.application
        stand._on_hid_error({'kind':'reader_exception','exception_type':'Synthetic'},1)
        await settle_physical_inputs(stand)
        assert state().mode=='safety_stop' and state().active_game_id is None
        assert stand._capture_hid_fault==1 and not app._active_audio.get('stand')
        assert 'stand' not in app._game_timer_scopes
        # Already-observed same-reader queued button must not re-open the old
        # game after failure; no fresh reader or hook is fabricated.
        late=await stand.inject_physical({'type':'ButtonPressed','button_id':3,'_source':'physical_hid','_hid_generation':1,'_sequence':999})
        assert late['reason']=='hid_unavailable' and state().mode=='safety_stop'
        assert state().active_game_id is None and not app._active_audio.get('stand')
        await app.reset_session('stand')
        fresh=app.canonical_runtime.sessions.get('stand')
        assert fresh is None or not fresh.accepted_buttons_down

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_exact_matching_blocked_release_retires_menu_choice_without_audio_or_timer(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        assert (await edge(1,True))['reason'] in {'button_mode_selected','scene_menu_entered','mode_selected','game_menu_opened','button_selected','exhibition_menu_selected'} or state().mode=='game_menu'
        assert state().mode=='game_menu' and 1 in state().accepted_buttons_down
        await advance(.08)
        stand=h.stand;app=stand.application
        prior=(state().mode,state().state_version,state().active_audio_id,state().playback_lease,
               copy.deepcopy(state().scene_menu_descriptor),copy.deepcopy(app._game_timer_scopes),
               copy.deepcopy(app._active_audio),copy.deepcopy(app._menu_tutorial_tasks),
               copy.deepcopy(app._engagement_owners),len(wire.lines))
        stand._admits_physical_users=lambda:False
        try:
            r=await edge(1,False)
            assert r['reason']=='runtime_unavailable' and r['button_release_retired'] and r['outputs']==[]
            assert 1 not in state().accepted_buttons_down and 1 not in state().scene_menu_held
            assert prior==(state().mode,state().state_version,state().active_audio_id,state().playback_lease,
               copy.deepcopy(state().scene_menu_descriptor),copy.deepcopy(app._game_timer_scopes),
               copy.deepcopy(app._active_audio),copy.deepcopy(app._menu_tutorial_tasks),
               copy.deepcopy(app._engagement_owners),len(wire.lines))
        finally:stand._admits_physical_users=lambda:True
        await advance(.12)
        assert (await tap(2))[0]['reason']=='game_started';assert state().active_game_id=='catch_light'
        await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('failure',['admission','lighting'])
async def test_blocked_six_release_cannot_start_silent_visit_or_rearm_stale_timer(protocol,failure):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        stand=h.stand;app=stand.application;await app.reset_session('stand');await advance(.15)
        p=await edge(6,True);assert p['reason']=='silent_hold_6_pending' or state().silent_hold_active
        s=state();before_version=s.state_version;before_generation=s.silent_hold_generation
        timer=app._silent_hold_scopes['stand'];assert s.silent_hold_active and 6 in s.accepted_buttons_down
        await advance(.10)
        if failure=='admission':stand._admits_physical_users=lambda:False
        else:stand._physical_output_faulted=lambda:True
        try:
            old_audio=copy.deepcopy(app._active_audio);old_lines=len(wire.lines);old_revision=copy.deepcopy(app._session_revisions)
            r=await edge(6,False)
            assert r['button_release_retired'] and r['outputs']==[]
            assert state() is s and s.mode=='idle' and s.state_version==before_version
            assert 6 not in s.accepted_buttons_down and not s.silent_hold_active and not s.silent_entry_completed
            assert s.silent_hold_generation==before_generation+1 and s.silent_hold_next_deadline is None
            assert app._current_silent_hold_scope('stand') is None
            assert app._active_audio==old_audio and len(wire.lines)==old_lines and app._session_revisions==old_revision
        finally:
            if failure=='admission':stand._admits_physical_users=lambda:True
            else:stand._physical_output_faulted=lambda:False
        await advance(6.0)
        assert await app._fire_silent_hold_tick('stand',timer) is None
        assert state().mode=='idle' and not state().silent_mode and not state().interaction_open
        assert not app._active_audio.get('stand')
        await tap(6,5.2)
        assert state().mode=='root_menu' and state().silent_mode and state().interaction_open

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('phase',['pending','progress'])
async def test_blocked_seven_release_cancels_exit_without_score_or_audio(protocol,phase):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await tap(1);await advance(.08);await tap(1);await advance(.15)
        assert state().active_game_id=='free_lights'
        assert (await edge(7,True))['reason']=='game_exit_pending'
        if phase=='progress':await advance(.75)
        else:await advance(.08)
        stand=h.stand;app=stand.application;s=state();engine=s.game_engine_state;version=s.state_version
        assert engine.seven_exit_phase==phase and 7 in engine.held
        old_scope=app._game_timer_scopes['stand'];old_audio=copy.deepcopy(app._active_audio)
        old_engagement=copy.deepcopy(app._engagement_owners);old_lines=len(wire.lines)
        stand._admits_physical_users=lambda:False
        try:
            r=await edge(7,False)
            assert r['button_release_retired'] and r['outputs']==[]
            expected=cancel_exit_gesture(replace(engine,held=tuple(k for k in engine.held if k!=7),down_times=tuple(pair for pair in engine.down_times if pair[0]!=7)))
            assert s.game_engine_state==expected and s.mode=='game_active' and s.state_version==version
            assert s.game_engine_state.run_id==engine.run_id and not 7 in s.accepted_buttons_down
            assert app._active_audio==old_audio and app._engagement_owners==old_engagement and len(wire.lines)==old_lines
            assert app._game_timer_scopes['stand']==old_scope and app._current_game_timer_scope('stand')!=old_scope
        finally:stand._admits_physical_users=lambda:True
        await advance(2.0)
        assert await app._fire_game_timer('stand',old_scope) is None
        assert state().mode=='game_active' and state().game_engine_state.run_id==engine.run_id
        assert 7 not in state().game_engine_state.painted
        await advance(.10);assert (await tap(7))[0]['reason']=='game_exit_pending'
        assert 7 in state().game_engine_state.painted;await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_wrong_owner_replay_source_and_old_reader_never_retire_new_held_key(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await tap(1);await advance(.08);await tap(1);await advance(.15)
        stand=h.stand;app=stand.application;rt=app.canonical_runtime
        captured=[];original=stand.inject_physical
        async def capture(payload):
            if payload['type']=='ButtonReleased':captured.append(dict(payload))
            return await original(payload)
        stand.inject_physical=capture
        await tap(1);old_release=captured[-1];assert not state().accepted_buttons_down
        await advance(.07);await edge(1,True);assert state().accepted_buttons_down==[1]
        press_owner=state()._button_gesture_owners[1];seq=state().last_sequence_by_source['physical_hid']
        stand._admits_physical_users=lambda:False
        try:
            # Genuine old receipt cannot release a newer same-reader press,
            # even when the key number and owner string match exactly.
            r=await stand.inject_physical(old_release)
            assert r['reason']=='runtime_unavailable' and not r.get('button_release_retired')
            assert state().last_sequence_by_source['physical_hid']==seq
            # Source label and current numeric generation/sequence by
            # themselves are not a reader receipt.
            r=await stand.inject_physical({'type':'ButtonReleased','button_id':1,'_source':'physical_hid','_hid_generation':1,'_sequence':seq+1})
            assert not r.get('button_release_retired') and state()._button_gesture_owners[1]==press_owner
            await advance(.06);r=await edge(1,False)
            assert r['button_release_retired'] and not state().accepted_buttons_down
        finally:stand._admits_physical_users=lambda:True
        # A nonphysical owner can hold the key. Its real HID overlap and
        # release must not steal ownership even with a true reader receipt.
        t=h.clock.now()
        with rt.button_input_scope('browser_ws:synthetic','g1'):
            await app.receive_async(Event('ButtonPressed','stand',1,t,'browser_synthetic',{'button_id':4},'b-own-1',t))
        browser_owner=state()._button_gesture_owners[4];assert browser_owner[0]=='browser_ws:synthetic'
        await edge(4,True);await advance(.06)
        stand._admits_physical_users=lambda:False
        try:
            r=await edge(4,False)
            assert not r.get('button_release_retired') and state()._button_gesture_owners[4]==browser_owner
        finally:stand._admits_physical_users=lambda:True
        with rt.button_input_scope('browser_ws:synthetic','g1'):
            await app.receive_async(Event('ButtonReleased','stand',2,t+.06,'browser_synthetic',{'button_id':4},'b-own-2',t+.06))
        assert not state().accepted_buttons_down
        # New real-shaped reader generation. Its accepted press is not old
        # reader ownership; only its own subsequent actual release cleans it.
        await advance(.08);stand._hid_generation=2
        fresh=KeyboardHIDInputAdapter('/synthetic-only',lambda e:stand._on_physical_input(e,2))
        fresh.feed_key(2,1,timestamp=h.clock.now());await settle_physical_inputs(stand)
        assert state()._button_gesture_owners[1][0]=='physical:2:physical_hid'
        stand._admits_physical_users=lambda:False
        try:
            r=await stand.inject_physical(old_release)
            assert r['reason']=='stale_hid_generation' and state()._button_gesture_owners[1][0]=='physical:2:physical_hid'
            await advance(.06);fresh.feed_key(2,0,timestamp=h.clock.now());await settle_physical_inputs(stand)
            assert not state().accepted_buttons_down and not state().game_engine_state.held
        finally:stand._admits_physical_users=lambda:True
        await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_blocked_chord_release_cannot_supply_unobserved_overlap(protocol):
    from app.foundation.game_engine import desired_buttons
    from test_quiet_game_continuity import choose
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance);await advance(.55)
        engine=state().game_engine_state;assert engine.game_id=='press_together'
        first,second=desired_buttons(engine);assert first!=second
        await edge(first,True);await advance(.08)
        before=state().game_engine_state;assert first in before.held and before.round==engine.round
        stand=h.stand;stand._admits_physical_users=lambda:False
        try:
            r=await edge(first,False);assert r['button_release_retired'] and r['outputs']==[]
            assert state().game_engine_state.round==before.round and first not in state().game_engine_state.held
            assert first not in dict(state().game_engine_state.down_times)
        finally:stand._admits_physical_users=lambda:True
        await advance(.08);await edge(second,True)
        assert state().game_engine_state.round==before.round, 'old unavailable contact cannot make simultaneous pair'
        await advance(.08);await edge(first,True)
        assert state().game_engine_state.round==before.round+1, 'genuinely overlapping fresh pair still earns real progress'
        await advance(.08);await edge(first,False);await edge(second,False)
        assert not state().accepted_buttons_down and not state().game_engine_state.held
        await silence()
