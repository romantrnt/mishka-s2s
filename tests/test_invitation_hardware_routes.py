"""Actual stand silent-entry/lift routes, controlled PCM and real JSON request builder."""
import json
import pytest
from test_panel_session_actions import PanelStand
from test_handset_menu_refresh import silent_entry
from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install,catalogue
from test_opening_subject_boundaries import drain
from test_home_mixed_help_confidence import pcm

@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True])
@pytest.mark.parametrize('entry',['lift_then6','quiet6_then_lift'])
async def test_completed_invitation_on_real_stand_routes(tmp_path,monkeypatch,card,entry):
 calls=wire(monkeypatch,'{"type":"say","text":"Давай узнаем вместе!"}')
 h=PanelStand(tmp_path,identity=card)
 try:
  install(h);h.app.canonical_runtime.stories=catalogue(tmp_path)
  h.app.audio.play_pcm_stream_owned=lambda *args,**kwargs:None
  await silent_entry(h,identity=card)
  if entry=='quiet6_then_lift':
   await h.key(6);assert h.state.mode=='awaiting_handset'
  await h.simulator.action({'action':'handset','state':'up'})
  await drain(h)
  if entry=='lift_then6':
   assert h.state.mode in ('root_menu','menu_ready')
   await h.key(6);await drain(h)
  assert h.state.mode=='bear_dialogue' and not calls
  assert h.state.dialogue_memory.opening_subject is None
  context=h.app.conversation_contexts['stand']
  assert context.history and context.history[-1][0]==''
  invitation=context.history[-1][1]
  assert '?' not in invitation
  result,_=await pcm(h,'Второе',.99)
  assert result['reason']=='dialogue_turn' and len(calls)==1
  prompt=calls[0]['messages'][0]['content']
  assert 'OPENING_TOPIC_DATA=' not in prompt
  assert {'role':'assistant','content':invitation} in calls[0]['messages']
  assert 'CHAT_OPENING_DATA=' not in prompt
  assert h.state.dialogue_memory.opening_subject is None
  assert not h.stand.operator.snapshot()['alert']
 finally:await h.close()
