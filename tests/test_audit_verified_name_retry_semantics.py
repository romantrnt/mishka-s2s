"""Actual synthetic ASR and owner receipts; no real visitor or hardware."""
import json
import pytest
from app.foundation.canonical_contract import NAME_FRAGMENT_HINT
from test_name_greeting_sentence_boundary import native_turn,start,journal_name
from test_name_hint_capture_continuity import name_capture

REJECT=(
    ("hobby","Я люблю рисовать"),
    ("arrival","Я пришёл с мамой"),
    ("fictional_attribution","Меня зовут Рома. Это слова героя сказки"),
    ("two_speakers","Меня зовут Рома. И я Саша"),
)

def observe(h):
    j=h.app._journal_snapshot(h.sid)
    inputs=[r for r in j['events'] if r['kind']=='input' and r.get('source')=='voice']
    decisions=[r for r in j['events'] if r['kind']=='decision']
    outputs=[r for r in j['events'] if r['kind']=='output']
    owner=h.app._active_audio.get(h.sid,{})
    return dict(input=inputs[-1],decision=decisions[-1],output=outputs[-1] if outputs else {},
                active_audio=h.state.active_audio_id,owner=owner,played=h.played[-1] if h.played else None)

@pytest.mark.asyncio
@pytest.mark.parametrize('case,text',REJECT)
async def test_verified_semantic_rejection_must_not_claim_acoustic_failure(case,text):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,text,.99)
        a=observe(h)
        assert a['input']['recognized'] is True and a['input']['text']==text and a['input']['confidence']==.99
        assert h.state.display_name is None and h.state.pending_name is None and journal_name(h) is None
        assert reasons==['exhibition_name_unrecognized'] and a['decision']['accepted'] is True
        # Actual generated approved hint and its playback owner, not a
        # hypothetical phrase chosen by this test. The synthetic renderer
        # returns a real mock AudioChunk via the owned PCM sink.
        handle=h.played[-1]
        assert a['owner']['content_id']==a['active_audio']==handle.response_id=='NAME_BUTTON_HINT'
        assert handle.session_id==h.sid
        assert all(getattr(handle,k)==a['owner'][k] for k in ('token','playback_id','playback_lease','generation'))
        assert handle.playback_lease==h.state.playback_lease
        receipt=h.app._journal_audio_for_lease(h.sid,a['owner'])
        assert receipt and receipt['response_id']==a['output']['response_id']
        assert receipt['owner']==tuple(a['owner'][k] for k in ('content_id','token','playback_id','playback_lease','generation'))
        assert a['output']['source']=='generated' and h.render.texts[-1]==a['output']['text']==NAME_FRAGMENT_HINT
        assert 'не расслышал' not in a['output']['text'].casefold()
        assert h.state.voice_retry_count==1 and h.state.name_confirmation_attempts==0
        print(json.dumps({'case':case,'recognized':True,'confidence':.99,'decision':reasons[0],
            'actual_owned_output':a['active_audio'],'text':a['output']['text'],
            'name_assigned':False,'pending_name':False,'same_lease':True,'mode':h.state.mode,
            'retry_count':h.state.voice_retry_count},ensure_ascii=False))


@pytest.mark.asyncio
@pytest.mark.parametrize('case,text,confidence,unknown,expected',[
    ('valid_punctuated','Привет. Меня зовут Рома',.99,False,'exhibition_age_question_started'),
    ('clipped','Привет. Меня зовут',.99,False,'exhibition_name_fragment_clarification'),
    ('medium_punctuated','Привет. Меня зовут Рома',.60,False,'exhibition_name_confirmation_started'),
    ('urgent','Мне трудно дышать',.99,False,'urgent_safety'),
    ('low_confidence','Меня зовут Рома',.24,False,None),
    ('unknown','Меня зовут Рома',.99,True,None),
])
async def test_control_paths_are_not_semantic_retry(case,text,confidence,unknown,expected):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,text,confidence,unknown)
        a=observe(h)
        assert a['input']['recognized'] is True and a['input']['confidence']==confidence
        if expected is not None:assert reasons==[expected]
        if case=='valid_punctuated':
            assert h.state.display_name=='Рома' and h.state.active_audio_id=='PHRASE_108'
        elif case=='clipped':
            assert h.state.display_name is None and h.state.active_audio_id=='NAME_BUTTON_HINT'
            assert h.render.texts[-1]==NAME_FRAGMENT_HINT
        elif case=='medium_punctuated':
            assert h.state.display_name is None and h.state.pending_name=='Рома'
            assert h.state.active_audio_id=='NAME_CONFIRMATION'
        elif case=='urgent':
            assert h.state.mode=='safety_stop' and h.state.active_audio_id=='PHRASE_091'
            assert h.state.display_name is None and h.state.pending_name is None
        else:
            assert h.state.display_name is None and h.state.pending_name is None
        print(json.dumps({'case':case,'recognized':True,'confidence':confidence,'uncertain':unknown,
            'decision':reasons,'actual_owned_output':a['active_audio'],
            'recorded_text':a['output'].get('text'),'assigned':bool(h.state.display_name),
            'pending':bool(h.state.pending_name),'mode':h.state.mode},ensure_ascii=False))


