"""Guest greeting: public-name assets and synthetic inputs only."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import asyncio
import pytest
from app.foundation.config import Settings
from app.foundation.name_audio import NameAudioRegistry
from app.foundation.s2s import CachedTTSProvider, AudioChunk
from app.foundation.stand import HardwareIntegrationStand
from test_child_button_access import ChildHarness
from test_name_hint_capture_continuity import playback_started
from test_onboarding_voice_slots import speech

PERSONAL='NAME_GREETING'
NEUTRAL='PHRASE_107'

async def visitor(h, line='Андрюша меня зовут', confidence=.774):
    await h.name();await h.complete()
    await speech(h,'recognized_pcm',line,confidence)

async def wait_age(h,line='Андрюша меня зовут'):
    await visitor(h,line)
    assert h.state.active_audio_id=='PHRASE_108' and h.state.onboarding_name_collected
    await h.complete()
    assert h.state.mode=='exhibition_age_selection'

@pytest.mark.asyncio
@pytest.mark.parametrize('age,band',[(2,'1-3'),(5,'4-5'),(7,'6-7'),(12,'6-7'),(4.5,'4-5')])
@pytest.mark.parametrize('route',['key','recognized_pcm'])
async def test_guest_route_keeps_age_then_greets_once(age,band,route):
    h=ChildHarness()
    try:
        await wait_age(h)
        h.app.name_audio_registry=None
        h.render.texts.clear()
        if route=='key' and isinstance(age,int) and age<=7:
            await h.button(age);await h.release(age)
        else:
            await speech(h,'typed' if route=='key' else route,str(age))
        if age==4.5:
            assert h.state.active_audio_id=='AGE_ACCEPTED'
            assert 'четыре с половиной' in h.render.texts[-1]
            await h.complete()
        assert h.state.age_band==band and h.state.reported_age==age
        assert h.state.age_years==(None if age>=8 else int(age))
        assert h.state.active_audio_id==PERSONAL
        assert h.render.texts.count('Рад знакомству, Андрюша!')==1
        assert 'Андрей' not in repr(h.render.texts)
        assert not any('Андрюша' in repr(x) for x in (h.app.last_canonical_effects,h.state.snapshot()))
        before=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{'response_id':NEUTRAL,**{k:before[k] for k in (
            'token','generation','playback_id','playback_lease')}})
        assert h.state.active_audio_id==PERSONAL
        await playback_started(h)
        await h.complete()
        assert h.state.mode=='exhibition_onboarding_complete'
        assert [x.get('pattern') for x in h.app.last_canonical_effects if x.get('type')=='lighting_wave_intent']==['onboarding_closing_wave']
        after=h.state.state_version
        await h.send('AudioCompleted',{'response_id':PERSONAL,**{k:before[k] for k in (
            'token','generation','playback_id','playback_lease')}})
        assert h.state.state_version==after and h.render.texts.count('Рад знакомству, Андрюша!')==1
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('line,name,recorded',[
    ('Меня зовут Полина','Полина',True),
    ('Меня зовут Андрей','Андрей',True),
    ('Андрюша меня зовут','Андрюша',False),
    ('Меня зовут Али-Муса','Али-Муса',False),
    ('Меня зовут МухӀаммад','МухӀаммад',False),
])
async def test_matching_recording_or_exact_literal_not_part_of_compound(line,name,recorded):
    h=ChildHarness()
    try:
        await wait_age(h,line)
        assert h.state.display_name==name
        reg=NameAudioRegistry(Path('assets/names/manifest.json'))
        assert bool(reg.resolve(name,case='nominative'))==recorded
        h.app.name_audio_registry=reg
        calls=[];pcm=[]
        async def synth(text,token,cancelled):
            calls.append(text)
            return AudioChunk((.05,)*2400,24000,token)
        h.render.synthesize=synth
        cache=CachedTTSProvider(h.render)
        h.app.bounded_s2s.tts=cache
        before=deepcopy(cache.cache)
        h.app.audio.play_pcm_owned=lambda handle,wave:pcm.append((handle.response_id,len(wave.samples)))
        logs=[]
        h.app._journal_audio_plan=lambda s,r,t,src,private=False,**kw: logs.append((r,t,private))
        await h.button(5)
        assert pcm and pcm[0][0]==PERSONAL and len(pcm)==1
        assert logs==[(PERSONAL,None,True)] and cache.cache==before
        if recorded:
            assert len(calls)==1 and calls[0].strip().rstrip(',')=='Рад знакомству'
            assert pcm[0][1]==2400+840+len(reg.resolve(name).samples)
        else:
            assert calls==[f'Рад знакомству, {name}!'] and pcm[0][1]==2400
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['skipped','unresolved','declined','weak','bystander','verified','corrected'])
async def test_not_personalized_until_properly_accepted(kind):
    h=ChildHarness()
    try:
        h.app.name_audio_registry=None
        if kind=='skipped':
            await h.name();await h.button(7);await h.release(7)
        elif kind in ('unresolved','declined','verified'):
            await visitor(h,'Ира, наверное')
            assert h.state.pending_name=='Ира' and h.state.display_name is None
            await h.complete()
            if kind=='verified': await speech(h,'recognized_pcm','Да')
            elif kind=='declined':
                await speech(h,'recognized_pcm','Нет')
                await h.button(7);await h.release(7)
            else: await h.button(7);await h.release(7)
        elif kind=='corrected':
            await wait_age(h,'Рома')
            await speech(h,'recognized_pcm','Нет, меня зовут Ира')
            assert h.state.display_name=='Ира'
        else:
            await visitor(h, 'Ира' if kind=='weak' else 'Привет, Ира, как дела?',.01 if kind=='weak' else .99)
            assert h.state.display_name is None and not h.state.pending_name
            await h.button(7);await h.release(7)
        h.render.texts.clear()
        await h.button(5)
        if kind in ('verified','corrected'):
            assert h.state.active_audio_id==PERSONAL and h.render.texts==['Рад знакомству, Ира!']
        else:
            assert h.state.active_audio_id==NEUTRAL and not h.render.texts
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('case',['normal','replaced','missing','safety','epoch','profile','end','next','other'])
async def test_pcm_guard_revokes_stale_guest_owner(case):
    h=ChildHarness();stand=HardwareIntegrationStand(Settings(profile='mock'),background_scheduler=False)
    orig=stand.application
    try:
        await wait_age(h)
        await h.button(3)
        assert h.state.active_audio_id==PERSONAL
        stand.application=h.app;stand.active_session_id=h.sid
        binding=(h.state.profile_ref,h.state.identity_request_id)
        handle=h.played[-1]
        assert stand._pcm_owner_current(handle,binding)
        await playback_started(h)
        assert stand._pcm_owner_current(handle,binding)
        bad=[replace(handle,token=handle.token+1),replace(handle,generation=handle.generation+1),
             replace(handle,playback_lease='old'),replace(handle,playback_id='old')]
        assert not any(stand._pcm_owner_current(other,binding) for other in bad)
        if case=='normal':await h.complete()
        if case=='replaced':h.state.display_name='Ира'
        if case=='missing':h.state.onboarding_name_collected=False
        if case=='safety':h.state.safety_severity='concern'
        if case=='epoch':h.app._profile_context_generations[h.sid]=77
        if case=='profile':h.state.profile_status='identified'
        if case=='other':binding=('guest-b','different-request')
        if case=='end':await h.app.session_action(h.sid,'end',ownership_guard=lambda:True)
        if case=='next':
            await h.send('HandsetPlaced');await h.name();await h.complete()
            version=h.state.state_version
            await h.send('AudioCompleted',{k:getattr(handle,k) for k in (
                'response_id','token','generation','playback_id','playback_lease')})
            assert h.state.state_version==version and h.state.display_name is None
        assert not stand._pcm_owner_current(handle,binding)
    finally:
        stand.application=orig
        await h.close();await stand.aclose()

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['early','partly_heard','cancelled'])
async def test_single_nameless_recording_only_if_render_never_started(kind):
    h=ChildHarness();pending=None
    try:
        await wait_age(h)
        h.app.name_audio_registry=None
        before=len(h.played)
        if kind=='early':
            async def fail(*a,**kw):return None
            h.render.synthesize=fail
            await h.button(4)
            assert len(h.played)==before and h.state.active_audio_id==NEUTRAL
            await h.complete()
            assert h.state.mode=='exhibition_onboarding_complete'
        elif kind=='partly_heard':
            await h.button(4)
            assert h.state.active_audio_id==PERSONAL
            await playback_started(h)
            await h.complete(failed=True)
            assert len(h.played)==before+1 and h.state.active_audio_id is None
            assert h.state.substate=='audio_failed_safe_stop'
        else:
            h.render.entered.clear()
            h.render.block=asyncio.Event()
            pending=asyncio.create_task(h.button(4))
            await asyncio.wait_for(h.render.entered.wait(),3)
            await h.app.session_action(h.sid,'end',ownership_guard=lambda:True)
            h.render.block.set();await pending
            assert len(h.played)==before and not h.app._active_audio
    finally:
        if h.render.block:h.render.block.set()
        if pending:await asyncio.gather(pending,return_exceptions=True)
        await h.close()
