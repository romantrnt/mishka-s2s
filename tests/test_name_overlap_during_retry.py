"""Synthetic physical capture. Two utterances overlap in processing, not in audio."""
import pytest
import asyncio
from test_name_hint_capture_continuity import name_capture,frames,playback_started
from app.foundation.s2s import STTResult


def cursor(h,stand):
 h.seq = max(h.seq,h.app.sessions.get(h.sid).last_sequence,h.state.last_sequence_by_source.get('uart_audio',0),stand.device_sequence)
 stand.device_sequence = h.seq
 stand.adapter._last_received_sequence = h.seq

async def run(boundary,first='Меня зовут',second='Андрюша',control=None):
 async with name_capture() as (h,stand,recognized):
  app,sid=h.app,h.sid
  await h.complete()
  cursor(h,stand)
  entered,release = asyncio.Event(),asyncio.Event()
  classes=[];rejected=[];records=[]
  orig=app.safety_classifier.classify
  async def block(*args,**kwargs):
   classes.append(str(args[0]))
   if len(classes)==1:
    entered.set();await release.wait()
   return await orig(*args,**kwargs)
  app.safety_classifier.classify=block
  origlog=app._journal_voice_rejected
  def log(*args,**kw):
   rejected.append(kw.get('stage') or kw.get('reason'))
   return origlog(*args,**kw)
  app._journal_voice_rejected=log
  class R:
   async def transcribe(self,audio,cancelled):
    recognized.append(len(audio.samples))
    return STTResult(*[(first,.774,0.),(second,.676,0.),('Андрюша',.739,0.)][len(recognized)-1])
  app.s2s_audio.recognizer=R()
  def record(tag):
   p=app.s2s_audio.ingress.get(sid)
   records.append([tag,h.state.mode,h.state.substate,h.state.active_audio_id,h.state.display_name,
                   bool(p and p.active),len(app._audio_completions.get(sid,())),sid in app.s2s_audio._background_queued,
                   stand._headless_audio_accepting()])
  async def drain():
   for _ in range(10):
    pending=tuple(app._audio_completions.get(sid,()))
    if not pending:break
    await asyncio.wait_for(asyncio.gather(*pending,return_exceptions=True),4)
    await asyncio.sleep(0)
  async def utter():
   await frames(stand,.125,12);await frames(stand,0.,20)
  try:
   await utter()
   await asyncio.wait_for(entered.wait(),3);record('held')
   if boundary=='endpoint':await utter()
   if boundary=='active':await frames(stand,.125,12)
   if boundary=='preroll':await frames(stand,.125,4)
   if control:
    cursor(h,stand)
    if control=='button':await h.button(7)
    if control=='hangup':
     await h.send('HandsetPlaced')
     release.set();await drain()
     assert not app.sessions.get(sid) or not h.state.audio_open
     assert not app.canonical_runtime.sessions.get(sid) or not h.state.display_name
     return records,recognized,classes,rejected
    cursor(h,stand)
   record('next')
   release.set();await drain();record('released')
   if boundary in ('active','preroll'):
    await frames(stand,.25,12);await frames(stand,0.,20);await drain()
   if boundary in ('retry','postretry'):
    if h.state.active_audio_id:
     await playback_started(h)
     if boundary=='postretry':await h.complete()
    cursor(h,stand);await frames(stand,0.,40);await utter();await drain()
   record('end')
   return records,recognized,classes,rejected
  finally:
   release.set()

@pytest.mark.asyncio
@pytest.mark.parametrize('first',['Меня зовут','Саша или Андрей'])
@pytest.mark.parametrize('boundary',['endpoint','active','preroll'])
async def test_newer_name_beats_optional_negative_feedback(first,boundary):
    r,decoded,checked,dropped=await run(boundary,first)
    assert r[1][6:8]==[2,True] if boundary=='endpoint' else r[1][5]
    assert r[-1][1:5]==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша']
    assert len(decoded)==2 and checked==[first,'Андрюша'] and not dropped

@pytest.mark.asyncio
@pytest.mark.parametrize('boundary',['button','hangup'])
async def test_newer_name_cannot_restore_revoked_episode(boundary):
    r,decoded,checked,dropped=await run('endpoint','Саша или Андрей',control=boundary)
    if boundary=='button':
        assert r[-1][1:5]==['exhibition_age_prompt','exhibition_name_skipped_to_age','PHRASE_108',None]

@pytest.mark.asyncio
@pytest.mark.parametrize('first,second,reason,name',[
    ('Саша или Андрей','Мне нужна помощь','help_requested',None),
    ('Мне нужна помощь','Андрюша','help_requested',None),
    ('Андрюша','Полина','exhibition_age_question_started','Андрюша'),
])
async def test_never_skip_help_or_valid_answer(first,second,reason,name):
    r,decoded,checked,dropped=await run('endpoint',first,second)
    assert (r[-1][2],r[-1][4])==(reason,name)

@pytest.mark.asyncio
async def test_without_overlap_original_retry_and_quiet_capture_still_work():
    r,decoded,checked,dropped=await run('postretry','Саша или Андрей')
    assert r[2][2:4]==['exhibition_name_unrecognized','NAME_BUTTON_HINT']
    assert r[-1][1:5]==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша']

@pytest.mark.asyncio
async def test_second_capture_does_not_authorize_an_empty_answer():
    r,decoded,checked,dropped=await run('endpoint','Саша или Андрей','')
    assert r[-1][1]=='exhibition_name_capture' and r[-1][4] is None
