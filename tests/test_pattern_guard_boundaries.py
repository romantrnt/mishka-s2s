import pytest
from test_pattern_hid_wire import sequence
from app.foundation.game_engine import EXIT_READY_S
from app.foundation.lighting import BUTTON_FILL_ELEMENTS

@pytest.mark.asyncio
@pytest.mark.parametrize('up',[False,True])
async def test_hid_key6_keeps_dark_lead_until_exact_deadline(tmp_path,up,monkeypatch):
    async with sequence(tmp_path,up) as (h,wire,out,advance,tap,_):
        scope=h.app._game_timer_scopes['stand'];deadline=scope[-1]
        game=h.state.game_engine_state
        assert game.phase=='demonstrate' and game.demonstration_index==-1
        single=h.app.led.set_element
        def delivered(*a,**kw):single(*a,**kw);out.flush()
        monkeypatch.setattr(h.app.led,'set_element',delivered)
        start=len(wire.lines);await tap(6)
        assert h.state.game_engine_state.run_id==game.run_id
        assert not any(int(line.strip().split(b',')[1]) for line in wire.lines[start:])
        assert not wire.snapshot() and h.app._game_timer_scopes['stand']==scope
        await advance(deadline-h.harness.clock.now()-1e-6)
        assert not wire.snapshot()
        await advance(1e-6)
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[game.pattern[0]]}

@pytest.mark.asyncio
@pytest.mark.parametrize('up',[False,True])
@pytest.mark.parametrize('phase',['lead','cue','gap'])
async def test_long7_during_demonstration_still_exits_and_revokes_old_timer(tmp_path,up,phase):
    async with sequence(tmp_path,up) as (h,wire,out,advance,tap,_):
        for _ in range({'lead':0,'cue':1,'gap':2}[phase]):
            deadline=h.app._game_timer_scopes['stand'][-1]
            await advance(deadline-h.harness.clock.now()+.001)
        assert h.state.game_engine_state.phase=='demonstrate'
        old=h.app._game_timer_scopes['stand']
        await tap(7,EXIT_READY_S+.1)
        assert h.state.mode=='game_menu' and h.state.game_engine_state is None
        assert await h.app._fire_game_timer('stand',old) is None
        assert not h.stand.operator.snapshot()['alert']

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.1,.99])
async def test_urgent_voice_preempts_demonstration_and_is_not_duplicated(tmp_path,confidence):
    from app.foundation.s2s import STTResult
    from test_game_audio_reminder_race import SPEECH,SILENCE
    class Recognizer:
        async def transcribe(self,audio,cancelled):return STTResult('Мне трудно дышать',confidence,1.)
    async with sequence(tmp_path,True) as (h,wire,out,advance,tap,_):
        old=h.app._game_timer_scopes['stand'];h.app.s2s_audio.recognizer=Recognizer()
        result=await h.app.receive_audio_async('stand',SPEECH+SILENCE,101)
        assert result['reason']=='urgent_safety'
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
        snap=h.stand.operator.snapshot();cursor=snap['alert']['cursor']
        assert snap['alert']['kind']=='urgent_safety'
        assert not snap['alert']['delivery_confirmed'] and not snap['alert']['adult_acknowledged']
        await h.app.receive_audio_async('stand',SPEECH+SILENCE,101)
        await h.app.receive_audio_async('stand',SPEECH+SILENCE,102)
        await advance(.6)
        assert await h.app._fire_game_timer('stand',old) is None
        snap=h.stand.operator.snapshot()
        assert snap['alert']['cursor']==cursor
        assert sum(x['kind']=='alert_opened' for x in snap['items'])==1
