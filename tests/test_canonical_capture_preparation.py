"""Native capture must not allocate a model prompt or a discarded VAD owner.

All names/audio/provider responses in these checks are synthetic. No external I/O.
"""
from dataclasses import FrozenInstanceError, replace

import pytest
from app.foundation import s2s
from app.foundation.s2s import ConversationContext, AudioTurnResult, LocalS2SPipeline
from test_open_chat_floor_pcm import opened, speech, silence, recognize
from clinical_menu_guide_helpers import frames, say, key, complete, playback_started, decline, sync_sequence
from test_name_hint_capture_continuity import name_capture
from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install

pytestmark=pytest.mark.asyncio


def count_preparation(h,monkeypatch):
    prompts,allocations,decode_contexts=[],[],[]
    full=h.app._canonical_audio_context
    def full_context(sid):
        context=full(sid);prompts.append(context);return context
    monkeypatch.setattr(h.app,'_canonical_audio_context',full_context)
    ctor=s2s.AudioIngressPipeline.__init__
    def counted(self,*args,**kwargs):
        ctor(self,*args,**kwargs);allocations.append(self)
    monkeypatch.setattr(s2s.AudioIngressPipeline,'__init__',counted)
    decode=s2s.LocalS2SPipeline._recognize_turn
    async def counted_decode(self,sid,audio,context,*args,**kwargs):
        decode_contexts.append(context)
        return await decode(self,sid,audio,context,*args,**kwargs)
    monkeypatch.setattr(s2s.LocalS2SPipeline,'_recognize_turn',counted_decode)
    return prompts,allocations,decode_contexts


async def test_real_native_capture_constructs_once_and_only_builds_full_context_for_admitted_turn(monkeypatch):
    async with opened(output=False) as (h,stand):
        prompts,allocations,contexts=count_preparation(h,monkeypatch)
        calls,reasons=recognize(h,'Я думаю о том, какие бывают облака')
        await frames(stand,0.,10)
        owner=h.app.s2s_audio.ingress[h.sid]
        assert allocations==[owner] and not prompts and not contexts and not calls
        await speech(stand,12)
        assert h.app.s2s_audio.ingress[h.sid] is owner
        assert allocations==[owner] and not prompts and not contexts and not calls
        await silence(h,stand)
        assert len(calls)==len(contexts)==1 and reasons==['dialogue_turn']
        descriptor=contexts[0]
        assert not isinstance(descriptor,ConversationContext)
        assert descriptor.scenario_id=='canonical_product' and descriptor.node_id=='bear_dialogue'
        assert not hasattr(descriptor,'profile') and not hasattr(descriptor,'system_prompt')
        assert not hasattr(descriptor,'__dict__')
        with pytest.raises((FrozenInstanceError,AttributeError)):
            descriptor.node_id='root_menu'
        assert prompts and all(isinstance(p,ConversationContext) and p.profile.age==h.state.age_years for p in prompts)
        assert allocations==[owner]
        # Closing/reopening one actual VAD owner creates just one replacement;
        # it must not inherit the previous capture or duplicate a recognition.
        h.app.s2s_audio.close_capture(h.sid)
        assert h.sid not in h.app.s2s_audio.ingress
        await frames(stand,0.,8)
        new=h.app.s2s_audio.ingress[h.sid]
        assert new is not owner and allocations==[owner,new] and len(calls)==1


async def test_native_descriptor_keeps_expiry_and_approved_info_owner_maintenance(monkeypatch):
    async with opened(output=False) as (h,stand):
        ctx=h.app._bounded_dialogue_context(h.sid)
        now=h.app.monotonic_now();owner=h.app._information_owner(h.sid)
        ctx._approved_information={
            'date':{'owner':owner,'expires_at':now+100.,'status':'available','text':'synthetic current fact'},
            'weather':{'owner':owner,'expires_at':now-1.,'status':'available','text':'synthetic expired fact'},
            'schedule':{'owner':('retired-synthetic-owner',None,None),'expires_at':now+100.,'status':'available','text':'synthetic stale fact'},
        }
        prompts,allocations,_=count_preparation(h,monkeypatch)
        await frames(stand,0.,4)
        assert list(ctx._approved_information)==['date']
        assert ctx._approved_information['date']['text']=='synthetic current fact'
        assert not prompts and len(allocations)==1


