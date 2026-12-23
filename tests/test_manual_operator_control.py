import asyncio
from types import SimpleNamespace as N
import uuid
import pytest
from app.foundation.lighting import FakeLightingOutput,LightingCommand
from app.foundation.manual_control import ManualOwner,Overlay,Refusal

def make(enabled=True):
    out=FakeLightingOutput(); node=N(mode='bear_dialogue',audio_open=True,handset='up',playback_lease=None,active_audio_id=None)
    async def approved(text):
        return N(allowed=text!='forbidden',blocked=text=='forbidden')
    traces=[]
    async def echo(sid,text,output_observer,ownership_guard,expected_scope):
        traces.append(('start',text));output_observer({'state':'planned','text':text})
        try:
            await asyncio.sleep(.2)
            output_observer({'state':'completed'});return N(chunks=(text,),fallback_reason=None)
        except asyncio.CancelledError:
            traces.append(('interrupted',text));raise
    engine=N(response_validator=N(fail_closed=True,enable_llm=True,enable_regex=True,mini=object(),validate=approved),
        speak_text=echo,_capture_cancel_scope=lambda sid:(None,None,None))
    app=N(sessions={'x':N(handset_up=True)},canonical_runtime=N(sessions={'x':node}),
          _session_epochs={'x':1},bounded_s2s=engine,_active_audio={},led=N(output=out,exhibition_effects=N(output=out)),
          _journal_audio_plan=lambda s,id,t,src,**kwargs:traces.append((src,t)) or {},
          _journal_private_output=lambda s:False,_journal_audio_state=lambda _h,event:traces.append(('audio',event)))
    s=N(application=app,active_session_id='x',lighting_output=out,_closed=False,physical_hardware_ready=lambda:True,
        _audio_owner_guard=lambda sid,physical:lambda:True)
    return ManualOwner(s,enabled),node,out,traces

@pytest.mark.asyncio
async def test_manual_lease_updates_newest_scene_and_physical_clear_wins():
    o,n,out,_=make()
    def b(x,**k):return {'visit':o.snapshot()['visit'],'request_id':str(uuid.uuid4()),'action':x,**k}
    async def do(x):return await o.apply(x,'"'+o.snapshot()['revision']+'"')
    cmd=b('light',channel=5,on=True); result=await do(cmd)
    assert result['channels'][5]==1 and result['manual']
    assert (await o.apply(cmd,'"old"'))['revision']==result['revision']
    with pytest.raises(Refusal):await do({**cmd,'on':False})
    p=o.overlay;p.set_elements([LightingCommand(5,0),LightingCommand(16,1)])
    assert out.snapshot()['5']==1 and out.snapshot()['16']==1
    await do(b('release'))
    assert out.snapshot()['5']==0 and out.snapshot()['16']==1 and o.stand.application.led.output is out
    await do(b('blackout'));o.overlay.clear_all();assert not o.overlay.borrow
    await do(b('release')); assert not any(out.snapshot().values())

@pytest.mark.asyncio
async def test_fail_closed_visit_retirement_and_no_stale_replay():
    o,n,out,_=make(False);s=o.snapshot()
    cmd={'visit':s['visit'],'request_id':str(uuid.uuid4()),'action':'light','channel':1,'on':True}
    with pytest.raises(Refusal):await o.apply(cmd,'"'+s['revision']+'"')
    assert not out.commands
    o.enabled=True;n.support_alert_kind='help_voice';assert not o.snapshot()['writable']
    n.support_alert_kind=None;o.stand.application._session_epochs['x']+=1
    with pytest.raises(Refusal):await o.apply(cmd,'"'+s['revision']+'"')
    assert not out.commands
    n.mode='safety_stop';assert not o.snapshot()['speech']
    o.stand.physical_hardware_ready=lambda:False;assert o.snapshot()['channels'] is None

@pytest.mark.asyncio
async def test_speech_full_validation_before_interrupt_and_separate_authorship():
    o,n,out,log=make()
    async def say(t):
        s=o.snapshot()
        return await o.apply({'request_id':str(uuid.uuid4()),'visit':s['visit'],'action':'say','text':t},'"'+s['revision']+'"')
    with pytest.raises(Refusal):await say('forbidden')
    assert not log
    await say('Один');await asyncio.sleep(.01)
    await say('Два');await asyncio.sleep(.01)
    assert ('interrupted','Один') in log and ('operator','Два') in log
    n.mode='safety_stop';await asyncio.sleep(.1)
    assert ('interrupted','Два') in log and ('audio','completed') not in log
    assert not out.commands

@pytest.mark.asyncio
async def test_full_voice_veto_precedes_side_effects():
    o,n,out,log=make();o.stand.application.bounded_s2s.response_validator.fail_closed=False
    s=o.snapshot();assert not s['speech']
    with pytest.raises(Refusal):await o.apply({'request_id':str(uuid.uuid4()),'visit':s['visit'],'action':'say','text':'Привет'},'"'+s['revision']+'"')
    assert not log

