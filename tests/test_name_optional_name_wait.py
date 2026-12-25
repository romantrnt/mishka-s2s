"""Phone onboarding under real server callbacks, deterministic clocks and synthetic speech.

No child audio, device, model, emergency dispatcher or guest record is touched.
"""
import asyncio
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

@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['cue', 'cue_failed', 'hint_error', 'question_error'])
async def test_exact_terminal_callback_not_wall_clock_or_schedule(phase):
    h=ChildHarness()
    try:
        await h.name(hint=phase != 'question_error')
        await tick(h, 15.)
        assert not cue(h) and h.state.active_audio_id in {'PHRASE_099','NAME_BUTTON_HINT'}
        await playback_started(h)
        await tick(h, 10.)
        assert not cue(h)
        await h.complete(failed=phase.endswith('error'))
        await tick(h,7.99)
        assert not cue(h)
        await tick(h,.02)
        assert cue(h) == 1 and h.state.substate == 'optional_name_ack'
        await tick(h,5.)
        assert cue(h)==1 and h.state.active_audio_id=='NAME_BUTTON_HINT'
        await playback_started(h)
        await tick(h,4.)
        assert cue(h)==1 and h.state.active_audio_id=='NAME_BUTTON_HINT'
        await h.complete(failed=phase=='cue_failed')
        await tick(h,.24)
        assert h.state.mode=='exhibition_name_capture' and h.state.active_audio_id is None
        await tick(h,.02)
        age(h)
        await h.complete()
        await tick(h,12.)
        assert cue(h)==1 and h.state.mode=='exhibition_age_selection'
        assert h.state.age_years is None
        assert {f'button_{i}' for i in range(1,8)} <= set(h.state.expected_inputs)
        empty(h)
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('n',range(1,8))
async def test_all_explicit_age_keys_need_one_fresh_press(n):
    h=ChildHarness()
    try:
        await listen(h)
        await tick(h,8.)
        assert cue(h)==1
        await h.complete()
        await tick(h,.25)
        age(h)
        assert (await h.button(n))['reason']=='exhibition_age_selected'
        assert h.state.age_years==n and h.state.active_audio_id=='PHRASE_107'
        assert {int(k) for k,v in h.app.led.output.snapshot().items() if v} == {BUTTON_FILL_ELEMENTS[n]}
        empty(h)
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('boundary',['due','cue','speaking','completed'])
@pytest.mark.parametrize('kind',['name','digit','down','help'])
async def test_fresh_user_input_beats_skip_even_at_exact_deadline(boundary,kind):
    h=ChildHarness()
    try:
        await listen(h)
        if boundary=='due':
            h.clock[0]+=8.
        else:
            await tick(h,8.)
            assert cue(h)==1
            if boundary!='cue': await playback_started(h)
            if boundary=='completed':
                await h.complete()
                h.clock[0]+=.25
        old=dict(h.app._active_audio.get(h.sid,{}))
        if kind=='name':
            await speech(h,'recognized_pcm','Андрюша меня зовут',.774)
            assert h.state.display_name=='Андрюша'
            assert h.state.active_audio_id==PROMPT
        elif kind=='digit':
            assert (await h.button(7))['reason']=='exhibition_name_skipped_to_age'
            age(h)
            await h.button(7)
            age(h)
            assert h.state.age_years is None
        elif kind=='down':
            await h.send('HandsetPlaced')
            assert h.sid not in h.app.canonical_runtime.sessions
            if old:
                await h.send('AudioCompleted', {'response_id': old['content_id'], **{k: old[k]
                    for k in ('token','generation','playback_id','playback_lease')}})
            await tick(h,11.)
            assert h.sid not in h.app.canonical_runtime.sessions and h.sid not in h.app._active_audio
            assert cue(h)==int(boundary!='due')
            return
        else:
            await speech(h,'recognized_pcm','Мне нужна помощь')
            assert h.state.mode=='safety_stop'
        evidence=(h.state.mode,h.state.age_years,h.state.display_name,h.state.active_audio_id,cue(h))
        if old:
            await h.send('AudioCompleted', {'response_id': old['content_id'], **{k: old[k]
                for k in ('token','generation','playback_id','playback_lease')}})
        await tick(h,11.)
        assert (h.state.mode,h.state.age_years,h.state.display_name,h.state.active_audio_id,cue(h))==evidence
        assert cue(h)==int(boundary!='due')
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('condition',['session','profile','mic','physical','queued','capture','vad','cut'])
async def test_deferred_cue_requires_current_quiet_reachable_input(condition):
    h=ChildHarness()
    try:
        await listen(h)
        app,sid=h.app,h.sid
        if condition=='session':
            await h.send('HandsetPlaced')
            await h.name()
        elif condition=='profile':
            app._profile_context_generations[sid]=app._profile_context_generations.get(sid,0)+1
        elif condition=='mic': app._mic_unavailable_probe=lambda:True
        elif condition=='physical':app._optional_name_ready=lambda sid:False
        elif condition=='queued':app.s2s_audio._background_queued[sid]=1
        elif condition=='capture':app._engagement_ingress[(sid,app._engagement_scope(sid))]=1
        else:
            app.s2s_audio.ingress[sid]=SimpleNamespace(active=condition=='vad',_dialogue_cut=condition=='cut')
        await tick(h,8.)
        assert not cue(h)
        if condition in ('session','profile'):
            await tick(h,22.)
            assert not cue(h)
            return
        if condition=='mic': app._mic_unavailable_probe=lambda:False
        elif condition=='physical': app._optional_name_ready=lambda sid:True
        elif condition=='queued': app.s2s_audio._background_queued.pop(sid,None)
        elif condition=='capture': app._engagement_ingress.clear()
        else: app.s2s_audio.ingress.pop(sid,None)
        await tick(h,.1)
        assert cue(h)==1
    finally:
        if condition in ('vad','cut'):h.app.s2s_audio.ingress.pop(h.sid,None)
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['zeros','onset','noise','weak','empty','work','partial','worker','route'])
async def test_audio_boundary_is_owned_by_the_actual_listener(kind):
    async with name_capture() as (h,stand,recognized):
        await h.complete()
        cursor(h,stand)
        if hasattr(stand,'_optional_name_ready'):
            h.app._optional_name_ready=stand._optional_name_ready
        entered,release=asyncio.Event(),asyncio.Event()
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                entered.set()
                if kind=='work':await release.wait()
                return STTResult('' if kind=='empty' else 'Ира',.01 if kind=='weak' else .95,0.)
        h.app.s2s_audio.recognizer=Recognizer()
        if kind in ('zeros','noise'):
            await frames(stand,0. if kind=='zeros' else .002,16)
            await tick(h,8.)
            await tick(h,.51)
            assert cue(h)==1 and not entered.is_set()
        elif kind=='onset':
            h.clock[0]+=7.99
            await frames(stand,.20,4)
            await tick(h,.02)
            assert not cue(h)
            await frames(stand,.25,12)
            await frames(stand,0.,20)
            await drain(h)
            assert not cue(h) and h.state.display_name=='Ира' and h.state.active_audio_id==PROMPT
        elif kind=='partial':
            await frames(stand,.002,1)
            p=h.app.s2s_audio.ingress[h.sid]
            p._vad_pending=[.002]*128
            await tick(h,8.)
            assert not cue(h)
            await tick(h,.51)
            assert cue(h)==1
        elif kind=='worker':
            stand._headless_capture_state={'hold':True}
            await tick(h,8.)
            assert not cue(h)
            stand._headless_capture_state=None
            await tick(h,.1)
            assert cue(h)==1
        elif kind=='route':
            stand._audio_collection_leases[h.sid]=object()
            await tick(h,8.)
            assert not cue(h)
            stand._audio_collection_leases.pop(h.sid,None)
            await tick(h,.1)
            assert cue(h)==1
        else:
            await frames(stand,.125,12)
            after=asyncio.create_task(frames(stand,0.,20))
            try:
                await asyncio.wait_for(entered.wait(),3)
                if kind=='work':
                    await tick(h,8.)
                    assert not cue(h)
            finally:
                release.set()
                await after
                await drain(h)
            if kind=='work':
                assert not cue(h) and h.state.display_name=='Ира' and h.state.active_audio_id==PROMPT
            else:
                empty(h)
                await tick(h,2.99)
                assert not cue(h)
                await tick(h,.02)
                assert cue(h)==1
                empty(h)

