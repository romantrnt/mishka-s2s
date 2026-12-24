"""Hint completion/cancellation keeps its game owner and never undoes safety."""
import pytest
from test_sequence_lead_in import PanelStand, enter, tick, ge
pytestmark=pytest.mark.asyncio

@pytest.mark.parametrize('age',[None,2,4,6])
@pytest.mark.parametrize('action',['complete','exit'])
async def test_real_retry(tmp_path,age,action):
    h=PanelStand(tmp_path,identity=bool(age))
    try:
        await enter(h,True,age)
        e=h.state.game_engine_state
        for _ in range(2*len(e.pattern)+1):
            if h.state.game_engine_state.phase=='playing':break
            deadline=h.app._game_timer_scopes['stand'][-1]
            await tick(h,deadline-h.harness.clock.now())
        assert h.state.game_engine_state.phase=='playing'
        if 'stand' in h.app._active_audio:await h.done()
        previous_scope=h.app._game_timer_scopes['stand']
        wrong=next(i for i in ge.game_answer_buttons(e) if i not in (7,e.pattern[0]))
        r=await h.key(wrong)
        assert (r['reason'],h.state.audio_failure_code)==('game_sequence_retry',None)
        lease=dict(h.app._active_audio['stand'])
        assert lease['content_id']=='GAME_HINT'
        if action=='exit':
            await h.edge(7)
            await tick(h,ge.EXIT_READY_S+.01)
            await h.edge(7,'release')
            assert h.state.mode in ('game_menu','root_menu','menu_ready')
            mode=h.state.mode
            before=h.app.led.output.snapshot()
            await h.done(lease)
            assert mode==h.state.mode and before==h.app.led.output.snapshot()
            assert 'stand' not in h.app._game_timer_scopes
        else:
            # The retry hint owns the speaker and suppresses demonstration
            # until its terminal event. Only that event arms the new lead-in.
            assert h.state.game_engine_state.phase=='instruction'
            assert 'stand' not in h.app._game_timer_scopes
            assert await h.app._fire_game_timer('stand',previous_scope) is None
            completed_at=h.harness.clock.now()
            await h.done(lease)
            assert h.state.mode=='game_active' and not h.state.active_audio_id
            engine=h.state.game_engine_state
            assert engine.pattern==e.pattern and engine.run_id==e.run_id
            assert engine.phase=='demonstrate' and engine.demonstration_index==-1
            scope=h.app._game_timer_scopes['stand']
            assert scope!=previous_scope and scope[1]==e.run_id
            assert scope[-1]==pytest.approx(completed_at+ge.DEMONSTRATION_LEAD_IN_S)
            assert await h.app._fire_game_timer('stand',previous_scope) is None
            assert h.app._game_timer_scopes['stand']==scope
            assert not h.state.audio_failure_code
        assert not h.stand.operator.snapshot()['alert']
    finally:await h.close()



import pytest
from test_sequence_lead_in import PanelStand,enter,tick,ge
pytestmark=pytest.mark.asyncio
@pytest.mark.parametrize('text,kind',[('Мне трудно дышать','urgent_safety'),('Позови взрослого','help_requested')])
async def test_hint_cannot_override_owned_safety_stop(tmp_path,text,kind):
 h=PanelStand(tmp_path)
 try:
  await enter(h,True)
  for _ in range(20):
   e=h.state.game_engine_state
   if e.phase=='playing':break
   await tick(h,h.app._game_timer_scopes['stand'][-1]-h.harness.clock.now())
  if 'stand' in h.app._active_audio:await h.done()
  wrong=next(i for i in ge.game_answer_buttons(e) if i not in (7,e.pattern[0]))
  assert (await h.key(wrong))['reason']=='game_sequence_retry'
  lease=dict(h.app._active_audio['stand']);assert lease['content_id']=='GAME_HINT'
  result=await h.stand.inject('text',{'text':text},'stand')
  assert result['reason']==kind and h.state.mode=='safety_stop'
  frame=h.app.led.output.snapshot()
  await h.done(lease)
  assert h.state.mode=='safety_stop' and h.state.support_alert_kind==kind
  assert h.app.led.output.snapshot()==frame
  op=h.stand.operator.snapshot()
  assert [x['data']['kind'] for x in op['items'] if x['kind']=='alert_opened']==[kind]
 finally:await h.close()
