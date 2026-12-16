"""Phone onboarding under real server callbacks, deterministic clocks and synthetic speech.

No child audio, device, model, emergency dispatcher or guest record is touched.
"""
import asyncio
import numpy as np
from test_headless_capture_discontinuity import settled
from types import SimpleNamespace
import pytest
from app.foundation.s2s import STTResult
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
from test_child_button_access import ChildHarness
from test_name_hint_capture_continuity import name_capture,frames,playback_started
from test_onboarding_voice_slots import speech

def cursor(h,stand):
 h.seq = max(h.seq,h.app.sessions.get(h.sid).last_sequence,h.state.last_sequence_by_source.get('uart_audio',0),stand.device_sequence)
 stand.device_sequence = h.seq
 stand.adapter._last_received_sequence = h.seq


async def drain(h):
    for _ in range(10):
        pending=tuple(h.app._audio_completions.get(h.sid,()))
        if not pending:break
        await asyncio.wait_for(asyncio.gather(*pending,return_exceptions=True),4)
        await asyncio.sleep(0)


ACK = 'Давай без имени.'
PROMPT = 'PHRASE_108'

async def tick(h, dt=0.):
    h.clock[0] += dt
    await h.app.expire_engagement_sessions()
    await h.app.flush_dialogue_hints()

def cue(h):
    return h.render.texts.count(ACK)

def empty(h):
    s = h.state
    assert not (s.display_name or s.pending_name or s.onboarding_name_collected)
    assert not any(t.get('kind') == 'name' for t in s.dialogue_memory.bounded_turns)

def age(h):
    empty(h)
    assert h.state.mode == 'exhibition_age_prompt'
    assert h.state.active_audio_id == PROMPT and h.state.age_years is None

async def listen(h):
    await h.name()
    await playback_started(h)
    await h.complete()
    assert h.state.active_audio_id is None and h.state.mode == 'exhibition_name_capture'


HINT = 'NAME_BUTTON_HINT'

def bind(h, stand):
    h.app._optional_name_ready=stand._optional_name_ready
    stand._headless_audio_status={'state':'active'}

def quiet(h):
    empty(h)
    assert h.state.mode == 'exhibition_name_capture'
    assert h.state.audio_open and not h.state.active_audio_id and h.sid not in h.app._active_audio
    assert h.state.substate=='exhibition_name_capture_started'
    assert {f'button_{i}' for i in range(1,8)} <= set(h.state.expected_inputs)
    assert not cue(h)

def owner(h):
    return h.app._engagement_owners.get(h.sid,{}).get('name_wait')

