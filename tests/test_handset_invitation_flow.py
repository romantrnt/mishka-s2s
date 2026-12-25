"""A handset invitation owns one real action, not a generic voice bypass."""
import asyncio
import pytest
from test_panel_session_actions import PanelStand
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS,BUTTON_FILL_ELEMENTS

@pytest.mark.asyncio
async def test_silent_root_and_story_selection_ring_then_play_exact_story(tmp_path):
 h=PanelStand(tmp_path)
 try:
  await h.control('start')
  assert h.stand.panel_snapshot()['session']['enabled_buttons']==list(range(1,8))
  assert {k for k,v in h.app.led.output.snapshot().items() if v} == {"1","3","5","6","9","10","13","14","16"}
  await h.key(2)
  assert h.state.mode=='fixed_story_menu'
  assert h.state.scene_menu_descriptor['buttons']==[1,2,3,4,5,7]
  assert not h.app._active_audio
  effects=h.app.led.exhibition_effects
  assert effects.breathing_phase=='handset_required'
  assert effects._breathing_elements==frozenset(BUTTON_DIGIT_ELEMENTS[b][1] for b in range(1,6))
  page=h.state.scene_menu_descriptor
  selected=page['items'][4]['id']
  await h.key(5)
  assert h.state.mode=='awaiting_handset'
  assert h.app._active_audio['stand']['content_id']=='RINGTONE'
  ring=dict(h.app._active_audio['stand'])
  await h.edge(5);await h.edge(5,'release')
  assert h.app._active_audio['stand']['playback_id']==ring['playback_id']
  await h.simulator.action({'action':'handset','state':'up'})
  assert h.app._active_audio['stand']==ring and h.state.pickup_ring_pending
  await h.done()
  assert h.state.mode=='fixed_story_playing' and h.state.active_story_id==selected
  assert h.app._active_audio['stand']['content_id']==selected
  await h.done(ring)
  assert h.state.mode=='fixed_story_playing' and h.app._active_audio['stand']['content_id']==selected
 finally:await h.close()

@pytest.mark.asyncio
async def test_ring_cancel_returns_chooser_and_old_callback_cannot_relaunch(tmp_path):
 from test_handset_menu_refresh import buffered_stand
 h=buffered_stand(tmp_path)
 try:
  await h.control('start');await h.key(2);await h.key(1)
  ring=dict(h.app._active_audio['stand'])
  await h.key(7)
  assert h.state.mode=='fixed_story_menu' and not h.app._active_audio
  await h.done(ring)
  assert h.state.mode=='fixed_story_menu' and not h.app._active_audio
  await h.simulator.action({'action':'handset','state':'up'})
  assert h.state.mode=='fixed_story_menu'
  assert h.app._active_audio['stand']['content_id']=='WELCOME_RING'
  await h.done()
  assert h.app._active_audio['stand']['content_id']=='MENU_FIXED_STORY'
 finally:await h.close()

@pytest.mark.asyncio
async def test_bear_ring_is_only_audio_exception_down_and_end_revokes_it(tmp_path):
 h=PanelStand(tmp_path)
 try:
  await h.control('start');await h.key(6)
  assert h.state.mode=='awaiting_handset' and not h.state.audio_open
  assert h.app._active_audio['stand']['content_id']=='RINGTONE'
  ring=dict(h.app._active_audio['stand'])
  await h.control('end');await h.done(ring)
  assert not h.app._active_audio and not h.state.interaction_open
  assert not any(h.app.led.output.snapshot().values())
 finally:await h.close()

@pytest.mark.asyncio
async def test_day_has_exact_three_stable_choices_and_rings_selected_date(tmp_path):
 h=PanelStand(tmp_path)
 try:
  await h.control('start');await h.key(7)
  assert [x['id'] for x in h.state.scene_menu_descriptor['items']]==['schedule','date','weather']
  assert h.state.scene_menu_descriptor['buttons']==[1,2,3,7]
  await h.key(2)
  assert h.app._active_audio['stand']['content_id']=='RINGTONE' and h.state.pending_tool=='date'
  await h.simulator.action({'action':'handset','state':'up'})
  assert h.state.active_audio_id=='RINGTONE' and h.state.pickup_ring_pending
  await h.done()
  assert h.state.mode=='schedule_weather' and h.app._active_audio['stand']['content_id']=='TYPED_DATE'
 finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('button, target', [(3,'personal_story_playing'), (6,'bear_dialogue'), (4,'support_menu')])
async def test_selected_voice_activity_starts_once_after_lift(tmp_path, button, target):
 h=PanelStand(tmp_path)
 try:
  h.app.audio._private_stream_play=None  # This fixture captures complete PCM only.
  await h.control('start');await h.key(button)
  if button==3:
   assert h.state.mode=='personal_story_theme'
   assert h.state.scene_menu_descriptor['items'][0]['slot']==1
   await h.key(1)
  assert h.state.mode=='awaiting_handset'
  ring=dict(h.app._active_audio['stand'])
  await h.done(ring)
  assert h.state.mode=='awaiting_handset' and not h.app._active_audio
  await h.simulator.action({'action':'handset','state':'up'})
  assert h.state.pickup_ring_pending and h.state.active_audio_id=='WELCOME_RING'
  welcome=dict(h.app._active_audio['stand'])
  await h.done(welcome)
  assert not h.state.pickup_ring_pending
  assert h.state.mode==target
  current=dict(h.app._active_audio['stand'])
  assert current['content_id'] not in {'RINGTONE', 'WELCOME_RING'}
  await h.done(ring)
  await h.done(welcome)
  assert h.state.handset=='up' and h.state.mode==target
  assert h.app._active_audio['stand']==current
 finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['story', 'date', 'bear_dialogue'])