@pytest.mark.asyncio
async def test_http_role_origin_revision_and_real_fields_without_hardware():
    from fastapi import FastAPI
    import httpx
    from app.foundation.manual_control import install_manual
    stand=make()[0].stand
    stand.settings=N(stand_access_token='unit-test-session-token',mutation_auth_policy='token_required')
    app=FastAPI();owner=install_manual(app,stand);owner.enabled=True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://unit.test') as c:
        path='/stand/operator/manual'
        assert (await c.get(path)).status_code==401
        r=await c.get(path,headers={'x-stand-token':'unit-test-session-token'})
        s=r.json();assert len(s['channels'])==18
        h={'x-stand-token':'unit-test-session-token','origin':'http://unit.test','if-match':'"'+s['revision']+'"','x-operator-csrf':s['csrf']}
        body={'action':'light','request_id':str(uuid.uuid4()),'visit':s['visit'],'channel':16,'on':True}
        for key in ('x-operator-csrf','if-match','x-stand-token'):
            r=await c.post(path,json=body,headers={k:v for k,v in h.items() if k!=key});assert r.status_code in {401,403,428}
        assert (await c.post(path,json=body,headers={**h,'origin':'https://other.invalid'})).status_code==403
        assert (await c.post(path,json={**body,'channel':18},headers=h)).status_code==422
        assert (await c.post(path,json=body,headers={**h,'if-match':'"old"'})).status_code==409
        r=await c.post(path,json=body,headers=h);assert r.status_code==200 and r.json()['channels'][16]==1
        assert len(stand.lighting_output.commands)==1
        assert (await c.post(path,json=body,headers=h)).status_code==200 and len(stand.lighting_output.commands)==1
        owner.detach(True)

@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('safety_severity','concern'),('non_critical_alert_kind','child_complaint'),('pending_game_offer','word_game'),('dialogue_information_kind','weather')])
async def test_manual_speech_rejects_protected_dialogue_state(field,value):
    owner,node,_,log=make();setattr(node,field,value)
    assert not owner.snapshot()['speech']
    with pytest.raises(Refusal):await owner.speak(owner.context(),'Привет.')
    assert not log

@pytest.mark.asyncio
async def test_manual_real_queue_interrupts_ordinary_chat_and_retires_same_owner():
    from app.foundation.s2s import (BoundedConversationEngine, ConversationContext,
        MockLLMProvider, MockTTSProvider, MockPlaybackController, RVCProvider, CachedTTSProvider)
    from app.foundation.config import Settings
    started,released=asyncio.Event(),asyncio.Event()
    delivered=[]
    class Playback(MockPlaybackController):
        async def play(self,audio):
            await super().play(audio)
            delivered.append(audio.token)
            if len(delivered)==1:
                started.set();await released.wait()
    playback=Playback();tts=CachedTTSProvider(MockTTSProvider())
    engine=BoundedConversationEngine(MockLLMProvider(['<say>В лесу растёт дерево.</say>']),tts,RVCProvider(),playback,
        settings=Settings(profile='mock',voice_conversion='off'),allow_quick_replies=False)
    owner,node,_,log=make();owner.stand.application.bounded_s2s=engine
    context=ConversationContext('x','canonical_product','bear_dialogue',('__all__',),(),5,120,2)
    turn=asyncio.create_task(engine.run_text_turn('Расскажи о лесе.',context))
    try:
        await asyncio.wait_for(started.wait(),3)
        old=engine.active_queues['x'];assert engine.active_tasks['x'] is not None
        engine.response_validator.mini=object()
        validated=[]
        async def approved(text,*args,**kwargs):
            validated.append(text); return N(allowed=True,blocked=False)
        engine.response_validator.validate=approved
        owner.snapshot();await owner.speak(owner.context(),'Привет,  друг.')
        await asyncio.wait_for(owner.worker,3)
        assert old.closed and turn.done() and not engine.active_queues and not engine.active_tasks
        assert validated==['Привет, друг.'] and ('operator','Привет, друг.') in log
        assert len(delivered)==2 and delivered[0]!=delivered[1] and not tts.cache
        assert owner.phase=='Озвучено'
    finally:
        released.set()
        if owner.worker and not owner.worker.done(): owner.worker.cancel()
        if not turn.done(): turn.cancel()
        await asyncio.gather(turn,*([owner.worker] if owner.worker else []),return_exceptions=True)
        await engine.cancel_session('x')

@pytest.mark.asyncio
async def test_manual_validation_does_not_interrupt_new_owner():
    owner,node,_,log=make();engine=owner.stand.application.bounded_s2s
    token=[1]; engine._capture_cancel_scope=lambda sid:(None,None,token[0])
    async def approved(text):
        token[0]+=1
        return N(allowed=True,blocked=False)
    engine.response_validator.validate=approved
    owner.snapshot()
    with pytest.raises(Refusal) as e:await owner.speak(owner.context(),'Привет.')
    assert e.value.reason=='state_changed' and not log

@pytest.mark.asyncio
async def test_real_guarded_speech_does_not_restart_after_alert_during_old_cleanup():
    from app.foundation.s2s import (BoundedConversationEngine, MockLLMProvider, MockTTSProvider, MockPlaybackController, RVCProvider)
    from app.foundation.config import Settings
    entered,release=asyncio.Event(),asyncio.Event()
    class Playback(MockPlaybackController):
        async def stop(self):
            entered.set();await release.wait();await super().stop()
    owner,node,_,log=make()
    e=BoundedConversationEngine(MockLLMProvider(),MockTTSProvider(),RVCProvider(),Playback(),settings=Settings(profile='mock'))
    owner.stand.application.bounded_s2s=e
    e.response_validator.mini=object()
    async def approved(text): return N(allowed=True,blocked=False)
    e.response_validator.validate=approved
    owner.snapshot();await owner.speak(owner.context(),'Привет.')
    try:
        await asyncio.wait_for(entered.wait(),2)
        node.safety_severity='urgent';release.set()
        await asyncio.wait_for(owner.worker,2)
        assert not log and not e.active_queues and not e.active_tasks
        assert owner.phase=='Команда не принята'
    finally:
        release.set()
        await asyncio.gather(owner.worker,return_exceptions=True)
