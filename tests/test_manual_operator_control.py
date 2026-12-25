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
        assert len(stand.lighting_output.commands)==18
        assert {cmd.element_id for cmd in stand.lighting_output.commands}==set(range(18))
        assert not any(cmd.follow_fill for cmd in stand.lighting_output.commands)
        assert r.json()['light_receipt']['status']=='accepted_unconfirmed'
        assert (await c.post(path,json=body,headers=h)).status_code==200 and len(stand.lighting_output.commands)==18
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
        assert owner.snapshot()['speech_reason']=='playback_unconfirmed'  # mock sink is not a host write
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

@pytest.mark.asyncio
async def test_manual_fill_color_channel_is_independent_and_cleanup_does_not_relight():
    from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput
    from test_digit_fill_encoding import opened, targets
    owner,node,_,_=make()
    adapter,wire=opened("fill_color")
    out=PhysicalLightingOutput(adapter)
    owner.stand.lighting_output=out
    owner.stand.application.led.output=owner.stand.application.led.exhibition_effects.output=out
    try:
        # All default indicators follow their fill in scenario mode.
        await owner.apply({"visit":owner.snapshot()["visit"],"request_id":str(uuid.uuid4()),
                           "action":"light","channel":3,"on":True}, '"'+owner.snapshot()["revision"]+'"')
        out.flush()
        assert targets(wire)[3]==1
        assert targets(wire)[2]==targets(wire)[4]==0
        # The next canonical safety frame must not retain a borrowed lamp.
        node.mode="safety_stop"
        owner.overlay.set_elements([LightingCommand(16,1)])
        out.flush()
        assert targets(wire)[3]==0 and targets(wire)[16]==1
    finally:
        owner.detach(False)
        out.close();adapter.close()


def physical_owner(mode="fill_color", transport=None):
    from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput
    from test_digit_fill_encoding import Wire
    owner,node,_,_=make()
    wire=transport or Wire()
    adapter=SerialLightingAdapter("synthetic-v12",transport=wire,digit_mode=mode)
    adapter.open()
    out=PhysicalLightingOutput(adapter)
    owner.stand.lighting_output=out
    owner.stand.application.led.output=owner.stand.application.led.exhibition_effects.output=out
    owner.stand.physical_hardware_ready=lambda: out.diagnostics()["output_ready"] and adapter.is_ready()
    return owner,node,out,adapter,wire


async def command(owner, action, **fields):
    snapshot=owner.snapshot()
    return await owner.apply({"visit":snapshot["visit"],"request_id":str(uuid.uuid4()),
                              "action":action,**fields}, '"'+snapshot["revision"]+'"')


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy","fill_color"])
async def test_every_manual_channel_has_exact_independent_wire_state(mode):
    from test_digit_fill_encoding import targets
    owner,_,out,adapter,wire=physical_owner(mode)
    try:
        # Exercise authorized first command, then actual underlying manual
        # lease for all 18 raw outputs without artificial API rate bypass.
        response=await command(owner,"blackout")
        assert response["independent"] and response["channel_semantics"]=="desired_binary_targets"
        out.flush()
        assert targets(wire)==dict.fromkeys(range(18),0)
        for channel in range(18):
            future,gen=owner.overlay.manual({channel:1})
            out.flush()
            assert future.result() is True and out.owner_generation()==gen
            assert targets(wire)=={i:int(i==channel) for i in range(18)}
            future,_=owner.overlay.manual({channel:0})
            out.flush()
            assert future.result() is True and targets(wire)==dict.fromkeys(range(18),0)
        assert owner.snapshot()["wire_channels"]==[0]*18
    finally:
        owner.detach(True);out.close();adapter.close()


