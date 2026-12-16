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
