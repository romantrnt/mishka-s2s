"""One finite public context slot, real Ollama request builder, no live model."""
import json
import pytest
from test_opening_subject import setup,hear
from test_night_starter_feeder_acceptance import approved_fixture_cue
from test_home_mixed_help_request import start
from test_opening_subject_boundaries import prepare,drain
from test_card_doctors_profile import doctor_card
from test_home_mixed_help_confidence import pcm

@pytest.mark.asyncio
@pytest.mark.parametrize('band,age,words,invite',[
 ('1-3',2,'Да','Привет! Во что любишь играть?'),
 ('4-5',5,'Первое','Привет! Как сегодня прошёл твой день?'),
 ('6-7',7,'Второе','Привет! Как сегодня прошёл твой день?'),
 ('3-5',None,'Да','Привет! Как сегодня прошёл твой день?')])
@pytest.mark.parametrize('entry',['button','quiet'])
async def test_completed_invitation_one_request(monkeypatch,tmp_path,band,age,words,invite,entry):
 h,requests=await setup(monkeypatch,tmp_path,band if band!='3-5' else '4-5',warmup=False)
 try:
  approved_fixture_cue(monkeypatch,invite)
  h.state.age_years=age;h.state.age_band=band
  if entry=='quiet':
   h.app.canonical_runtime.exhibition_mode=True
   h.state.mode='menu_ready';h.state.interaction_route='panel';h.state.handset='down';h.state.silent_mode=True
  await h.key(6)
  if entry=='quiet':
   await h.send('HandsetLifted')
   if h.state.active_audio_id=='RINGTONE':await h.done()
  memory=h.state.dialogue_memory
  assert h.state.active_audio_id=='DIALOGUE_INTRO'
  assert memory.opening_subject[1][0]=='invitation' and not memory.opening_subject[1][2]
  lease=dict(h.app._active_audio[h.state.session_id]);assert not requests
  await h.done()
  assert memory.opening_subject[1][2] and memory.opening_subject[1][3]==invite
  assert 'opening_subject' not in json.dumps(h.state.snapshot(),ensure_ascii=False)
  assert not any('chat_cue' in owner or 'pending_chat_cue' in owner for owner in h.app._engagement_owners.values())
  await hear(h,words)
  assert len(requests)==1
  prompt=requests[0]['messages'][0]['content']
  assert prompt.count('OPENING_TOPIC_DATA=')==1 and 'CHAT_OPENING_DATA=' not in prompt
  assert 'OPENING_TOPIC_DATA='+json.dumps(invite,ensure_ascii=False) in prompt
  assert 'Это открытое приглашение.' in prompt and 'порядку вариантов' not in prompt
  assert memory.opening_subject is None
  assert 'OPENING_TOPIC_DATA=' not in h.app.conversation_contexts[h.state.session_id].system_prompt
  # A replayed completion cannot seed the consumed invitation a second time.
  await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO'})
  assert memory.opening_subject is None
  h.clock+=1;await hear(h,'Расскажи еще!')
  assert len(requests)==2 and 'OPENING_TOPIC_DATA=' not in json.dumps(requests[1]['messages'],ensure_ascii=False)
 finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['interruption','failure','back'])
async def test_unfinished_invitation_never_reaches_model(monkeypatch,tmp_path,kind):
 approved_fixture_cue(monkeypatch,"Как сегодня прошёл твой день?")
 h,requests=await setup(monkeypatch,tmp_path)
 try:
  await h.key(6);lease=dict(h.app._active_audio[h.state.session_id])
  if kind=='interruption':await hear(h,'Хочу про поезда')
  elif kind=='failure':await h.send('AudioFailed',{**lease,'response_id':'DIALOGUE_INTRO'})
  else:
   await h.key(7)
   if h.state.active_audio_id:await h.done()
   await h.key(6);await h.done()
   # Only the fresh completed invitation may qualify, never the cancelled lease.
   fresh=h.state.dialogue_memory.opening_subject
   await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO'})
   assert h.state.dialogue_memory.opening_subject==fresh
   return
  assert h.state.dialogue_memory.opening_subject is None
  await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO'})
  assert h.state.dialogue_memory.opening_subject is None
  if not requests:await hear(h,'Первое')
  assert all('OPENING_TOPIC_DATA=' not in json.dumps(x['messages'],ensure_ascii=False) for x in requests)
 finally:await h.close()

@pytest.mark.asyncio
async def test_weak_retry_preserves_only_finished_invitation(monkeypatch,tmp_path):
 approved_fixture_cue(monkeypatch,"Как сегодня прошёл твой день?")
 h,requests=await setup(monkeypatch,tmp_path)
 try:
  await h.key(6);await h.done();slot=h.state.dialogue_memory.opening_subject
  await hear(h,'Первое',weak=True)
  if h.state.active_audio_id:await h.done()
  assert h.state.dialogue_memory.opening_subject==slot and not requests
  h.clock+=1;await hear(h,'Второе')
  assert len(requests)==1 and requests[0]['messages'][0]['content'].count('OPENING_TOPIC_DATA=')==1
  assert h.state.dialogue_memory.opening_subject is None
 finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('card,boundary',[(card,b) for card in [False,True] for b in ['back','down','end','replace'] if card or b!='replace'])
async def test_invitation_owner_reset(tmp_path,monkeypatch,card,boundary):
 approved_fixture_cue(monkeypatch,"Как сегодня прошёл твой день?")
 h,requests=await prepare(tmp_path,monkeypatch,card)
 try:
  await h.key(6);await drain(h)
  slot=h.state.dialogue_memory.opening_subject
  assert slot[1][0]=='invitation' and slot[1][2]
  if boundary=='back':await h.key(7)
  elif boundary=='down':await h.simulator.action({'action':'handset','state':'down'})
  elif boundary=='end':await h.control('end')
  else:
   h.client.value=doctor_card(['SYNTHETIC NEXT']);h.client.events.append({'kind':'patient_ready'})
   await h.boundary.step()
  assert not h.state or h.state.dialogue_memory.opening_subject is None
  assert not requests
 finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('question',['Почему?','Зачем?','А как?'])
async def test_short_elliptical_followup_uses_existing_topic_parser(monkeypatch,tmp_path,question):
 h,requests=await setup(monkeypatch,tmp_path)
 try:
  await hear(h,'Давай поговорим про облака');await h.done()
  await hear(h,question)
  assert len(requests)==1
  prompt=requests[0]['messages'][0]['content']
  assert 'OPENING_TOPIC_DATA="облако"' in prompt
  assert 'CHAT_OPENING_DATA=' not in prompt and prompt.count('OPENING_TOPIC_DATA=')==1
  assert h.state.dialogue_memory.opening_subject is None
 finally:await h.close()
