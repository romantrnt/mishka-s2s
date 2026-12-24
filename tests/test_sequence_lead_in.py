"""Owned simulator frames: one 450 ms lead-in, unchanged dwell and quiet gap."""
import pytest
from test_panel_session_actions import PanelStand
from test_profile_onboarding import card
from app.foundation.canonical_contract import SILENT_HOLD_SECONDS
from app.foundation import game_engine as ge
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
pytestmark=pytest.mark.asyncio

def frame(h):
    return sorted(int(k) for k,v in h.app.led.output.snapshot().items() if v)

async def tick(h,seconds):
    await h.harness.advance(seconds)
    await h.app.flush_game_timers()

async def enter(h,up=False,age=None):
    h.app.audio.play_owned=lambda *a,**k:None
    h.app.audio.play_pcm_stream_owned=lambda handle,stream,**options:None
    if age:
        h.client.value=card(age=age)
        h.client.events.append({'kind':'patient_ready'})
        await h.boundary.step()
    await h.edge(6)
    await h.harness.advance(SILENT_HOLD_SECONDS+.001)
    await h.app.flush_silent_hold_timers()
    await h.edge(6,'release')
    if up:
        await h.simulator.action({'action':'handset','state':'up'})
        await h.done()
    await h.key(1)
    assert h.state.mode=='game_menu', h.state.mode
    await h.key(3)
    assert h.state.mode=='game_active',h.state.mode
    if up:
        for _ in range(5):
            if h.state.game_audio_stage=='playing' or 'stand' not in h.app._active_audio:break
            await h.done()
    assert h.state.game_engine_state.game_id=='repeat_pattern'

def assert_frame(h,buttons=()):
    assert len(h.app.led.output.snapshot())==18
    assert frame(h)==sorted(BUTTON_FILL_ELEMENTS[b] for b in buttons)

async def sequence(h, lead=.45):
    engine=h.state.game_engine_state
    assert engine.phase=='demonstrate' and engine.answer_index==0
    assert_frame(h)
    await tick(h,lead-.001)
    assert_frame(h)
    await tick(h,.002)
    for b in engine.pattern:
        assert_frame(h,[b])
        await tick(h,.699)
        assert_frame(h,[b])
        await tick(h,.002)
        assert_frame(h)
        await tick(h,.299)
        assert_frame(h)
        await tick(h,.002)
    assert h.state.game_engine_state.phase=='playing'
    assert_frame(h,ge.game_answer_buttons(engine))

@pytest.mark.parametrize('age',[None,2,4,6])
@pytest.mark.parametrize('up',[False,True])
async def test_first_and_quiet_retry(tmp_path,up,age):
    h=PanelStand(tmp_path,identity=bool(age))
    try:
        await enter(h,up,age)
        e=h.state.game_engine_state
        assert e.immersive and e.pattern
        if age:assert e.age_band=={2:'1-3',4:'4-5',6:'6-7'}[age]
        await sequence(h)
        if up and 'stand' in h.app._active_audio:await h.done()
        if up:return  # Voice retry is exercised separately in test_game_hint.py.
        wrong=next(i for i in ge.game_answer_buttons(e) if i not in (7,e.pattern[0]))
        assert (await h.key(wrong))['reason']=='game_sequence_retry'
        assert h.state.game_engine_state.pattern==e.pattern
        await sequence(h)
        assert h.stand.operator.snapshot()['alert'] is None
    finally:await h.close()

@pytest.mark.parametrize('ms',[40,80,240])
async def test_success_wave(tmp_path,ms,monkeypatch):
    h=PanelStand(tmp_path)
    try:
        await enter(h)
        await sequence(h)
        from types import SimpleNamespace
        controls=SimpleNamespace(effect_value=lambda key,d: ms if key=='lighting.game_success_stage_ms' else d)
        monkeypatch.setattr(h.app,'runtime_controls',controls,raising=False)
        for button in h.state.game_engine_state.pattern:await h.key(button)
        assert h.state.game_level==1
        await tick(h,4*ms/1000+.001)
        await sequence(h,max(.35,4*ms/1000)+.45-4*ms/1000-.001)
    finally:await h.close()

async def test_late_held_and_duplicate(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await enter(h)
        e=h.state.game_engine_state
        held=next(b for b in e.pattern if b!=7)
        await h.edge(held)
        await h.edge(held)
        assert_frame(h)
        await tick(h,1.1)
        assert_frame(h,[e.pattern[0]])
        await tick(h,.699)
        assert_frame(h,[e.pattern[0]])
        await tick(h,.002)
        assert_frame(h)
        await tick(h,.301)
        assert_frame(h,[e.pattern[1]])
        await tick(h,.701)
        await tick(h,.301)
        await h.edge(held,'release')
        assert h.state.game_engine_state.answer_index==0
    finally:await h.close()

@pytest.mark.parametrize('age',[2,6])
async def test_exit_and_stale_timer(tmp_path,age):
    h=PanelStand(tmp_path,identity=True)
    try:
        await enter(h,False,age)
        old=h.app._game_timer_scopes['stand']
        assert (await h.edge(7))['reason'] == 'game_exit_pending'
        await tick(h,.08)
        await h.edge(7,'release')
        assert h.state.mode == 'game_active' and h.state.game_engine_state is not None
        await tick(h,.16)
        assert (await h.edge(7))['reason'] == 'game_exit_pending'
        await tick(h,ge.EXIT_READY_S+.01)
        assert h.state.mode in ('game_menu','root_menu','menu_ready')
        assert 7 in h.state.accepted_buttons_down
        await h.edge(7,'release')
        assert h.state.mode in ('game_menu','root_menu','menu_ready')
        if h.state.mode!='game_menu':await h.key(1)
        await h.key(3)
        new=h.app._game_timer_scopes['stand']
        assert old!=new
        await h.harness.advance(.46)
        assert await h.app._fire_game_timer('stand',old) is None
        assert_frame(h)
        await h.app.flush_game_timers()
        assert_frame(h,[h.state.game_engine_state.pattern[0]])
        assert not h.stand.operator.snapshot()['alert']
    finally:await h.close()