@pytest.mark.asyncio
@pytest.mark.parametrize('flow',['uncertain','retry','retry_failed','refusal','forgery','successor'])
async def test_fallback_is_local_not_a_synthetic_guest_answer(flow):
    h=ChildHarness()
    try:
        await listen(h)
        if flow=='uncertain':
            await h.send('SpeechReceived',text='Рома, наверное')
            assert h.state.pending_name=='Рома' and h.state.active_audio_id=='NAME_CONFIRMATION'
            await h.complete()
            assert h.state.name_confirmation_ready
        if flow in ('retry','retry_failed'):
            await h.send('SpeechReceived',text='Саша или Андрей')
            assert h.state.active_audio_id=='PHRASE_074'
            await h.complete(failed=flow=='retry_failed')
            if flow=='retry_failed':
                await tick(h,10.)
                assert not cue(h) and h.state.substate=='audio_failed_safe_stop'
                return
        if flow=='refusal':
            await h.send('SpeechReceived',text='Не хочу говорить своё имя')
            await tick(h,10.)
            assert not cue(h) and h.state.mode=='exhibition_menu_tutorial_prompt'
            empty(h)
            return
        if flow=='forgery':
            original=h.state.state_version
            await h.send('DialogueFallback',{'reason':'optional_name_wait','intent':'optional_name_skipped','step':1})
            assert not cue(h) and h.state.state_version==original
            assert h.state.mode=='exhibition_name_capture'
        if flow=='successor':
            await tick(h,8.)
            assert cue(h)==1
            old=dict(h.app._active_audio[h.sid])
            await h.send('HandsetPlaced')
            await h.name()
            await h.send('AudioCompleted', {'response_id': old['content_id'], **{k: old[k]
                for k in ('token','generation','playback_id','playback_lease')}})
            await tick(h,8.5)
            assert h.state.active_audio_id=='NAME_BUTTON_HINT' and cue(h)==1
            await h.complete()
            await tick(h,.5)
            assert not h.state.active_audio_id and h.state.mode=='exhibition_name_capture'
            return
        await tick(h,8.)
        assert cue(h)==1
        empty(h)
        await h.complete()
        await tick(h,.25)
        age(h)
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Ира','Саша или Андрей',''])
async def test_echo_protected_late_speech_owns_hint_callback_even_during_ack(text):
    async with name_capture() as (h,stand,recognized):
        await h.complete()
        cursor(h,stand)
        if hasattr(stand,'_optional_name_ready'):
            h.app._optional_name_ready=stand._optional_name_ready
        await tick(h,8.)
        assert cue(h)==1
        await playback_started(h)
        cursor(h,stand)
        class R:
            async def transcribe(self,audio,cancelled):
                return STTResult(text,.94,0.)
        h.app.s2s_audio.recognizer=R()
        await frames(stand,.20,4)
        cursor(h,stand)
        await h.complete()
        cursor(h,stand)
        await tick(h,.3)
        assert h.state.mode=='exhibition_name_capture'
        await frames(stand,.25,12)
        await frames(stand,0.,20)
        await drain(h)
        if text=='Ира':
            assert h.state.display_name=='Ира' and h.state.active_audio_id==PROMPT
        elif text:
            empty(h)
            from app.foundation.canonical_contract import NAME_FRAGMENT_HINT
            assert h.state.active_audio_id=='NAME_BUTTON_HINT' and h.render.texts[-1]==NAME_FRAGMENT_HINT
            cursor(h,stand)
            await h.complete()
            await tick(h,8.01)
            assert h.state.active_audio_id == PROMPT and cue(h)==1
        else:
            empty(h)
            await tick(h,.5)
            age(h)
