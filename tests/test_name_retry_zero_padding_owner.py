"""Actual delayed native recognition, retained PCM provenance and retry owner."""
import asyncio,json
import pytest
from app.foundation.s2s import STTResult
from test_name_greeting_sentence_boundary import start,exact_name,journal_name
from test_name_hint_capture_continuity import name_capture,playback_started
from test_name_native_retry import cursor,drain,frames
from test_game_prompt_capture_continuity import complete

async def first_semantic_rejection(h,stand,tail=.0,initial='Я люблю рисовать',
                                   confidence=.70,expected='PHRASE_074',
                                   reason='exhibition_name_unrecognized'):
    entered,release=asyncio.Event(),asyncio.Event()
    entered_pcm=[];reasons=[]
    class Held:
        async def transcribe(self,audio,cancelled):
            assert not cancelled()
            entered_pcm.append(audio.samples);entered.set()
            await release.wait()
            assert not cancelled()
            return STTResult(initial,confidence,0.)
    h.app.s2s_audio.recognizer=Held()
    async def updated(_sid,result):reasons.append(result.get('reason'))
    h.app.audio_update_hook=updated
    cursor(h,stand)
    try:
        # 18 frames exactly reach the current 550ms endpoint; two more
        # low-VAD frames arrive while native decoder is independently held.
        await frames(stand,.125,12);await frames(stand,0.,18)
        await asyncio.wait_for(entered.wait(),3)
        await frames(stand,tail,2)
        assert not reasons
    finally:
        release.set()
    await drain(h);cursor(h,stand)
    assert len(entered_pcm)==1 and entered_pcm[0].count(.125)>=6144
    assert reasons==[reason]
    assert h.state.active_audio_id==expected and h.state.display_name is None and h.state.pending_name is None
    return dict(h.app._active_audio[h.sid])

def owner_proof(h,stand):
    pipe=h.app.s2s_audio.ingress.get(h.sid)
    if pipe is None:
        return {'pipeline_present':False,'current_guard':stand._headless_frame_owner()[1]()}
    prior=getattr(pipe,'_canonical_private_owner',None)
    current=stand._headless_frame_owner()[1]
    result={'pipeline_present':True,'preroll_count':len(pipe._pre_roll),'preroll_nonzero':sum(bool(x) for x in pipe._pre_roll),
            'pending_count':len(pipe._vad_pending),'active':pipe.active,
            'old_guard':bool(prior and prior()),'old_lifecycle':bool(prior and prior.lifecycle_current()),
            'old_capture':bool(prior and prior.capture_current()),'old_mode':getattr(prior,'admitted_mode',None),
            'old_native':getattr(prior,'live_menu_input',None),'current_guard':current(),
            'state_version':h.state.state_version,'retry_terminal':bool(getattr(h.state,'_name_retry_completed',None))}
    assert not pipe.active and prior is not None
    return result

async def second(h,stand,text,phase,quiet=0,amplitude=.25):
    reasons=[];samples=[];rejected=[]
    async def updated(_sid,result):reasons.append(result.get('reason'))
    original=h.app._journal_voice_rejected
    def log(*a,**kw):
        rejected.append((kw.get('stage'),kw.get('reason'),kw.get('code')));return original(*a,**kw)
    h.app.audio_update_hook=updated;h.app._journal_voice_rejected=log
    class R:
        async def transcribe(self,audio,cancelled):
            assert not cancelled()
            samples.append(audio.samples);return STTResult(text,.99,0.)
    h.app.s2s_audio.recognizer=R()
    if phase!='queued':await playback_started(h)
    if phase=='after':
        await complete(h,stand);cursor(h,stand)
    proof=owner_proof(h,stand)
    if quiet:await frames(stand,0.,quiet)
    if phase=='bridge':
        await frames(stand,amplitude,4);await complete(h,stand);cursor(h,stand)
    await frames(stand,amplitude,12);await frames(stand,0.,20);await drain(h);cursor(h,stand)
    await asyncio.gather(*tuple(h.app._journal_jobs))
    print(json.dumps({'phase':phase,'quiet_frames':quiet,'initial_buffer':proof,
        'actual_reasons':reasons,'reject':rejected,'decoded':len(samples),'mode':h.state.mode,
        'assigned':bool(h.state.display_name)},ensure_ascii=False))
    assert len(samples)==1 and samples[0].count(amplitude)>=6144 and .125 not in samples[0]
    return reasons,rejected,proof

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['queued','playing','bridge','after'])
@pytest.mark.parametrize('quiet',[0,40])
async def test_real_new_distinct_name_owns_zero_only_previous_padding(phase,quiet):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand);old=await first_semantic_rejection(h,stand)
        reasons,reject,proof=await second(h,stand,'Привет. Меня зовут Рома',phase,quiet)
        assert proof['preroll_count']>0 and proof['preroll_nonzero']==0
        assert proof['old_lifecycle'] and proof['old_capture'] and proof['current_guard']
        assert reasons==['exhibition_age_question_started'] and not reject
        exact_name(h,'Рома')
        new=dict(h.app._active_audio[h.sid]);await h.send('AudioCompleted',{**old,'response_id':'PHRASE_074'})
        assert h.app._active_audio[h.sid]==new

