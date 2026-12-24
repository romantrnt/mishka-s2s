from clinical_menu_guide_helpers import scene,snap,say,sync_sequence,complete,key,pytest,A,B,Q,S,W,H,asyncio
from app.foundation.scene_menus import STORY_GUIDE_NEW,STORY_GUIDE_ROOT,STORY_GUIDE_ASK,STORY_GUIDE_CREATE,story_guide_request
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
pytestmark=pytest.mark.asyncio

@pytest.mark.parametrize('val',[Q,Q[:-1],Q.lower().replace(',','').replace('?','.'),'Мишка! Что значит новая история','Мишка, что за новая сказка?','Мишка что такое своя сказка'])
async def test_confirmation(val):
 async with scene('tour') as (h,s):
  before=dict(h.app._active_audio[h.sid])
  d=await say(h,s,val)
  assert d['updates']==['story_menu_guide'] and h.state.mode=='menu_ready'
  assert h.state.active_audio_id=='STORY_GUIDE' and h.render.texts[-1] in (STORY_GUIDE_NEW,STORY_GUIDE_ROOT)
  assert s._pcm_owner_current(h.played[-1],None)
  assert not h.state.root_menu_heard
  handle=h.played[-1]
  sync_sequence(h,s)
  await h.send('AudioCompleted',{**before,'response_id':'PHRASE_008'})
  assert s._pcm_owner_current(handle,None)
  await key(h,s,3)
  assert not s._pcm_owner_current(handle,None) and h.state.mode=='personal_story_theme'

@pytest.mark.parametrize('val',[B,'Мама сказала Мишка что такое новая сказка','Мишка принёс новую сказку','Смотри, Мишка, какая сказка','Что такое своя история','Не надо рассказывать сказку','Мишка, что за погода','«Мишка, что такое новая сказка?»','Мишка, а что такое новая сказка? Мне нужна помощь.'])
async def test_not_guide(val):
 assert story_guide_request(val) in (None,'question')
 async with scene('tour') as (h,s):
  d=await say(h,s,val)
  assert 'story_menu_guide' not in d['updates']
  if val==B or val.startswith('Что такое'):
   assert h.state.active_audio_id=='PHRASE_008'

@pytest.mark.parametrize('where',['tour','ready','story','story_ready'])
async def test_help(where):
 async with scene(where) as (h,s):
  await say(h,s,W)
  d=await say(h,s,H)
  assert h.state.mode=='safety_stop' and h.state.active_audio_id=='PHRASE_091',d
@pytest.mark.parametrize('where',['tour','story','ready'])
async def test_untrusted(where):
 async with scene(where) as (h,s):
  lease=h.state.playback_lease
  d=await say(h,s,Q,.12)
  assert h.state.playback_lease==lease and d['updates']==['audio_retry'],d
@pytest.mark.parametrize('where',['tour','story','ready'])
async def test_address_then_question(where):
 async with scene(where) as (h,s):
  from test_personal_story_service import engine
  f=engine('4-5')
  h.app.bounded_s2s.llm=f.llm
  h.app.bounded_s2s.response_validator=f.response_validator
  lease=h.state.playback_lease
  d=await say(h,s,W)
  if lease:
   assert h.state.playback_lease==lease
  else:
   assert h.render.texts[-1]==STORY_GUIDE_ASK
   await complete(h,s)
  n=len(h.render.texts)
  await say(h,s,W)
  assert len(h.render.texts)==n
  d=await say(h,s,'А что такое новая сказка')
  assert h.state.active_audio_id=='STORY_GUIDE',d
  assert s._pcm_owner_current(h.played[-1],None)
  await complete(h,s)
  assert h.state.active_audio_id is None and s._headless_audio_accepting()
  if where=='story':
   assert h.render.texts[-1]==STORY_GUIDE_CREATE
   await key(h,s,6)
   assert h.state.active_audio_id=='PERSONAL_STORY_TOPIC'
  else:
   await key(h,s,3)
   assert h.state.mode=='personal_story_theme'

@pytest.mark.parametrize('edge',['timeout','profile','change','hangup'])
async def test_expire(edge):
 async with scene('tour') as (h,s):
  await say(h,s,W)
  if edge=='timeout':h.clock[0]+=9.
  if edge=='profile':h.app._profile_context_generations[h.sid]=5
  if edge=='change':await key(h,s,3)
  if edge=='hangup':
   sync_sequence(h,s)
   await h.send('HandsetPlaced')
   if not h.app.canonical_runtime.sessions.get(h.sid):return
   assert not s._headless_audio_accepting()
   return
  d=await say(h,s,'Что такое своя история')
  assert 'story_menu_guide' not in d['updates']

