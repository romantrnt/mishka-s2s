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
@pytest.mark.parametrize('where',['tour','story'])
@pytest.mark.parametrize('kind',['missing','unobserved','expired','binding','budget','verified'])
async def test_guide_cannot_substitute_a_backend_receipt(where,kind):
 async with scene(where) as (h,s):
  c=None if kind=='missing' else await contract(**({'context_ceiling':4096} if kind=='budget' else {}))
  if kind=='unobserved':c._observed=None
  if kind=='expired':c.receipt=replace(c.receipt,expires_at=0)
  model=MODEL+'-other' if kind=='binding' else MODEL
  llm=OllamaLLMProvider(URL,model,1,story_backend_contract=c)
  mini=OllamaMiniLLMValidator(URL,model,story_backend_contract=c)
  llm._request=lambda *a,**k:pytest.fail('guide must not generate a story or make model requests')
  mini._request=lambda *a,**k:pytest.fail('closed public guide must not send child speech to a model')
  h.app.bounded_s2s.llm=llm
  h.app.bounded_s2s.response_validator=AsyncResponseValidator(mini=mini)
  assert PersonalStoryService(h.app.bounded_s2s).capable()==(kind=='verified')
  before=c._observed if c else None
  d=await say(h,s,S if where=='story' else Q)
  assert d['updates']==['story_menu_guide'],d
  expected=(STORY_GUIDE_CREATE if where=='story' else STORY_GUIDE_NEW) if kind=='verified' else (STORY_GUIDE_PICK if where=='story' else STORY_GUIDE_ROOT)
  assert h.render.texts[-1]==expected
  assert ('Я придумаю' in expected)==(kind=='verified' and where=='story')
  if c:assert c._observed==before
  assert s._pcm_owner_current(h.played[-1],None)

@pytest.mark.asyncio
async def test_receipt_gain_then_loss_keeps_story_slots_and_six_owner():
 from clinical_menu_guide_helpers import complete,key
 async with scene('story') as (h,s):
  c=await contract()
  llm=OllamaLLMProvider(URL,MODEL,1,story_backend_contract=c)
  mini=OllamaMiniLLMValidator(URL,MODEL,story_backend_contract=c)
  llm._request=lambda *a,**k:pytest.fail('no story generation requested')
  mini._request=lambda *a,**k:pytest.fail('no remote validation for public guide')
  h.app.bounded_s2s.llm=llm
  h.app.bounded_s2s.response_validator=AsyncResponseValidator(mini=mini)
  original=list(h.state.scene_menu_descriptor['items'])
  await say(h,s,S)
  assert h.render.texts[-1]==STORY_GUIDE_CREATE
  assert 6 in h.state.scene_menu_descriptor['buttons']
  assert h.state.scene_menu_descriptor['items']==original
  old=h.played[-1]
  await complete(h,s)
  c._observed=None
  await say(h,s,S)
  assert h.state.active_audio_id=='STORY_GUIDE' and h.render.texts[-1]==STORY_GUIDE_PICK
  assert 6 not in h.state.scene_menu_descriptor['buttons']
  assert h.state.scene_menu_descriptor['items']==original
  assert not s._pcm_owner_current(old,None)
  await complete(h,s)
  # The ordinary unavailable response still uses its normal validator; fake its reply.
  from test_story_backend_context import response
  mini._request=lambda *a,**k:response()
  await key(h,s,6)
  assert h.state.active_audio_id=='DIALOGUE_FINISH'
  current=dict(h.app._active_audio[h.sid])
  await key(h,s,6)
  assert h.app._active_audio[h.sid]==current