async def test_hangup_during_pickup_ring_cancels_deferred_voice_action(tmp_path, kind):
 h=PanelStand(tmp_path)
 try:
  await h.control('start')
  if kind=='story':
   await h.key(2);await h.key(1)
  elif kind=='date':
   await h.key(7);await h.key(2)
  else:
   await h.key(6)
  assert h.app._active_audio['stand']['content_id']=='RINGTONE'
  await h.simulator.action({'action':'handset','state':'up'})
  ring=dict(h.app._active_audio['stand'])
  assert ring['content_id']=='RINGTONE' and h.state.pickup_ring_pending
  await h.simulator.action({'action':'handset','state':'down'})
  await h.done(ring)
  assert not h.app._active_audio
  assert h.state is None or not h.state.pickup_ring_pending
 finally:await h.close()

@pytest.mark.asyncio
async def test_game_menu_down_starts_the_three_silent_games_without_ringing(tmp_path):
 h=PanelStand(tmp_path)
 try:
  for button,game in [(2,'catch_light'),(4,'find_pair'),(5,'press_together')]:
   await h.control('start');await h.key(1)
   assert h.state.scene_menu_descriptor['buttons']==[1,2,3,4,5,7]
   await h.key(button)
   assert h.state.mode=='game_active' and h.state.active_game_id==game and not h.app._active_audio
   await h.control('end')
 finally:await h.close()



@pytest.mark.parametrize('snapshot_capability',['missing','non_callable','unknown'])
def test_invitation_frame_only_fades_digits_and_keeps_back_steady_then_cancels(snapshot_capability):
 from app.foundation.lighting import ExhibitionLightingEngine,LightingState
 class Output:
  def __init__(self):self.state=LightingState();self.frames=[]
  def clear_all(self):self.state.elements=dict.fromkeys(range(18),0)
  def set_elements(self,commands):
   self.frames.append(tuple(commands))
   for c in commands:self.state.elements[c.element_id]=c.state
 out=Output()
 if snapshot_capability=='non_callable':out.snapshot=None
 elif snapshot_capability=='unknown':out.snapshot=lambda:None
 engine=ExhibitionLightingEngine(out,background_scheduler=False,monotonic_now=lambda:0.)
 engine.start_breathing(now=0.,elements=(12,11),base_elements=(0,),phase='handset_required')
 for at,on in [(0.,1),(.66,0),(2.11,1),(2.8,0)]:
  engine.advance(at,force=True);commands={c.element_id:c for c in out.frames[-1]}
  assert commands[0].state==1 and commands[0].transition_ms==0
  assert all(c.state==0 and c.transition_ms==0 for i,c in commands.items() if i not in {0,11,12})
  assert commands[12].state==on and commands[12].transition_ms==(5000 if on else 1250)
 engine.cancel_effects(clear=True);assert not any(out.state.elements.values())
 assert engine.advance(99.) is None

@pytest.mark.asyncio
async def test_repeated_bear_invitation_can_be_cancelled_and_selected_again(tmp_path):
 h=PanelStand(tmp_path)
 try:
  await h.control('start')
  for _ in range(3):
   await h.key(6)
   assert h.state.mode=='awaiting_handset' and h.app._active_audio['stand']['content_id']=='RINGTONE'
   await h.key(7)
   assert h.state.mode=='menu_ready' and not h.app._active_audio
 finally:await h.close()

@pytest.mark.asyncio
async def test_expired_pickup_invitation_cannot_launch_old_selection_on_later_lift(tmp_path):
 h=PanelStand(tmp_path)
 try:
  await h.control('start');await h.key(2);await h.key(1);await h.done()
  await h.harness.advance(121)
  await h.app.expire_engagement_sessions()
  assert h.state.mode=='idle' and not h.state.interaction_idle and not h.state.silent_mode
  assert not h.state.interaction_open
  assert h.state.pending_mode is None and h.state.handset_invitation is None
  assert h.state.active_story_id is None and not h.app._active_audio
  await h.simulator.action({'action':'handset','state':'up'})
  assert h.state.mode!='fixed_story_playing' and h.state.active_story_id is None
 finally:await h.close()

@pytest.mark.asyncio
async def test_pending_public_ring_still_starts_after_guest_card_upgrade(tmp_path):
 h=PanelStand(tmp_path,identity=True);pending=None
 try:
  await h.control('start')
  entered=asyncio.Event();release=asyncio.Event();original=h.app.bounded_s2s.cancel_session
  async def delayed(*args,**kwargs):
   entered.set();await release.wait();return await original(*args,**kwargs)
  h.app.bounded_s2s.cancel_session=delayed
  pending=asyncio.create_task(h.key(6));await asyncio.wait_for(entered.wait(),3)
  assert h.state.mode=='awaiting_handset' and h.state.active_audio_id=='RINGTONE'
  assert (await h.ready())['reason']=='profile_adopted'
  release.set();r=await asyncio.wait_for(pending,4)
  assert (h.app._active_audio.get('stand')or{}).get('content_id')=='RINGTONE',r.get('reason')
 finally:
  if pending is not None and not pending.done():pending.cancel();await asyncio.gather(pending,return_exceptions=True)
  await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('root,choice', [(2,5),(3,1)])
async def test_cancel_ring_then_same_story_starts_on_first_fresh_press(tmp_path,root,choice):
 h=PanelStand(tmp_path)
 try:
  await h.control('start');await h.key(root);await h.key(choice)
  assert h.state.mode=='awaiting_handset'
  await h.key(7)
  assert h.state.mode in {'fixed_story_menu','personal_story_theme'}
  await h.key(choice)
  assert h.state.mode=='awaiting_handset'
  assert h.app._active_audio['stand']['content_id']=='RINGTONE'
 finally:await h.close()