@pytest.mark.parametrize('text,conf',[(A,.99),('Мне семь',.99),('Мне восемь',.99),('Мне пять или шесть',.99),(A,.14)])
async def test_age(text,conf):
 async with scene('age') as (h,s):
  at=[]
  before=h.render.synthesize
  async def delayed(*args,**kwargs):
   at.append(snap(h,s))
   h.clock[0]+=2.5
   assert at[-1]==snap(h,s)
   return await before(*args,**kwargs)
  h.render.synthesize=delayed
  d=await say(h,s,text,conf)
  assert dict(d['steps'])['asr']['age'] is None
  if text==A and conf>.9:
   assert at[0]['lit']==[str(BUTTON_FILL_ELEMENTS[6])] and at[0]['age']==6
   assert h.render.texts[-1]=='Тебе шесть с половиной. Спасибо!'
   assert s._pcm_owner_current(h.played[-1],None)
   await complete(h,s)
   assert h.state.active_audio_id=='PHRASE_107'
  elif text in ('Мне семь','Мне восемь'):
   assert h.state.active_audio_id=='PHRASE_107'
  elif conf<.5:
   assert h.state.age_years is None and not at and s._headless_audio_accepting()
  else:
   assert at[0]['age'] is None and len(at[0]['lit'])==7 and at[0]['audio']=='AGE_CLARIFY'

@pytest.mark.parametrize('where',['story','ready','tour'])
async def test_without_generator(where):
 from app.foundation.scene_menus import STORY_GUIDE_PICK
 async with scene(where) as (h,s):
  d=await say(h,s,S if where=='story' else Q)
  assert d['updates']==['story_menu_guide']
  assert h.render.texts[-1]==(STORY_GUIDE_PICK if where=='story' else STORY_GUIDE_ROOT)
  await complete(h,s,failed=True)
  assert h.state.active_audio_id is None and s._headless_audio_accepting()
  await key(h,s,7 if where=='story' else 3)
  assert h.state.mode in ('root_menu','menu_ready') if where=='story' else h.state.mode=='personal_story_theme'
@pytest.mark.parametrize('where',['story','ready','tour'])
async def test_with_generator(where):
 from test_personal_story_service import engine
 async with scene(where) as (h,s):
  f=engine('4-5')
  h.app.bounded_s2s.llm=f.llm
  h.app.bounded_s2s.response_validator=f.response_validator
  if where=='ready':
   await say(h,s,W)
   assert h.state.active_audio_id=='STORY_GUIDE'
  d=await say(h,s,S if where=='story' else Q)
  assert d['updates']==['story_menu_guide'],d
  assert h.render.texts[-1]==(STORY_GUIDE_CREATE if where=='story' else STORY_GUIDE_NEW)
  assert s._pcm_owner_current(h.played[-1],None)
  await complete(h,s)
  assert h.state.active_audio_id is None and s._headless_audio_accepting()
  if where!='story':await key(h,s,3)
  await key(h,s,6)
  assert h.state.active_audio_id=='PERSONAL_STORY_TOPIC'
async def test_real_controller():
 from app.foundation.stand import UARTLEDController
 async with scene('age') as (h,s):
  h.app.led=UARTLEDController(None,monotonic_now=h.app.monotonic_now,background_scheduler=False)
  led=h.app.led
  led.start_age_selection_wave(now=h.clock[0])
  h.render.entered.clear();h.render.block=asyncio.Event()
  job=asyncio.create_task(say(h,s,A))
  try:
   await asyncio.wait_for(h.render.entered.wait(),5)
   origin=h.clock[0]
   selected={str(BUTTON_FILL_ELEMENTS[6])}
   speaking={str(ch) for ch in BUTTON_FILL_ELEMENTS.values()}
   owner=h.state.playback_lease
   before=h.app.led.effect_snapshot()
   assert before['phase']=='age_confirmation'
   assert set(snap(h,s)['lit'])==selected
   played=len(h.played)
   # Check both sides of the actual acknowledgment boundary and then
   # the rest of the blocked render. Every frame has exactly the intended
   # fills, and the menu handoff cannot race ahead of this audio lease.
   for elapsed in (.1,.2,.3,.4,.47,.48,*[i/10 for i in range(5,27)]):
    h.clock[0]=origin+elapsed
    led.advance_effects(h.clock[0])
    current=snap(h,s)
    assert set(current['lit'])==(selected if elapsed<.48 else speaking),current
    assert current['mode']=='exhibition_age_complete' and current['age']==6
    assert current['audio']=='AGE_ACCEPTED' and h.state.playback_lease==owner
    assert not current['gate'] and len(h.played)==played and not job.done()
    assert h.app.led.effect_snapshot()['generation']==before['generation']
  finally:
   h.render.block.set()
   await job
  assert s._pcm_owner_current(h.played[-1],None)
  await complete(h,s)
  assert h.state.active_audio_id=='PHRASE_107'

async def test_repeat_over_title():
 from clinical_menu_guide_helpers import tutorial_capture,decline,playback_started
 async with tutorial_capture() as (h,s):
  try:
   await decline(h,s)
   assert h.state.active_audio_id=='SECTION_ROOT'
   await playback_started(h)
   lease=h.state.playback_lease
   d=await say(h,s,W)
   assert h.state.playback_lease==lease and d['updates']==['menu_guide_waiting']
   await complete(h,s)
   await say(h,s,W)
   assert h.state.active_audio_id=='STORY_GUIDE' and h.render.texts[-1]==STORY_GUIDE_ASK
   await complete(h,s)
   await say(h,s,W)
   assert h.state.active_audio_id is None
  finally:await h.app._cleanup_session_resources(h.sid)
@pytest.mark.parametrize('where',['tour','story','ready'])
async def test_short_noise(where):
 async with scene(where) as (h,s):
  lease=h.state.playback_lease
  d=await say(h,s,W,n=4)
  assert not d['pcm'] and h.state.playback_lease==lease