@pytest.mark.parametrize('adapter',['instance','subclass','generic'])
async def test_non_native_or_overridden_feed_retains_full_original_context(monkeypatch,adapter):
    async with opened(output=False) as (h,stand):
        app=h.app; original=app.s2s_audio
        expected=app._canonical_audio_context(h.sid)
        observed=[]
        if adapter=='instance':
            feed=original.feed_audio
            async def adapted(sid,samples,context,**kwargs):
                observed.append(context)
                return await feed(sid,samples,context,**kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(original,'feed_audio',adapted)
                await frames(stand,0.,3)
        else:
            class Adapted(LocalS2SPipeline):
                async def feed_audio(self,sid,samples,context,**kwargs):
                    observed.append(context)
                    return AudioTurnResult('collecting')
            class Generic:
                async def feed_audio(self,sid,samples,context,**kwargs):
                    observed.append(context)
                    return AudioTurnResult('collecting')
            replacement=(Adapted(original.vad,original.recognizer,original.conversation,original.config)
                         if adapter=='subclass' else Generic())
            try:
                app.s2s_audio=replacement
                seq=h.app.canonical_runtime.sessions[h.sid].last_sequence_by_source.get('uart_pcm_frame',0)+100
                result=await app.receive_audio_async(h.sid,(0.,)*512,seq)
                assert result['audio_status']=='collecting'
            finally: app.s2s_audio=original
        assert observed and all(isinstance(item,ConversationContext) and item.node_id==expected.node_id
               and item.profile==expected.profile and item.system_prompt==expected.system_prompt for item in observed)


async def test_capture_descriptor_cannot_bypass_canonical_turn_authority(monkeypatch):
    async with opened(output=False) as (h,stand):
        typ=getattr(s2s,'_CanonicalCaptureContext',None)
        assert typ is not None
        pipeline=h.app.s2s_audio
        assert h.sid not in pipeline.ingress
        with pytest.raises(ValueError,match='application turn handler'):
            await pipeline.feed_audio(h.sid,(.125,)*512,typ('bear_dialogue'))
        assert h.sid not in pipeline.ingress


async def test_actual_name_age_and_admitted_model_request_remain_full_and_fresh(monkeypatch):
    async with name_capture(hint=False) as (h,stand,_):
        await complete(h,stand)
        result=await say(h,stand,'Меня зовут Витя')
        assert h.state.display_name=='Витя' and h.state.onboarding_name_collected
        assert h.state.mode=='exhibition_age_prompt'
        await complete(h,stand);await key(h,stand,4);await complete(h,stand)
        assert h.state.age_years==4
        await h.send('ExhibitionOnboardingComplete')
        if h.state.active_audio_id=='SECTION_ROOT':
            await playback_started(h);await complete(h,stand)
        assert h.state.active_audio_id=='PHRASE_008'
        await playback_started(h);await decline(h,stand)
        if h.state.active_audio_id=='SECTION_ROOT':
            await playback_started(h);await complete(h,stand)
        await key(h,stand,6);await playback_started(h);await complete(h,stand);sync_sequence(h,stand)
        assert h.state.mode=='bear_dialogue' and not h.state.active_audio_id
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200)
        h.app.s2s_audio.close_capture(h.sid)
        install(h);requests=wire(monkeypatch,'{"type":"say","text":"Облака бывают разными."}')
        prompts,allocations,decode=count_preparation(h,monkeypatch)
        calls,reasons=recognize(h,'Расскажи про облака')
        await frames(stand,0.,5)
        assert not prompts and not requests
        await speech(stand,12);await silence(h,stand)
        assert reasons==['dialogue_turn'] and len(calls)==len(decode)==1
        assert requests and prompts and all(c.profile.display_name=='Витя' and c.profile.age==4 for c in prompts)
        assert all('Витя' in request['messages'][0]['content'] for request in requests)
        assert requests[-1]['messages'][-1]=={'role':'user','content':'Расскажи про облака'}
        assert h.state.display_name=='Витя' and h.state.age_years==4
        assert not hasattr(decode[0],'profile') and len(allocations)==1


@pytest.mark.parametrize('scope',['schedule-only','revoke-at-personalize-check'])
async def test_exact_capture_preserves_specialized_identity_capability_and_revocation(scope,monkeypatch):
    async with opened(output=False) as (h,stand):
        app=h.app;state=h.state;sid=h.sid
        # A synthetic local receipt, with the same liveness callback and
        # capability logic as the real authorized identity path. No patient data.
        fields={'identity_request_id':'capture-synthetic-receipt','identity_expires_monotonic':app.monotonic_now()+100.,
                'identity_ready_deadline':None,'identity_capabilities':['schedule'] if scope=='schedule-only' else ['personalize'],
                'profile_status':'identified','profile_ref':'capture-synthetic-profile','display_name':'PRIVATE_SYNTHETIC_NAME'}
        before={key:getattr(state,key) for key in fields}
        prior_optional=app.optional_identity
        original_scope=app._identity_scope_live; full=app._canonical_audio_context
        live=[True];checks=[]
        request={'request_id':fields['identity_request_id'],'current':lambda:live[0]}
        def observe(session_id,capability=None):
            if session_id==sid:
                checks.append(capability)
                if capability=='personalize' and scope=='revoke-at-personalize-check':
                    # Revocation arriving between generic frame admission and
                    # the original specialized context liveness check.
                    live[0]=False
            return original_scope(session_id,capability)
        try:
            app.optional_identity=True
            for key,value in fields.items():setattr(state,key,value)
            app._identity_requests[sid]=request
            with monkeypatch.context() as patch:
                patch.setattr(app,'_identity_scope_live',observe)
                prompts,_,_=count_preparation(h,patch)
                seq=max(state.last_sequence_by_source.get('uart_pcm_frame',0),state.last_sequence_by_source.get('uart_audio',0))+100
                await app.receive_audio_async(sid,(0.,)*512,seq)
                assert 'personalize' in checks and not prompts
                if scope=='revoke-at-personalize-check':
                    assert request['revoked'] is True
                    live[0]=True  # A failed source check cannot revive on next poll.
                    assert not original_scope(sid)
                    stale=await app.receive_audio_async(sid,(0.,)*512,seq+1)
                    assert stale['reason']=='stale_profile_context'
                else:
                    assert original_scope(sid,'schedule') and not original_scope(sid,'personalize')
                    assert not request.get('revoked')
                # The full later model context is still independently fail-closed.
                redacted=full(sid)
                assert redacted.profile.display_name is None
                assert 'PRIVATE_SYNTHETIC_NAME' not in redacted.system_prompt
        finally:
            app._identity_requests.pop(sid,None);app.optional_identity=prior_optional
            for key,value in before.items():setattr(state,key,value)
