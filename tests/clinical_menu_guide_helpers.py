"""Offline, fake AEC readiness, synthetic frames and transcripts only."""
import asyncio,json,pytest
from contextlib import asynccontextmanager
@asynccontextmanager
async def tutorial_capture():
 async with name_capture(hint=False) as (h,s,_):
  await complete(h,s)
  await key(h,s,7)
  await complete(h,s)
  await key(h,s,4)
  await complete(h,s)
  await h.send('ExhibitionOnboardingComplete')
  if h.state.active_audio_id=='SECTION_ROOT':
   await playback_started(h)
   await complete(h,s)
  assert h.state.active_audio_id=='PHRASE_008'
  await playback_started(h)
  yield h,s
from test_asr_natural_completion_races import key,sync_sequence
from test_game_prompt_capture_continuity import complete,completions
from test_name_hint_capture_continuity import name_capture,playback_started
from test_headless_capture_discontinuity import frames
from app.foundation.s2s import STTResult
pytestmark=pytest.mark.asyncio
Q='Мишка, а что такое новая сказка?'
S='Мишка, а что такое своя история?'
B='Здравствуйте, Семён Геннадьевич, как вы поживаете?'
A='Мне шесть с половиной'
W='Мишка'
H='Мне нужна помощь'
def snap(h,s):
 st=h.state
 return dict(mode=st.mode,audio=st.active_audio_id,stage=st.scene_menu_phase,sub=st.substate,gate=s._headless_audio_accepting(),age=st.age_years,
  lit=[str(k) for k,v in h.app.led.output.snapshot().items() if v],safety=st.safety_severity)
async def say(h,s,text,confidence=.99,n=12):
 sync_sequence(h,s)
 received=[];updates=[];t=[]
 go=asyncio.Event()
 def mark(k):t.append([k,snap(h,s)])
 class ASR:
  async def transcribe(self,audio,cancelled):
   received.append(len(audio.samples));mark('asr')
   await go.wait()
   return STTResult(text,confidence,0.,confidence<.5)
 async def updated(sid,r):updates.append(r['reason'])
 h.app.s2s_audio.recognizer=ASR()
 h.app.audio_update_hook=updated
 mark('start')
 try:
  for i in range(n):
   await frames(s,.25,1)
   if snap(h,s)!=t[-1][1]:mark((i+1)*32)
  await frames(s,0.,18)
  mark('waiting')
 finally:go.set()
 await asyncio.wait_for(completions(h),3)
 mark('final')
 return dict(text=text,conf=confidence,n=n,pcm=received,updates=updates,steps=t,render=h.render.texts[-1:] if h.state.active_audio_id else [])
async def decline(h,s):
 await complete(h,s)
 await h.send('ExhibitionMenuWaveComplete',{'token':h.app.sessions.get(h.sid).cancellation_token})
 await complete(h,s)
 d=await say(h,s,'Нет')
 assert h.state.mode=='menu_ready',d
 return d
@asynccontextmanager
async def scene(where):
 if where=='age':
  async with name_capture(hint=False) as (h,s,_):
   await complete(h,s)
   await key(h,s,7)
   await complete(h,s)
   try:yield h,s
   finally:await h.app._cleanup_session_resources(h.sid)
 else:
  async with tutorial_capture() as (h,s):
   if where!='tour':
    await decline(h,s)
    if h.state.active_audio_id=='SECTION_ROOT':
     await playback_started(h)
     await complete(h,s)
    if where in ['story','story_ready']:
     await key(h,s,3)
     await playback_started(h)
     if where=='story_ready':
      await complete(h,s)
      if h.state.active_audio_id:await complete(h,s)
      if 'repeat' in str(h.state.scene_menu_phase):await say(h,s,'Нет')
   try:yield h,s
   finally:await h.app._cleanup_session_resources(h.sid)
