from test_free_chat_entry import chat,out
from test_scene_menu_runtime import Harness
from test_game_audio_reminder_race import SPEECH,SILENCE
from app.foundation.s2s import STTResult
import asyncio,pytest
pytestmark=pytest.mark.asyncio
@pytest.mark.parametrize('change',['back','down','urgent','reset','help'])
async def test_late_render(change):
 h=Harness(band='4-5')
 release=asyncio.Event();entered=asyncio.Event();pending=None
 try:
  a=h.app
  await h.button(6);await h.release(6);await h.complete()
  orig=h.render.synthesize
  async def slow(text,*args,**kwargs):
   if 'Можно и про другое' in text:
    entered.set()
    try:await release.wait()
    except asyncio.CancelledError:pass
   return await orig(text,*args,**kwargs)
  h.render.synthesize=slow
  a.monotonic_now=lambda:due
  due=a._engagement_owners[h.sid]['dialogue_hint'][1]+.01
  pending=asyncio.create_task(a.flush_dialogue_hints())
  await asyncio.wait_for(entered.wait(),3)
  if change=='back':await h.button(7)
  if change=='down':await h.send('HandsetPlaced')
  if change=='urgent':await h.send('SpeechReceived',text='Мне трудно дышать')
  if change=='help':await h.send('SpeechReceived',text='Мне нужна помощь')
  if change=='reset':await h.send('SessionReset')
  release.set()
  await asyncio.gather(pending,return_exceptions=True)
  ids=[x.response_id for x in h.played]
  out(change,ids=ids,mode=getattr(a.canonical_runtime.sessions.get(h.sid),'mode',None))
  assert 'DIALOGUE_RECOVERY' not in ids
  assert not a._engagement_owners.get(h.sid,{}).get('dialogue_hint')
 finally:
  release.set()
  if pending:await asyncio.gather(pending,return_exceptions=True)
  await h.close()

@pytest.mark.parametrize('mode',['weak','clear','refusal','quiet','blocked','stop'])
async def test_trace(mode):
 h,r=chat();a=h.app;sid=h.state.session_id
 release=asyncio.Event();entered=asyncio.Event();pending=None
 class Slow:
  async def transcribe(self,audio,cancelled):
   entered.set();await release.wait()
   return STTResult({'refusal':'Не хочу говорить','stop':'Стоп'}.get(mode,'Мне интересен космос'),.12 if mode=='weak' else .99,.02)
 try:
  h.clock=4.916
  await h.key(6)
  h.clock=12.306
  await h.done()
  if mode!='quiet':
   h.clock=12.306+6.04
   a.s2s_audio.recognizer=Slow();h.seq+=1
   pending=asyncio.create_task(a.receive_audio_async(sid,SPEECH+SILENCE,h.seq,wait_for_turn=True))
   await asyncio.wait_for(entered.wait(),2)
   h.clock=12.306+6.344
   if mode!='blocked':
    release.set();await pending
    if h.state.active_audio_id=='DIALOGUE_RECOVERY':
     h.clock+=.6;await h.done()
  seen=[]
  for delay in [7.5,8.,8.25,9.,12.,13.043]:
   h.clock=12.306+delay
   await a.flush_dialogue_hints()
   if h.state.active_audio_id=='DIALOGUE_RECOVERY':
    seen.append(delay);await h.done()
  await h.send('HandsetPlaced')
  release.set()
  if pending:await asyncio.gather(pending,return_exceptions=True)
  before=len(r.texts);h.clock+=75
  await a.flush_dialogue_hints()
  out(mode,events=seen,text=r.texts,post=len(r.texts)-before)
  assert len(r.texts)==before
  assert seen==([8.] if mode=='quiet' else [])
 finally:
  release.set()
  if pending:await asyncio.gather(pending,return_exceptions=True)
  await h.close()

async def test_monitor():
 h,r=chat();a=h.app;monitor=None
 try:
  await h.key(6);await h.done();start=h.clock
  a.background_scheduler=True;a._start_engagement_monitor();monitor=a._engagement_task
  h.clock=start+7.999;await asyncio.sleep(.31)
  assert len(r.texts)==1
  h.clock=start+8
  for _ in range(25):
   await asyncio.sleep(.04)
   # The renderer records text before playback has acquired its lease.
   if len(r.texts)==2 and h.state.session_id in a._active_audio:break
  assert len(r.texts)==2 and h.state.session_id in a._active_audio
  await h.done();await h.key(7)
  n=len(r.texts);h.clock+=60;await asyncio.sleep(.31)
  assert len(r.texts)==n
 finally:
  a.background_scheduler=False
  if monitor:monitor.cancel();await asyncio.gather(monitor,return_exceptions=True)
  await h.close()