@pytest.mark.asyncio
async def test_release_restores_latest_scene_follow_fill_policy_and_exact_receipt():
    from test_digit_fill_encoding import targets
    owner,_,out,adapter,wire=physical_owner()
    try:
        out.set_elements([LightingCommand(3,1),LightingCommand(2,0,0,True),LightingCommand(4,0,0,False)])
        out.flush()
        assert targets(wire)[2]==2 and targets(wire)[4]==0
        await command(owner,"light",channel=3,on=False)
        out.flush()
        assert targets(wire)[2]==targets(wire)[3]==targets(wire)[4]==0
        # A newer canonical scene still owns the hidden state and policy.
        owner.overlay.set_elements([LightingCommand(3,1),LightingCommand(2,0,0,True),
                                    LightingCommand(4,0,0,False),LightingCommand(16,1)])
        out.flush()
        assert targets(wire)[3]==0 and targets(wire)[16]==1
        response=await command(owner,"release")
        out.flush()
        receipt=owner.snapshot()["light_receipt"]
        assert receipt["request_id"]==response["light_receipt"]["request_id"]
        assert receipt["status"]=="host_written" and receipt["host_write_completed"]
        assert not receipt["firmware_acknowledged"] and not receipt["optical_verified"]
        assert not owner.snapshot()["manual"]
        assert targets(wire)[3]==1 and targets(wire)[2]==2 and targets(wire)[4]==0 and targets(wire)[16]==1
        out.set_element(3,0);out.flush();out.set_element(3,1);out.flush()
        assert targets(wire)[2]==2 and targets(wire)[4]==0
    finally:
        owner.detach(False);out.close();adapter.close()


@pytest.mark.asyncio
async def test_queued_receipt_truth_and_successor_safety_fences_old_native_write():
    import threading
    from test_digit_fill_encoding import Wire, targets
    class GateWire(Wire):
        def __init__(self):
            super().__init__();self.entered=threading.Event();self.release=threading.Event()
        def write(self,data):
            if not self.entered.is_set():
                self.entered.set()
                assert self.release.wait(3)
            return super().write(data)
    wire=GateWire()
    owner,node,out,adapter,_=physical_owner(transport=wire)
    try:
        response=await command(owner,"light",channel=3,on=True)
        assert await asyncio.to_thread(wire.entered.wait,1)
        receipt=response["light_receipt"]
        assert receipt["status"]=="queued" and not receipt["host_write_completed"]
        assert response["channels"][3]==1 and response["wire_channels"]==[None]*18
        old_future,old_generation=owner.light_receipts[receipt["request_id"]][1]
        node.mode="safety_stop"
        successor=[LightingCommand(i,int(i==16),0,False) for i in range(18)]
        owner.overlay.set_elements(successor)
        assert out.owner_generation()!=old_generation
        wire.release.set();out.flush()
        assert old_future.result() is False
        assert targets(wire)=={i:int(i==16) for i in range(18)}
        snapshot=owner.snapshot()
        assert not snapshot["manual"] and not snapshot["writable"]
        assert snapshot["wire_channels"][3]==0 and snapshot["wire_channels"][16]==1
        assert not snapshot["optical_verified"]
    finally:
        wire.release.set();owner.detach(False);out.close();adapter.close()


@pytest.mark.asyncio
async def test_dark_receipt_and_disconnect_drop_manual_lease_without_restore():
    from test_digit_fill_encoding import targets
    owner,_,out,adapter,wire=physical_owner()
    try:
        await command(owner,"light",channel=3,on=True);out.flush()
        result=await owner.overlay.write_dark_frame(
            tuple(LightingCommand(i,0,0,False) for i in range(18)),wait_s=1.)
        assert result[0] and targets(wire)==dict.fromkeys(range(18),0)
        owner.detach(True);out.flush()
        assert targets(wire)==dict.fromkeys(range(18),0)
        await command(owner,"light",channel=13,on=True);out.flush()
        # Synthetic RX failure revokes the sole writer generation. It is not
        # a request to restore any of the borrowed or canonical lit targets.
        cursor=len(wire.lines)
        out._external_fault({"stage":"serial_read","cause_type":"OSError"})
        snapshot=owner.snapshot()
        assert not snapshot["writable"] and snapshot["channels"] is None
        assert snapshot["wire_channels"] is None and not snapshot["manual"]
        assert len(wire.lines)==cursor
    finally:
        owner.detach(False);out.close();adapter.close()