@pytest.mark.asyncio
async def test_actual_nonzero_old_padding_never_inherits_new_name_authority():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand);await first_semantic_rejection(h,stand,tail=.001)
        reasons,reject,proof=await second(h,stand,'Меня зовут Рома','after',0,.375)
        assert proof['preroll_nonzero']>0 and proof['old_lifecycle'] and proof['old_capture']
        assert not reasons and reject and reject[-1][1]=='stale_session_generation'
        assert h.state.display_name is None and h.state.pending_name is None and journal_name(h) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['queued','bridge','after'])
async def test_clipped_name_prompt_owns_fresh_distinct_answer(phase):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        old=await first_semantic_rejection(h,stand,initial='Привет. Меня зовут',
            confidence=.99,expected='NAME_BUTTON_HINT',reason='exhibition_name_fragment_clarification')
        # A generated fragment hint may have opened a new ingress instance.
        # Neither an empty old buffer nor fresh same-source digital padding
        # can authorize a different already-spoken answer.
        reasons,reject,proof=await second(h,stand,'Меня зовут Рома',phase)
        assert not proof['pipeline_present'] and proof['current_guard']
        assert not reject and reasons==['exhibition_age_question_started']
        exact_name(h,'Рома')
        new=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**old,'response_id':'NAME_BUTTON_HINT'})
        assert h.app._active_audio[h.sid]==new


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['prior','button','failed','timeout','reset','profile','handset'])
async def test_old_native_frames_cannot_answer_new_or_retired_retry(fault):
    import numpy as np
    from test_headless_capture_discontinuity import settled
    from test_asr_natural_completion_races import key
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        old_frame_owner=stand._headless_frame_owner()
        old=await first_semantic_rejection(h,stand)
        assert not old_frame_owner[1]()
        retry_frame_owner=stand._headless_frame_owner()
        assert retry_frame_owner[1]()
        admissions=[]
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                admissions.append(audio.samples);return STTResult('Меня зовут Рома',.99,0.)
        h.app.s2s_audio.recognizer=Recognizer()
        if fault=='prior':
            frame_owner=old_frame_owner
        else:
            frame_owner=retry_frame_owner
            if fault=='button':
                await key(h,stand,7)
                assert h.state.mode=='exhibition_age_prompt'
            elif fault=='failed':
                await h.complete(failed=True)
                assert h.state.substate=='audio_failed_safe_stop'
            elif fault=='timeout':
                await h.app._audio_playback_watchdog(h.sid,old['content_id'],old['token'],
                    old['playback_id'],old['playback_lease'],old['generation'],.001)
                assert h.state.substate=='audio_failed_safe_stop'
            elif fault=='reset':
                stand.native_echo.resets+=1
                await complete(h,stand)
            elif fault=='profile':
                h.app._profile_context_generations[h.sid]=h.app._profile_context_generations.get(h.sid,0)+1
                await complete(h,stand)
            else:
                await h.send('HandsetPlaced')
                await h.name();await h.complete()
            cursor(h,stand)
        assert not frame_owner[1]()
        current_lease=h.app._active_audio.get(h.sid)
        for amplitude,count in ((.375,12),(0.,20)):
            for _ in range(count):
                stand._enqueue_headless_audio_frame(np.full(512,amplitude,np.float32),frame_owner)
        await settled(stand);await drain(h)
        await asyncio.gather(*tuple(h.app._journal_jobs))
        assert not admissions and h.state.display_name is None and h.state.pending_name is None
        assert journal_name(h) is None and h.app._active_audio.get(h.sid)==current_lease
