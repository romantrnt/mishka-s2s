from test_contextual_game_flow import Harness
from test_scene_menu_runtime import Render
from test_game_audio_reminder_race import SPEECH,SILENCE
from app.foundation.s2s import MockSpeechRecognizer,TurnResult
import pytest,asyncio,json
pytestmark=pytest.mark.asyncio
def out(tag,**values):print('ROW',json.dumps(dict(tag=tag,**values),ensure_ascii=False),flush=True)
def chat(band='4-5'):
 h=Harness(mode='root_menu',band=band);r=Render()
 h.app.bounded_s2s.tts=h.app.bounded_s2s.voice=r
 return h,r
@pytest.mark.parametrize('band,delay,late',[('1-3',9,20),('4-5',8,18),('6-7',7,15)])
async def test_delay(band,delay,late):
 h,r=chat(band)
 try:
  a=h.app;sid=h.state.session_id
  await h.key(6)
  h.clock+=5
  await a.flush_dialogue_hints()
  assert h.state.active_audio_id=='DIALOGUE_INTRO' and len(r.texts)==1
  await h.done()
  base=h.clock
  events=[]
  for i in range(1,220):
   h.clock=base+.5*i
   await a.flush_dialogue_hints()
   if h.state.active_audio_id:
    events.append(round(h.clock-base,3))
    await h.done()
  out('timing',band=band,events=events,words=r.texts)
  assert events==[delay,delay+late]
  assert r.texts[0]=={'1-3':'Поговорим про котёнка?', '4-5':'Поговорим про зверей или про машины?', '6-7':'Поболтаем про космос или про океан?'}[band]
  assert len(set(r.texts))==3 and not h.model.calls and 'button_7' in h.state.expected_inputs
 finally:await h.close()

@pytest.mark.parametrize('action',['empty','weak','double','refuse','refuse-empty','unanswered','answer','after','too-short','stop','after-back','pending','after-end','held-input','stale','reopen','help','unassigned5','urgent'])
async def test_first(action):
 h,r=chat()
 try:
  a=h.app;sid=h.state.session_id
  def hint():return a._engagement_owners.get(sid,{}).get('dialogue_hint')
  await h.key(6);await h.done()
  start=h.clock;h.clock=start+6.04
  async def audio(text='',confidence=.99,data=SPEECH+SILENCE):
   h.seq+=1;a.s2s_audio.recognizer=MockSpeechRecognizer(text,confidence)
   await a.receive_audio_async(sid,data,h.seq,wait_for_turn=True)
  if action in ('empty','weak','double','after-back','after-end','after'):
   await audio('Хм',.16) if action=='weak' else await audio()
   assert h.state.active_audio_id=='DIALOGUE_RECOVERY'
   await h.done()
   if action=='double':
    await audio()
    if h.state.active_audio_id:await h.done()
   if action=='after-back':await h.key(7)
   if action=='after-end':await h.send('HandsetPlaced')
   if action=='after':await h.send('SpeechReceived',text='Расскажи про звёзды')
  elif action=='too-short':await audio(data=SPEECH[:512]+SILENCE)
  elif action=='urgent':await audio('Мне трудно дышать')
  elif action=='help':await audio('Мне нужна помощь')
  elif action=='unassigned5':await h.key(5)
  elif action in ('unanswered','refuse-empty'):
   async def empty(*args,**kwargs):return TurnResult((),(),False)
   a.bounded_s2s.run_text_turn=empty
   await h.send('SpeechReceived',text='Не хочу говорить' if action=='refuse-empty' else 'Расскажи про звёзды')
   assert h.state.active_audio_id=='PHRASE_104'
   await h.done()
  elif action in ('refuse','answer','stop'):
   await h.send('SpeechReceived',text={'refuse':'Не хочу говорить','answer':'Мне интересен космос','stop':'Стоп'}[action])
  elif action=='reopen':
   await h.key(7);await h.done()
   await h.key(6);await h.done()
  elif action=='pending':
   h.clock=start+9; await a.flush_dialogue_hints()
   if h.state.active_audio_id:await h.done()
   await audio()
   if h.state.active_audio_id:await h.done()
  elif action=='held-input':
   await audio(data=SPEECH[:512]);h.clock=start+23
   await a.flush_dialogue_hints()
   assert len(r.texts)==1
   await audio(data=SILENCE);h.clock+=1
   await a.flush_dialogue_hints()
   assert len(r.texts)==1
  elif action=='stale':
   orig=a._receive_canonical_event
   async def race(e,*args,**kw):
    if e.source=='dialogue_wait':await h.key(7)
    return await orig(e,*args,**kw)
   a._receive_canonical_event=race
  old=len(r.texts);pending=hint();events=[]
  for _ in range(75):
   h.clock+=1
   await a.flush_dialogue_hints()
   if h.state.active_audio_id=='DIALOGUE_RECOVERY':
    events.append(round(h.clock-start,2));await h.done()
  out(action,events=events,text=r.texts,pending=pending,mode=h.state.mode)
  if action in ('unanswered','empty','weak'):
   assert len(events)==1 and len(r.texts)==old+1 and r.texts[-1]=='Можно сказать одно слово. Я подожду.'
  elif action in ('too-short','held-input','reopen','unassigned5'):assert len(events)==2
  else:assert events==[]
  assert not hint()
 finally:await h.close()