@pytest.mark.asyncio
async def test_rate_limit_is_bounded_across_commands_and_release_remains_available():
    owner,_,out,_=make()
    try:
        await command(owner,"light",channel=0,on=True)
        expiry=owner.lease.when()
        for i in range(1,12):
            await command(owner,"light",channel=i,on=True)
            assert owner.lease.when()==expiry
        with pytest.raises(Refusal) as exc:
            await command(owner,"light",channel=12,on=True)
        assert exc.value.status==429
        released=await command(owner,"release")
        assert not released["manual"] and not any(out.snapshot().values())
    finally:
        owner.detach(False)


@pytest.mark.asyncio
async def test_verified_fresh_idle_is_light_only_no_guest_and_next_hook_revokes():
    from test_digit_fill_encoding import targets
    owner,_,out,adapter,wire=physical_owner()
    app=owner.stand.application
    app.sessions.clear();app.canonical_runtime.sessions.clear()
    owner.stand._physical_pending_count=0;owner.stand._handset_physical_edge_serial=1
    hid={'level_source':'last_observed_hid','status':'active','space_pressed':True,
         'pressed_buttons':[],'input_desynchronized':False,'physical_ready':True,
         'reader_alive':True,'semantic_input_accepted':True}
    owner.stand._input_diagnostics=lambda:dict(hid)
    try:
        snapshot=owner.snapshot()
        assert snapshot['writable'] and not snapshot['speech'] and snapshot['handset']=='down'
        saved={"visit":snapshot["visit"],"request_id":str(uuid.uuid4()),
               "action":"light","channel":14,"on":True}
        await owner.apply(saved,'"'+snapshot['revision']+'"')
        out.flush()
        assert targets(wire)[14]==1 and not app.sessions and not app.canonical_runtime.sessions
        # The real HID ingress exposes the physical edge serial and observed
        # hook level before the canonical pickup frame is presented.
        owner.stand._handset_physical_edge_serial+=1
        hid['space_pressed']=False
        owner.overlay.set_elements([LightingCommand(i,int(i==13),0,False) for i in range(18)])
        out.flush()
        assert targets(wire)=={i:int(i==13) for i in range(18)}
        snapshot=owner.snapshot()
        assert not snapshot['writable'] and not snapshot['speech'] and not snapshot['manual']
        assert snapshot['visit']!=saved['visit']
        with pytest.raises(Refusal):
            await owner.apply(saved,'"'+snapshot['revision']+'"')
        assert not app.sessions and not app.canonical_runtime.sessions
    finally:
        owner.detach(False);out.close();adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['space_pressed','pressed_buttons','input_desynchronized','physical_ready','pending','alert'])
async def test_idle_maintenance_requires_actual_safe_hid_and_no_alert(bad):
    owner,_,out,adapter,_=physical_owner()
    app=owner.stand.application
    app.sessions.clear();app.canonical_runtime.sessions.clear()
    owner.stand._physical_pending_count=0
    hid={'level_source':'last_observed_hid','status':'active','space_pressed':True,
         'pressed_buttons':[],'input_desynchronized':False,'physical_ready':True,
         'reader_alive':True,'semantic_input_accepted':True}
    owner.stand._input_diagnostics=lambda:dict(hid)
    if bad=='pending':owner.stand._physical_pending_count=1
    elif bad=='alert':owner.stand.operator=N(has_active_alerts=lambda:True)
    elif bad=='pressed_buttons':hid[bad]=[3]
    else:hid[bad]=not hid[bad]
    try:
        snapshot=owner.snapshot()
        assert not snapshot['writable'] and not snapshot['speech']
        assert snapshot['light_receipt'] is None and not any(out.snapshot().values())
    finally:
        owner.detach(False);out.close();adapter.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('interrupt',[False,True])
