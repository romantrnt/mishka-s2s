"""Physical-shaped actual chord release ownership and native UART encoding."""
import pytest
from app.foundation.domain import Event
from app.foundation.game_engine import desired_buttons
from app.foundation.input_adapters import NormalizedInputEvent
from test_hid_dispatch_races import settle_physical_inputs
from test_quiet_game_continuity import choose, digits
from test_quiet_game_feedback_owner import phone
from test_quiet_pair_seven_anchor import _next_seven_pair

pytestmark=pytest.mark.asyncio

async def triple(state,edge,advance,extra,pair=None):
    before=state().game_engine_state
    a,b=pair or desired_buttons(before)
    assert extra not in (a,b)
    for k in (a,extra,b):
        await edge(k,True);await advance(.08)
    e=state().game_engine_state
    assert e.run_id==before.run_id and e.round==before.round
    assert set(e.held)=={a,b,extra} and {a,b}<=set(dict(e.down_times))
    assert e.seven_exit_phase=='idle'
    return before,a,b

def success(r,state,before,a,b,extra):
    assert r['reason']=='game_progress', (r['reason'],state().game_engine_state)
    e=state().game_engine_state
    assert e.run_id==before.run_id and e.round==before.round+1
    assert e.level==before.level+1 and state().game_progress['press_together']==e.level
    assert e.held==tuple(sorted((a,b))) and not e.down_times
    feedback=next(x for x in r['outputs'] if x.get('type')=='game_lighting' and x.get('animation')=='success')
    assert feedback['origin_button']==b!=extra
    assert tuple(feedback['next_buttons'])==desired_buttons(e)
    return e

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('band',['1-3','4-5','6-7'])
@pytest.mark.parametrize('extra',[3,7])
async def test_real_extra_release_makes_exact_chord_once(protocol,band,extra):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band=band;await choose(5,tap,advance);await advance(.55)
        before,a,b=await triple(state,edge,advance,extra)
        owners=state()._button_gesture_owners
        assert {owners[k][0] for k in (a,b,extra)}=={'physical:1:physical_hid'}
        r=await edge(extra,False);done=success(r,state,before,a,b,extra)
        assert extra not in digits(wire)
        if b not in desired_buttons(done):assert b in digits(wire)
        await advance(.08);await edge(a,False);await advance(.08);await edge(b,False);await advance(.65)
        assert state().game_engine_state.round==done.round and not state().game_engine_state.held
        assert not state().accepted_buttons_down and not digits(wire)
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('extra',[3,7])
@pytest.mark.parametrize('kind',['cancelled','blocked','stale','foreign'])
async def test_denied_extra_release_cannot_supply_a_new_score(protocol,extra,kind):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance);await advance(.55)
        before,a,b=await triple(state,edge,advance,extra)
        owner=h.stand;app=owner.application;old=state().game_engine_state
        if kind in {'stale','cancelled'}:
            owner._on_physical_input(NormalizedInputEvent('ButtonReleased',{'button_id':extra,'cancelled':True},
                'hid',h.clock.now()),0 if kind=='stale' else 1)
            await settle_physical_inputs(owner);await advance(.07)
        elif kind=='blocked':
            owner._admits_physical_users=lambda:False
            try:
                r=await edge(extra,False);assert r.get('button_release_retired') and r['outputs']==[]
            finally:owner._admits_physical_users=lambda:True
        else:
            t=h.clock.now()
            with app.canonical_runtime.button_input_scope('browser_ws:synthetic','foreign-release'):
                r=await app.receive_async(Event('ButtonReleased','stand',1,t,'browser_synthetic',
                    {'button_id':extra},'qa:foreign-release',t))
            assert r['reason']=='button_gesture_not_owned'
        assert state().game_engine_state.round==before.round and state().game_engine_state.run_id==before.run_id
        assert state().game_engine_state.seven_exit_phase=='idle'
        if kind in {'foreign','stale'}:
            assert state().game_engine_state==old
            r=await edge(extra,False);success(r,state,before,a,b,extra)
        else:
            assert set(state().game_engine_state.held)=={a,b}
            if kind=='cancelled':await edge(extra,False)
            assert state().game_engine_state.round==before.round
            await advance(.08);await edge(b,False);await advance(.15)
            assert (await edge(b,True))['reason']=='game_progress'
        await advance(.08);await edge(a,False);await advance(.08);await edge(b,False);await advance(.65)
        assert state().game_engine_state.round==before.round+1
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_inherited_target_is_not_a_release_overlap_anchor(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await edge(1,True);await advance(.25);assert state().mode=='game_menu'
        p,_=await tap(5);assert p['reason']=='game_started';await advance(.55)
        before=state().game_engine_state
        assert desired_buttons(before)==(1,2) and 1 in before.held and 1 not in dict(before.down_times)
        await edge(3,True);await advance(.08);await edge(2,True);await advance(.08)
        await edge(3,False);assert state().game_engine_state.round==before.round
        await advance(.08);await edge(1,False);await advance(.15)
        assert (await edge(1,True))['reason']=='game_progress'
        await advance(.08);await edge(1,False);await advance(.08);await edge(2,False)
        assert state().game_engine_state.round==before.round+1
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_extra_release_cannot_merge_different_current_input_owners(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance);await advance(.55)
        before=state().game_engine_state;assert desired_buttons(before)==(1,2)
        await edge(1,True);await advance(.08);await edge(3,True);await advance(.08)
        app=h.stand.application;t=h.clock.now()
        with app.canonical_runtime.button_input_scope('browser_ws:synthetic','second-anchor'):
            await app.receive_async(Event('ButtonPressed','stand',1,t,'browser_synthetic',
                {'button_id':2},'qa:browser-anchor',t))
        assert set(state().game_engine_state.held)=={1,2,3} and state().game_engine_state.round==before.round
        assert state()._button_gesture_owners[1][0]!=state()._button_gesture_owners[2][0]
        await advance(.08);await edge(3,False);assert state().game_engine_state.round==before.round
        t=h.clock.now()
        with app.canonical_runtime.button_input_scope('browser_ws:synthetic','second-anchor'):
            await app.receive_async(Event('ButtonReleased','stand',2,t,'browser_synthetic',
                {'button_id':2},'qa:browser-anchor-release',t))
        await advance(.15);assert (await edge(2,True))['reason']=='game_progress'
        await advance(.08);await edge(1,False);await advance(.08);await edge(2,False)
        assert state().game_engine_state.round==before.round+1
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_actual_target_seven_can_complete_after_extra_release(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        state().age_band='6-7';await choose(5,tap,advance)
        before,partner=await _next_seven_pair(state,edge,advance,tap,'press_together')
        extra=next(b for b in range(1,7) if b!=partner)
        before,a,b=await triple(state,edge,advance,extra,(7,partner))
        r=await edge(extra,False);success(r,state,before,a,b,extra)
        await advance(.08);await edge(a,False);await advance(.08);await edge(b,False)
        assert state().mode=='game_active' and state().game_engine_state.round==before.round+1
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_same_current_simulator_owner_can_reach_exact_release_chord(protocol):
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance);await advance(.55)
        before=state().game_engine_state
        app=h.stand.application
        async def send(kind,k,n):
            t=h.clock.now()
            with app.canonical_runtime.button_input_scope('browser_ws:synthetic',f'qa-key-{k}'):
                result=await app.receive_async(Event(kind,'stand',n,t,'browser_synthetic',
                    {'button_id':k},f'qa:browser:{n}',t))
            await advance(.08)
            return result
        await send('ButtonPressed',1,1);await send('ButtonPressed',3,2);await send('ButtonPressed',2,3)
        assert state().game_engine_state.round==before.round and set(state().game_engine_state.held)=={1,2,3}
        success(await send('ButtonReleased',3,4),state,before,1,2,3)
        await send('ButtonReleased',1,5);await send('ButtonReleased',2,6)
        assert state().game_engine_state.round==before.round+1 and not state().accepted_buttons_down
        await silence()

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_joined_quiet_chord_release_preserves_actual_pickup_and_praise_owner(protocol):
    from test_voice_game_lighting_ux import StubVoice
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        app=h.stand.application
        app.bounded_s2s.tts=app.bounded_s2s.voice=StubVoice()
        app.audio._private_available=lambda:True
        app.audio.play_pcm_owned=lambda *a,**k:None
        await choose(5,tap,advance);await advance(.55)
        initial=state().game_engine_state
        await edge(0,False)
        assert state().handset=='up' and state().audio_open and state().game_engine_state.run_id==initial.run_id
        ring=dict(app._active_audio['stand']);assert ring['content_id']=='WELCOME_RING'
        assert (await h.audio_completed('WELCOME_RING'))['reason']=='pickup_ring_finished'
        await advance(2.4)
        before,a,b=await triple(state,edge,advance,3)
        r=await edge(3,False);success(r,state,before,a,b,3)
        praise=dict(app._active_audio['stand'])
        assert praise['content_id']=='GAME_PRAISE' and praise['playback_lease']!=ring['playback_lease']
        await advance(.08);await edge(a,False);await advance(.08);await edge(b,False)
        assert app._active_audio['stand']==praise
        await h.audio_completed('GAME_PRAISE');await advance(.65)
        assert state().game_engine_state.round==before.round+1 and not state().game_engine_state.held
        await edge(0,True);await advance(.65)
        assert state().mode=='game_active' and state().game_engine_state.run_id==before.run_id
        assert state().game_engine_state.round==before.round+1
        await silence()

from test_clinical_usb import rig,ports
from test_clinical_light_start import physical,eventually

@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_exact_release_chord_writes_real_posix_pty_and_true_next_targets(protocol,rig,ports,monkeypatch):
    from dataclasses import replace
    from app.foundation import stand
    from app.foundation.input_adapters import KeyboardHIDInputAdapter
    from app.foundation.hardware import PosixSerialTransport
    from app.foundation.lighting import BUTTON_FILL_ELEMENTS as FILL, BUTTON_DIGIT_ELEMENTS as DIGIT
    from test_clinical_missing_hangup import SyncedReader
    rig.settings=replace(rig.settings,lighting_digit_mode=protocol)
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',SyncedReader)
    monkeypatch.setattr(SyncedReader,'down',True);monkeypatch.setattr(SyncedReader,'verified',True)
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,tty):
        await eventually(api.state.lifecycle.admits_users)
        app=owner.application;sid=owner.active_session_id
        assert type(owner.lighting_serial.transport) is PosixSerialTransport
        clock=[100.]
        app.monotonic_now=lambda:clock[0];app.canonical_runtime.monotonic_now=lambda:clock[0]
        app.led.exhibition_effects.monotonic_now=lambda:clock[0]
        gen=owner._hid_generation
        hid=KeyboardHIDInputAdapter('/synthetic-only',lambda e:owner._on_physical_input(e,gen))
        hid._known_levels.add(57);hid._pressed.add(57)
        replies=[];original=owner.inject_physical
        async def observed(payload):
            r=await original(payload);replies.append((payload.get('_source'),r));return r
        owner.inject_physical=observed
        def state():return app.canonical_runtime.sessions[sid]
        def wire():
            owner.lighting_output.flush();tty.receive()
            assert not tty.buffer
            levels={ch:0 for ch in range(18)}
            for line in tty.lines:
                ch,v,ms=map(int,line.split(b','))
                assert ch in levels and v in (0,1,2) and ms>=0
                levels[ch]=v
            return levels
        async def edge(k,down):
            hid.feed_key(k+1 if k else 57,int(down),timestamp=clock[0])
            await settle_physical_inputs(owner);wire()
            assert replies[-1][0]=='physical_hid'
            return replies[-1][1]
        async def advance(s):
            clock[0]+=s
            await app.flush_silent_hold_timers();await app.flush_game_timers()
            app.led.advance_effects(clock[0],force=True);wire()
        async def tap(k,held=.08):
            p=await edge(k,True);await advance(held);r=await edge(k,False);await advance(.04)
            return p,r
        await tap(6,5.2);assert state().mode=='root_menu';await choose(5,tap,advance);await advance(.55)
        before,a,b=await triple(state,edge,advance,3)
        r=await edge(3,False);done=success(r,state,before,a,b,3)
        levels=wire()
        assert {k for k,ch in FILL.items() if levels[ch]}==set(desired_buttons(done))
        assert {k for k,(_,ch) in DIGIT.items() if levels[ch]==1}=={b}
        await advance(.08);await edge(a,False);await advance(.08);await edge(b,False);await advance(.65)
        assert state().game_engine_state.round==before.round+1 and not state().accepted_buttons_down
        assert not app._active_audio and owner.operator.snapshot()['alert'] is None
        assert owner.lighting_output.diagnostics()['output_ready'] and not owner._lighting_diagnostics()['firmware_acknowledged']