@pytest.mark.asyncio
async def test_current_semantic_retry_preserves_fresh_button_skip_and_retires_old_hint_lease():
    from test_asr_natural_completion_races import key
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,REJECT[0][1],.99)==['exhibition_name_unrecognized']
        old=dict(h.app._active_audio[h.sid])
        await key(h,stand,7)
        assert h.state.mode=='exhibition_age_prompt' and h.state.display_name is None
        new=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**old,'response_id':'NAME_BUTTON_HINT'})
        assert h.app._active_audio[h.sid]==new and not h.state.onboarding_name_collected

@pytest.mark.asyncio
@pytest.mark.parametrize('reply', ['Привет. Меня зовут Рома','Меня зовут Рома'])
@pytest.mark.parametrize('quiet',[0,40])
async def test_current_semantic_retry_preserves_next_valid_native_name(reply,quiet):
    import asyncio
    from test_game_prompt_capture_continuity import complete
    from test_name_hint_capture_continuity import playback_started
    from test_name_native_retry import cursor,drain,frames
    from test_name_greeting_sentence_boundary import exact_name
    from app.foundation.s2s import STTResult
    async with name_capture(hint=False) as (h,stand,decoded):
        await start(h,stand)
        assert await native_turn(h,stand,REJECT[1][1],.99)==['exhibition_name_unrecognized']
        old=dict(h.app._active_audio[h.sid])
        await playback_started(h)
        await complete(h,stand)
        cursor(h,stand)
        assert stand._headless_audio_accepting() and h.state.active_audio_id is None
        reasons=[];samples=[];rejected=[]
        async def updated(_sid,result):reasons.append(result.get('reason'))
        original_reject=h.app._journal_voice_rejected
        def log(*args,**kw):
            rejected.append((kw.get('stage'),kw.get('reason'),kw.get('code')))
            return original_reject(*args,**kw)
        h.app.audio_update_hook=updated;h.app._journal_voice_rejected=log
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                assert not cancelled()
                samples.append(audio.samples)
                return STTResult(reply,.99,0.)
        h.app.s2s_audio.recognizer=Recognizer()
        if quiet:await frames(stand,0.,quiet)
        # A distinct synthetic second utterance, not replayed identical PCM.
        await frames(stand,.25,12);await frames(stand,0.,20);await drain(h)
        cursor(h,stand)
        assert len(samples)==1 and samples[0].count(.25)>=6144
        await asyncio.gather(*tuple(h.app._journal_jobs))
        print(json.dumps({'case':'fresh_after_real_retry_terminal','punctuated':reply.startswith('Привет'),
            'quiet_frames':quiet,'decoded':len(samples),'actual_reason':reasons,'reject':rejected,
            'mode':h.state.mode,'substate':h.state.substate,'assigned':bool(h.state.display_name)},ensure_ascii=False))
        assert reasons==['exhibition_age_question_started'] and not rejected
        exact_name(h,'Рома')
        new=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**old,'response_id':'NAME_BUTTON_HINT'})
        assert h.app._active_audio[h.sid]==new


@pytest.mark.asyncio
async def test_confident_semantic_retry_budget_stays_two_and_declines_without_identity():
    async with name_capture(hint=False) as (h,stand,_):
        from test_game_prompt_capture_continuity import complete
        await start(h,stand)
        for expected in (1,2):
            assert await native_turn(h,stand,'Я люблю рисовать',.99)==['exhibition_name_unrecognized']
            assert h.state.active_audio_id=='NAME_BUTTON_HINT' and h.state.voice_retry_count==expected
            assert h.state.name_confirmation_attempts==0 and journal_name(h) is None
            await complete(h,stand)
        assert await native_turn(h,stand,'Я люблю рисовать',.99)==['exhibition_name_skipped_to_age']
        assert h.state.active_audio_id=='PHRASE_108' and h.state.voice_retry_count==0
        assert not h.state.display_name and not h.state.pending_name and not journal_name(h)

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.46,.70])
async def test_medium_semantic_uncertainty_retains_recorded_retry(confidence):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,'Я люблю рисовать',confidence)==['exhibition_name_unrecognized']
        owner=h.app._active_audio[h.sid]
        cmd=h.app.audio.commands[-1]
        assert owner['content_id']==h.state.active_audio_id==cmd['response_id']=='PHRASE_074'
        assert all(owner[k]==cmd[k] for k in ('token','playback_id','playback_lease','generation'))
        assert observe(h)['output']['text']=='Я не расслышал. Скажи ещё раз'
        assert not h.state.display_name and not h.state.pending_name and not journal_name(h)