async def test_manual_native_speech_owns_visit_not_its_led_frame(monkeypatch,interrupt):
    """Real queue, physical UART generation and SoundDevice writes; only USB/PCM devices are substituted."""
    import sys
    from test_native_audio_stream_queue import NativeTTS
    from app.foundation.s2s import (BoundedConversationEngine,MockLLMProvider,SoundDevicePlaybackController,
        RVCProvider,CachedTTSProvider)
    from app.foundation.config import Settings
    from app.foundation import s2s
    owner,node,out,adapter,wire=physical_owner()
    playback=SoundDevicePlaybackController(generated_gain=SoundDevicePlaybackController.C21_GENERATED_GAIN)
    writes=[];states=[];phases=[]
    class Stream:
        def __init__(self,**kw): pass
        def start(self): pass
        def write(self,pcm):writes.append(pcm.copy());return False
        def stop(self):pass
        def close(self):pass
        def abort(self):pass
    monkeypatch.setitem(sys.modules,'sounddevice',N(OutputStream=Stream))
    monkeypatch.setattr(s2s,'_ensure_sounddevice_ready',lambda *args:None)
    async def lighting(sid,phase,**kw):
        phases.append(phase)
        # Both set_steady and start_breathing begin a fresh effect by this call.
        out.invalidate_pending()
        out.set_elements([LightingCommand(4,int(phase=='output'))])
        if phase=='output' and interrupt:node.safety_severity='urgent'
        states.append(owner.snapshot()['speech_phase'])
    e=BoundedConversationEngine(MockLLMProvider([]),CachedTTSProvider(NativeTTS()),RVCProvider(),playback,
        settings=Settings(profile='mock',voice_conversion='off'),lifecycle_hook=lighting)
    e.response_validator.mini=object()
    async def approved(*args,**kw):return N(allowed=True,blocked=False)
    e.response_validator.validate=approved
    owner.stand.application.bounded_s2s=e
    try:
        snap=owner.snapshot()
        req=str(uuid.uuid4())
        await owner.apply({'visit':snap['visit'],'request_id':req,'action':'say','text':'Привет.'},'"'+snap['revision']+'"')
        await asyncio.wait_for(owner.worker,3)
        latest=owner.snapshot(); receipt=latest['speech_receipt']
        assert latest['visit']==snap['visit'] and receipt['request_id']==req
        assert 'output' in phases and out.owner_generation()>0 and not latest['speech_active']
        if interrupt:
            assert receipt['status']=='interrupted' and not writes and not receipt['host_pcm_completed']
            assert receipt['validation_ms'] >= 0 and receipt['request_to_host_pcm_ms'] is None
        else:
            assert receipt['status']=='completed' and receipt['pcm_samples']==24 and receipt['host_pcm_completed']
            assert 0 <= receipt['validation_ms'] <= receipt['request_to_host_pcm_ms']
            assert 0 <= receipt['validated_to_host_pcm_ms'] <= receipt['request_to_host_pcm_ms']
            assert 'listening' in phases and writes and any((w != 0).any() for w in writes)
    finally:
        owner.detach(False);out.close();adapter.close()


@pytest.mark.asyncio
async def test_manual_validation_may_finish_after_the_same_chat_pcm_naturally_retires():
    from app.foundation.s2s import (BoundedConversationEngine, ConversationContext,
        MockLLMProvider, MockTTSProvider, MockPlaybackController, RVCProvider)
    from app.foundation.config import Settings
    started, release = asyncio.Event(), asyncio.Event()
    delivered = []

    class Playback(MockPlaybackController):
        async def play(self, audio):
            await super().play(audio)
            delivered.append(audio.token)
            if not started.is_set():
                started.set()
                await release.wait()

    playback = Playback()
    engine = BoundedConversationEngine(MockLLMProvider(['<say>В лесу растёт дерево.</say>']),
        MockTTSProvider(), RVCProvider(), playback,
        settings=Settings(profile='mock',voice_conversion='off'),allow_quick_replies=False)
    owner, node, _, log = make()
    owner.stand.application.bounded_s2s = engine
    context = ConversationContext('x','canonical_product','bear_dialogue',('__all__',),(),5,120,2)
    turn = asyncio.create_task(engine.run_text_turn('Расскажи о лесе.',context))
    try:
        await asyncio.wait_for(started.wait(),3)
        generation = engine._capture_cancel_scope('x')[2]
        engine.response_validator.mini = object()
        async def approved(text):
            release.set()
            await turn
            assert engine._capture_cancel_scope('x') == (None,None,generation)
            return N(allowed=True,blocked=False)
        engine.response_validator.validate = approved
        owner.snapshot()
        await owner.speak(owner.context(),'Добрый день!')
        await asyncio.wait_for(owner.worker,3)
        assert ('operator','Добрый день!') in log and len(delivered)==2
        assert delivered[0] != delivered[1]
    finally:
        release.set()
        if owner.worker and not owner.worker.done(): owner.worker.cancel()
        if not turn.done(): turn.cancel()
        await asyncio.gather(turn,*([owner.worker] if owner.worker else []),return_exceptions=True)
        await engine.cancel_session('x')


