"""Independent receipt and mixed-help checks on real software capture; no real devices/services."""
import asyncio
from dataclasses import replace
import pytest
from clinical_menu_guide_helpers import scene,say,sync_sequence,frames,completions,Q,S,W
from app.foundation.scene_menus import STORY_GUIDE_CREATE,STORY_GUIDE_NEW,STORY_GUIDE_PICK,STORY_GUIDE_ROOT
from app.foundation.s2s import OllamaLLMProvider,STTResult
from app.foundation.validation import OllamaMiniLLMValidator,AsyncResponseValidator
from app.foundation.personal_story import PersonalStoryService
from app.foundation.operator_monitor import OperatorMonitor
from test_story_backend_context import contract,URL,MODEL

@pytest.mark.asyncio
@pytest.mark.parametrize('where',['tour','ready','story'])
@pytest.mark.parametrize('first',[W,Q])
@pytest.mark.parametrize('after',['Мишка, пока. Мне нужна помощь.','Мне нужна помощь, Мишка, пока'])
async def test_buffered_mixed_help_keeps_one_signal_after_guide(where,first,after):
 async with scene(where) as (h,s):
  monitor=OperatorMonitor();h.app.technical_state_observer=monitor.observe
  sync_sequence(h,s);calls=[];updates=[];go=asyncio.Event();entered=asyncio.Event()
  class ASR:
   async def transcribe(self,audio,cancelled):
    calls.append(len(audio.samples));entered.set();await go.wait()
    return STTResult(first if len(calls)==1 else after,.99,0.)
  async def updated(sid,r):updates.append(r['reason'])
  h.app.s2s_audio.recognizer=ASR();h.app.audio_update_hook=updated
  try:
   for _ in range(2):
    await frames(s,.25,12);await frames(s,0.,18)
   assert entered.is_set() and len(calls)==1 and h.sid in h.app.s2s_audio._background_queued
  finally:
   go.set();await asyncio.wait_for(completions(h),5)
  assert h.state.mode=='safety_stop' and h.state.active_audio_id=='PHRASE_091',updates
  snap=monitor.snapshot();alert=snap['alert']
  assert alert['kind']=='help_requested' and not alert['adult_acknowledged'] and not alert['delivery_confirmed']
  assert len([i for i in snap['items'] if i['kind']=='alert_opened'])==1
  assert len(calls)==2 and updates[-1]=='help_requested'
