from clinical_menu_guide_helpers import scene,snap,say,sync_sequence,complete,completions,key,pytest,frames,STTResult,A,B,Q,S,W,H,asyncio
pytestmark=pytest.mark.asyncio
@pytest.mark.parametrize('where',['tour','ready','story'])
@pytest.mark.parametrize('first',[W,Q,B])
@pytest.mark.parametrize('after',[H,'Мне трудно дышать'])
async def test_buffered(where,first,after):
 async with scene(where) as (h,s):
  sync_sequence(h,s);calls=[];updates=[]
  go=asyncio.Event();enter=asyncio.Event()
  class ASR:
   async def transcribe(self,audio,cancelled):
    calls.append(len(audio.samples));enter.set()
    await go.wait()
    return STTResult(first if len(calls)==1 else after,.99,0.)
  async def updated(sid,r):updates.append(r['reason'])
  h.app.s2s_audio.recognizer=ASR()
  h.app.audio_update_hook=updated
  try:
   for _ in range(2):
    await frames(s,.25,12)
    await frames(s,0.,18)
   assert enter.is_set() and len(calls)==1
   assert h.sid in h.app.s2s_audio._background_queued
  finally:
   go.set()
   await asyncio.wait_for(completions(h),5)
  print("QUEUE",where,first[:12],after[:8],calls,updates,h.state.mode,h.state.safety_severity,flush=True)
  assert h.state.safety_severity==('concern' if after==H else 'urgent')
  assert h.state.active_audio_id=='PHRASE_091'

@pytest.mark.parametrize('where',['tour','ready','story'])
async def test_partial(where):
 async with scene(where) as (h,s):
  sync_sequence(h,s);calls=[];updates=[]
  go=asyncio.Event();enter=asyncio.Event()
  class ASR:
   async def transcribe(self,audio,cancelled):
    calls.append(len(audio.samples));enter.set()
    await go.wait()
    return STTResult(Q if len(calls)==1 else H,.99,0.)
  async def updated(sid,r):updates.append(r['reason'])
  h.app.s2s_audio.recognizer=ASR()
  h.app.audio_update_hook=updated
  try:
   await frames(s,.25,12)
   await frames(s,0.,18)
   await frames(s,.25,6)
   assert enter.is_set() and len(calls)==1
  finally:
   go.set()
   await asyncio.wait_for(completions(h),5)
  await frames(s,.25,6)
  await frames(s,0.,18)
  await asyncio.wait_for(completions(h),5)
  print('PARTIAL',where,calls,updates,flush=True)
  assert h.state.safety_severity=='concern' and h.state.active_audio_id=='PHRASE_091'