def test_audio_scope_rebase_can_only_lose_same_owned_objects():
    from app.foundation.audio_interruption import retired_audio_scope
    task, queue = object(), object()
    original = (task,queue,5)
    assert retired_audio_scope(original,(None,None,5))
    assert retired_audio_scope(original,(task,None,5))
    assert retired_audio_scope(original,(task,queue,5))
    assert not retired_audio_scope(original,(None,None,6))
    assert not retired_audio_scope(original,(object(),None,5))
    assert not retired_audio_scope(original,(None,object(),5))
    assert not retired_audio_scope((None,None,5),original)


def test_manual_projection_reuses_only_one_live_readiness_and_never_looks_writable_offline():
    owner,node,out,log=make()
    count=[]
    truth=iter([True,False,True])
    def readiness():
        count.append(1)
        return next(truth)
    def unexpected_idle_probe():
        pytest.fail('active handset projection must not evaluate the idle-only default')
    owner.stand.physical_hardware_ready=readiness
    owner._verified_idle=unexpected_idle_probe
    first=owner.snapshot()
    assert len(count)==1 and first['online'] and first['writable'] and first['speech']
    assert first['handset']=='up'
    lost=owner.snapshot()
    assert len(count)==2 and not lost['online'] and not lost['writable'] and not lost['speech']
    assert lost['channels'] is None and lost['handset']=='unknown'
    recovered=owner.snapshot()
    assert len(count)==3 and recovered['online'] and recovered['writable'] and recovered['speech']
    assert not out.commands and not log


@pytest.mark.asyncio
async def test_manual_snapshot_never_authorizes_later_mutation_or_voice_on_stale_readiness():
    owner,node,out,log=make()
    live=[True];calls=[]
    def readiness():
        calls.append(live[0]);return live[0]
    owner.stand.physical_hardware_ready=readiness
    status=owner.snapshot()
    assert status['speech'] and status['writable'] and calls==[True]
    live[0]=False
    body={'request_id':str(uuid.uuid4()),'visit':status['visit'],'action':'light','channel':1,'on':True}
    with pytest.raises(Refusal) as error:
        await owner.apply(body,'"'+status['revision']+'"')
    assert error.value.status==409 and calls==[True,False]
    assert not owner.voice_allowed(owner.context()) and calls==[True,False,False]
    assert not out.commands and not log


def test_manual_projection_failed_target_read_or_readiness_is_fail_closed():
    owner,_,out,_=make()
    def failed(): raise OSError('synthetic device lost')
    out.snapshot=failed
    first=owner.snapshot()
    assert not first['online'] and not first['writable'] and not first['speech']
    owner.stand.physical_hardware_ready=failed
    second=owner.snapshot()
    assert not second['online'] and not second['writable'] and not second['speech']
    assert second['handset']=='unknown' and second['channels'] is None


@pytest.mark.asyncio
async def test_manual_get_uses_one_readiness_per_authenticated_projection_and_denied_none():
    from fastapi import FastAPI
    import httpx
    from app.foundation.manual_control import install_manual
    fake,_,_,_=make()
    stand=fake.stand;stand.settings=N(stand_access_token='synthetic-manual-status',mutation_auth_policy='token_required')
    count=[];truth=iter([True,False])
    def readiness():
        count.append(1);return next(truth)
    stand.physical_hardware_ready=readiness
    api=FastAPI();owner=install_manual(api,stand);owner.enabled=True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://unit.test') as c:
        path='/stand/operator/manual'
        assert (await c.get(path)).status_code==401 and not count
        header={'x-stand-token':'synthetic-manual-status'}
        first=await c.get(path,headers=header)
        assert first.status_code==200 and first.headers['Cache-Control']=='no-store' and len(count)==1
        assert all(first.json()[k] for k in ('online','writable','speech'))
        second=await c.get(path,headers=header)
        assert second.status_code==200 and len(count)==2
        assert all(second.json()[k] is False for k in ('online','writable','speech'))