async def silence(h,stand,steps=16,size=512,volume=0.,poll=True):
    for i in range(steps):
        h.clock[0]+=.32
        assert 5120%size==0
        await frames(stand,volume,5120//size,size=size)
        if poll:
            await tick(h)
            if i<15: quiet(h)

@pytest.mark.asyncio
@pytest.mark.parametrize('size,volume',[(512,0.),(256,.002),(320,.002)])
async def test_real_quiet_window_then_one_offer_then_one_skip_and_accessible_age(size,volume):
    async with name_capture(hint=False) as (h,stand,recognized):
        bind(h,stand)
        await tick(h,6.)
        assert h.state.active_audio_id=='PHRASE_099'
        cursor(h,stand)
        await h.complete()
        cursor(h,stand)
        quiet(h)
        await silence(h,stand,size=size,volume=volume)
        assert not recognized and h.state.active_audio_id==HINT
        lease=h.state.playback_lease
        await tick(h,6.)
        assert h.state.playback_lease==lease
        cursor(h,stand)
        await playback_started(h)
        await h.complete()
        cursor(h,stand)
        await tick(h,7.99)
        assert not h.state.active_audio_id and not cue(h)
        await tick(h,.02)
        assert cue(h)==1 and h.state.substate=='optional_name_ack'
        await h.complete()
        await tick(h,.25)
        age(h)
        assert (await h.button(7))['reason']=='exhibition_age_selected'
        assert h.state.age_years==7 and cue(h)==1

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['onset','queued','tail','at_due','during_prompt'])
async def test_exact_native_prefix_survives_question_boundary_and_beats_hint(phase):
    async with name_capture(hint=False,worker=phase!='queued') as (h,stand,recognized):
        bind(h,stand)
        front=stand._headless_frame_owner()
        class R:
            async def transcribe(self,audio,cancelled):
                recognized.append(audio.samples)
                return STTResult('Андрюша меня зовут',.774,0.)
        h.app.s2s_audio.recognizer=R()
        worker=None
        try:
            if phase=='queued':
                for _ in range(4):stand._enqueue_headless_audio_frame(np.full(512,.125,np.float32),front)
            elif phase in {'onset','during_prompt'}:
                await frames(stand,.125,4)
            cursor(h,stand)
            if phase=='during_prompt':
                await frames(stand,.25,12)
                await frames(stand,0.,20)
            else:
                await h.complete()
                cursor(h,stand)
                quiet(h)
                if phase=='queued':
                    worker=asyncio.create_task(stand._headless_audio_worker())
                    await settled(stand)
                assert front[1]()
                if phase=='at_due':
                    await silence(h,stand,15)
                    h.clock[0]+=.21
                    await frames(stand,.125,4)
                elif phase=='tail':
                    await frames(stand,.125,4)
                await tick(h,.01 if phase=='at_due' else 5.05)
                quiet(h)
                await frames(stand,.25,12)
                await frames(stand,0.,20)
            await drain(h)
            assert len(recognized)==1
            expected=np.asarray([.125]*2048 + [.25]*6144, dtype='<f4').tobytes()
            assert np.asarray(recognized[0],dtype='<f4').tobytes().count(expected)==1
            assert h.state.display_name=='Андрюша' and h.state.active_audio_id==PROMPT
            await tick(h,6.)
            assert not cue(h) and h.state.active_audio_id==PROMPT
        finally:
            if worker:
                worker.cancel()
                await asyncio.gather(worker,return_exceptions=True)

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['mic','drain','hold','empty','null','quiet_gap','partial','pending','error','token','upload','new_profile'])
async def test_no_false_quiet_from_stuck_or_interrupted_or_missing_input(kind):
    async with name_capture(hint=False) as (h,stand,recognized):
        bind(h,stand)
        await h.complete()
        cursor(h,stand)
        quiet(h)
        if kind!='empty':
            await silence(h,stand,16,poll=False)
        if kind=='mic': h.app._mic_unavailable_probe=lambda:True
        if kind=='empty':h.clock[0]+=10.
        if kind=='null':stand._headless_audio_status={}
        if kind=='error':stand._headless_audio_status={'state':'error'}
        if kind=='hold':stand._headless_capture_state['hold']=True
        if kind=='partial':await frames(stand,.22,1,size=128)
        if kind=='pending':h.app.s2s_audio._background_queued[h.sid]=1
        if kind=='upload':stand._audio_collection_leases[h.sid]=object()
        if kind=='quiet_gap':h.clock[0]+=.55
        if kind=='token': stand.native_echo.resets+=1
        if kind=='new_profile':h.app._profile_context_generations[h.sid]=1
        if kind=='drain':
            stand._enqueue_headless_audio_frame(np.full(512,.25,np.float32),stand._headless_frame_owner())
        try:
            await tick(h)
            quiet(h)
        finally:
            h.app.s2s_audio._background_queued.pop(h.sid,None)
            stand._audio_collection_leases.pop(h.sid,None)
        assert not recognized

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['work','empty','weak','help','refusal'])
async def test_live_endpoint_owns_answer_even_if_processing_crosses_deadline(kind):
    async with name_capture(hint=False) as (h,stand,recognized):
        bind(h,stand)
        await h.complete()
        cursor(h,stand)
        await silence(h,stand,14)
        entered,release=asyncio.Event(),asyncio.Event()
        class R:
            async def transcribe(self,audio,cancelled):
                entered.set()
                await release.wait()
                return STTResult({'help':'Мне нужна помощь','empty':'','refusal':'Не хочу говорить имя'}.get(kind,'Ира'),
                                 .01 if kind=='weak' else .94,0.)
        h.app.s2s_audio.recognizer=R()
        await frames(stand,.125,12)
        pending=asyncio.create_task(frames(stand,0.,20))
        try:
            await asyncio.wait_for(entered.wait(),3)
            await tick(h,7.)
            quiet(h)
        finally:
            release.set()
            await pending
            await drain(h)
        if kind=='work':
            assert h.state.display_name=='Ира' and h.state.active_audio_id==PROMPT
        elif kind=='help':assert h.state.mode=='safety_stop'
        elif kind=='refusal':
            empty(h)
            assert h.state.mode=='exhibition_menu_tutorial_prompt'
        else:
            quiet(h)
            await tick(h,5.1)
            quiet(h) # no samples since the failed endpoint
            await silence(h,stand)
            assert h.state.active_audio_id==HINT and not cue(h)

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['button','off','new','operator','early','forged','wrong_lease','duplicate','help'])
async def test_claimed_lease_and_owner_only_not_order_of_user_admission(kind):
    h=ChildHarness()
    try:
        await h.name(hint=False)
        await playback_started(h)
        original=h.app._active_audio[h.sid]
        old={'response_id':original['content_id'],**{k:original[k] for k in ('token','generation','playback_id','playback_lease')}}
        if kind=='wrong_lease':
            await h.send('AudioCompleted',{**old,'playback_lease':'not-active'})
            await tick(h,6.)
            assert h.state.active_audio_id=='PHRASE_099' and not owner(h)
            return
        await h.complete()
        quiet(h)
        if kind=='early':
            await tick(h,4.99)
            quiet(h)
            await tick(h,.02)
            assert h.state.active_audio_id==HINT
            return
        if kind=='forged':
            await h.send('DialogueFallback',{'reason':'optional_name_wait','step':-1})
            assert not h.state.active_audio_id and not cue(h)
            await tick(h,5.01)
            assert h.state.active_audio_id==HINT
            return
        h.clock[0]+=5
        if kind=='button':
            assert (await h.button(7))['reason']=='exhibition_name_skipped_to_age'
            age(h)
            await h.button(7)
            age(h)
        elif kind=='help':await speech(h,'recognized_pcm','Мне нужна помощь')
        elif kind=='operator':
            await h.app.session_action(h.sid,'end',ownership_guard=lambda:True)
        elif kind in {'off','new'}:
            await h.send('HandsetPlaced')
            if kind=='new':await h.name(hint=False)
        if kind=='duplicate':
            await h.send('AudioCompleted',old)
            quiet(h)
            await tick(h)
            assert h.state.active_audio_id==HINT
            return
        await h.send('AudioCompleted',old)
        await tick(h,5.01)
        assert not cue(h)
        if kind=='help':assert h.state.mode=='safety_stop'
        elif kind=='button':age(h)
        elif kind=='new':assert h.state.active_audio_id=='PHRASE_099'
        elif kind=='operator':
            assert h.state.mode=='session_closed' and not h.state.active_audio_id
        else:
            assert h.sid not in h.app.canonical_runtime.sessions
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('point',['render','queued','live','tail'])
async def test_reply_can_start_while_delayed_hint_is_being_prepared(point):
    async with name_capture(hint=False) as (h,stand,recognized):
        bind(h,stand)
        await h.complete()
        cursor(h,stand)
        await silence(h,stand,16,poll=False)
        class R:
            async def transcribe(self,audio,cancelled):
                recognized.append(audio.samples)
                return STTResult('Ира',.93,0.)
        h.app.s2s_audio.recognizer=R()
        h.render.entered.clear()
        h.render.block=asyncio.Event()
        pending=asyncio.create_task(h.app.flush_dialogue_hints())
        try:
            await asyncio.wait_for(h.render.entered.wait(),2)
            assert h.state.active_audio_id==HINT and h.sid not in h.app._active_audio
            assert stand._headless_audio_accepting()
            if point=='render':await frames(stand,.125,4)
            h.render.block.set()
            await pending
            assert h.app._active_audio[h.sid]['content_id']==HINT
            if point=='queued':await frames(stand,.125,4)
            cursor(h,stand)
            await playback_started(h)
            cursor(h,stand) # Test harness bypasses the production UART sequence.
            if point=='live':await frames(stand,.125,4)
            cursor(h,stand)
            await h.complete()
            cursor(h,stand)
            if point=='tail':await frames(stand,.125,4)
            await frames(stand,.25,12)
            await frames(stand,0.,20)
            await drain(h)
            assert len(recognized)==1
            expected=np.asarray([.125]*2048 + [.25]*6144, dtype='<f4').tobytes()
            assert np.asarray(recognized[0],dtype='<f4').tobytes().count(expected)==1
            assert h.state.display_name=='Ира' and h.state.active_audio_id==PROMPT
        finally:
            h.render.block.set()
            await asyncio.gather(pending,return_exceptions=True)

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['gap','reset','noise','kiosk_no_frames'])
async def test_gap_requires_another_accessible_window(kind):
    async with name_capture(hint=False) as (h,stand,recognized):
        bind(h,stand)
        await h.complete()
        cursor(h,stand)
        await silence(h,stand,15)
        if kind=='gap':
            stand._headless_capture_gap(stand._headless_frame_owner())
        elif kind=='reset':
            stand.native_echo.resets+=1
            await frames(stand,0.,18)
        elif kind=='noise':
            await frames(stand,.2,2)
            await frames(stand,0.,18)
        else:
            h.clock[0]+=1.
        await silence(h,stand,1)
        quiet(h)
        await silence(h,stand,14)
        quiet(h)
        await silence(h,stand,1,poll=False)
        await tick(h)
        assert not recognized and h.state.active_audio_id==HINT
