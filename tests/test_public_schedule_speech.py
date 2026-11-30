"""Public schedule instructions use the exact trusted-template boundary."""
import pytest
from app.foundation.canonical_services import SCHEDULE_GUEST_TEXT,SCHEDULE_MISSING_TEXT
from app.foundation.validation import ValidationDecision
from test_stand_menu_enabled_buttons import MenuStand

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[SCHEDULE_GUEST_TEXT,SCHEDULE_MISSING_TEXT])
async def test_only_exact_public_literals_use_trusted_validation(tmp_path,text):
 h=MenuStand(tmp_path)
 try:
  validator=h.app.bounded_s2s.response_validator;trusted=validator.validate_trusted;calls=[]
  async def deny(text,*args,**kwargs):
   calls.append('semantic');return ValidationDecision('block',False,'synthetic_denial',1.,'test',0.)
  async def approve(text,*args,**kwargs):
   calls.append('trusted');return await trusted(text,*args,**kwargs)
  validator.validate=deny;validator.validate_trusted=approve
  effect={'content_id':'TYPED_SCHEDULE','_schedule_public':True}
  assert await h.app._render_typed_audio('stand',text,effect,0,lambda:True) is not None
  assert calls==['trusted']
  calls.clear()
  assert await h.app._render_typed_audio('stand',text,{'content_id':'TYPED_SCHEDULE'},0,lambda:True) is None
  assert calls==['semantic']
  calls.clear()
  assert await h.app._render_typed_audio('stand','PRIVATE_ARBITRARY_FACT',effect,0,lambda:True) is None
  assert not calls
 finally:await h.close()
