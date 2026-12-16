"""Session-owned operator episodes over the real ASGI boundary; synthetic IDs only."""
import asyncio,httpx,json,sys
from contextlib import asynccontextmanager
from app.foundation.stand import create_stand_app
from app.foundation.lifecycle import RuntimeState
from app.foundation.config import Settings
from test_profile_onboarding import Client
from test_card_doctors_profile import doctor_card
from datetime import datetime,timezone
TOKEN='synthetic_operator_'+'a'*48
B='second-SYNTHETIC-guest'
@asynccontextmanager
async def clients(card=False, journal=False):
    api=create_stand_app(Settings(profile='mock',hardware_mode='simulator',stand_access_token=TOKEN,session_journal_mode='session' if journal else 'off',
        identity_mode='max_json' if card else 'guest_only'),phone_client=Client(doctor_card()) if card else None)
    h=api.state.stand
    api.state.lifecycle._state=RuntimeState.READY
    tx=httpx.ASGITransport(app=api)
    def user(token=TOKEN):return httpx.AsyncClient(transport=tx,base_url='http://test',headers={'x-stand-token':token})
    try:
        async with user() as ctrl,user() as op,user('') as guest:
            if card:
                b=h.application._max_client_boundary
                b.now=lambda:datetime(2029,1,1,tzinfo=timezone.utc)
                b.start(background=False)
                b.client.events.append({'kind':'patient_ready'})
                await b.step()
            yield h,ctrl,op,guest
    finally:
        if card:await h.application._max_client_boundary.close()
        await h.aclose()

async def button(ctrl,k,sid='stand'):
    for end in ('button','button-released'):
        a=await ctrl.post('/stand/'+end,json={'button_id':k,'session_id':sid})
        assert a.status_code==200,(end,a.status_code,a.json().get('error'))
        if end=='button':why=a.json()['reason']
    return why
async def hook(ctrl,sid,state):
    return await ctrl.post('/stand/handset',json={'session_id':sid,'state':state})
async def getop(op,**params):
    r=await op.get('/stand/operator',params=params)
    assert r.status_code==200 and r.headers['cache-control']=='no-store'
    assert B not in r.text and TOKEN not in r.text
    return r.json()
async def start(ctrl,up=False,sid="stand"):
    sim=(await ctrl.get('/stand/state')).json()['simulator']
    body={'action':'start','instance_id':sim['instance_id'],'epoch':sim['epoch'],
        'session_id':sim['session']['session_id'],'context_generation':sim['session']['context_generation']}
    res=await ctrl.post('/stand/simulator/action',json=body)
    assert res.status_code==200,(res.status_code,res.json().get('error'))
    if up: assert (await hook(ctrl,sid,'up')).status_code==200
    await button(ctrl,5,sid)
    if not up: assert (await hook(ctrl,sid,'up')).status_code==200
    r=await ctrl.post('/stand/text',json={'session_id':sid,'text':'Позови взрослого'})
    assert r.status_code==200 and r.json()['reason']=='help_requested'
    return dict(body,action='end')

import pytest
pytestmark=pytest.mark.asyncio
def changes(s):
    return [(i['kind'],i['data']['kind']) for i in s['items'] if i['kind'] in ('alert_opened','alert_ended')]

async def urgent(ctrl,sid):
    r=await ctrl.post('/stand/text',json={'session_id':sid,'text':'Мне трудно дышать'})
    assert r.status_code==200 and r.json()['reason'] in ('urgent_safety','safety_severity_raised','safety_stop_active')

@pytest.mark.parametrize('up,high',[(False,False),(True,False),(True,True)])
async def test_switch_preserves_private_alarm(up,high):
    async with clients() as (h,ctrl,op,guest):
        end=await start(ctrl,up)
        if high:await urgent(ctrl,'stand')
        original=await getop(op)
        a=original['alert']
        assert a['kind']==('urgent_safety' if high else 'help_requested')
        assert not a['adult_acknowledged'] and not a['delivery_confirmed']
        assert (await hook(ctrl,B,'up')).status_code==200
        assert h.application.canonical_runtime.sessions['stand'].mode=='safety_stop'
        panel=(await ctrl.get('/stand/state')).json()
        assert panel['canonical_state']['mode']=='voice_welcome'
        assert 'support_alert' not in panel['canonical_state'] and 'alerts' not in panel and 'episode' not in panel
        data=await getop(op,after=original['cursor'],stream=original['stream'])
        assert data['alert']==a and not changes(data)
        assert (await ctrl.post('/stand/simulator/action',json=end)).status_code==409
        assert (await hook(ctrl,B,'down')).status_code==200
        assert (await getop(op))['alert']==a
        await hook(ctrl,'stand','up')
        await button(ctrl,7)
        await button(ctrl,5)
        again=await getop(op)
        assert again['alert']==a and changes(again)==changes(original)
        await hook(ctrl,'stand','down')
        final=await getop(op)
        assert final['alert'] is None and not final['alerts']
        assert changes(final)==changes(original)+[('alert_ended',a['kind'])]
        assert [x['episode'] for x in final['items'] if x['kind'].startswith('alert_')]==[a['episode']]*len(changes(final))

@pytest.mark.parametrize('high',[False,True])
@pytest.mark.parametrize('first',['stand',B])
async def test_two_guests_each_owns_one_signal(first,high):
    async with clients() as (h,ctrl,op,guest):
        await start(ctrl)
        a=(await getop(op))['alert']
        await hook(ctrl,B,'up')
        await hook(ctrl,B,'down')
        await start(ctrl,True,B)
        if high:
            await urgent(ctrl,B)
            await urgent(ctrl,B)
        pair=await getop(op)
        assert len(pair['alerts'])==2 and a in pair['alerts']
        b=next(item for item in pair['alerts'] if item!=a)
        assert b['episode']!=a['episode'] and b['kind']==('urgent_safety' if high else 'help_requested')
        assert pair['alert']==(b if high else a)
        for sid in [first,B if first=='stand' else 'stand']:
            if sid=='stand':await hook(ctrl,sid,'up')
            await hook(ctrl,sid,'down')
            after=await getop(op)
            if sid==first:assert after['alerts']==[b if sid=='stand' else a]
        assert after['alerts']==[] and after['alert'] is None
        assert len([event for event in changes(after) if event[0]=='alert_ended'])==2

async def test_card_and_access():
    async with clients(True) as (h,ctrl,op,guest):
        end=await start(ctrl)
        assert h.application.canonical_runtime.sessions['stand'].profile_status=='identified'
        initial=(await getop(op))['alert']
        assert (await hook(ctrl,B,'up')).status_code==422
        assert (await getop(op))['alert']==initial
        assert (await guest.get('/stand/operator')).status_code==401
        assert (await guest.get('/console/operator')).status_code==401
        assert (await op.post('/stand/operator',json={'adult_acknowledged':True})).status_code==405
        assert (await getop(op))['alert']==initial
        assert (await ctrl.post('/stand/simulator/action',json=end)).status_code==200
        assert (await getop(op))['alert'] is None

async def test_direct_reset_and_new_episode():
    async with clients() as (h,ctrl,op,guest):
        end=await start(ctrl)
        a=(await getop(op))['alert']
        await hook(ctrl,B,'up')
        await h.application.reset_session(B)
        assert (await getop(op))['alert']==a
        await h.application.reset_session('stand')
        assert (await getop(op))['alert'] is None
        await hook(ctrl,'stand','up')
        await hook(ctrl,'stand','down')
        await start(ctrl)
        b=(await getop(op))['alert']
        assert b['episode']!=a['episode']
        assert (await ctrl.post('/stand/simulator/action',json=end)).status_code==409
        assert (await getop(op))['alert']==b
        await ctrl.post('/stand/reset',json={})
        assert (await getop(op))['alert'] is None

async def test_log_eviction_reconnect_and_repeat():
    async with clients() as (h,ctrl,op,guest):
        await start(ctrl)
        a=(await getop(op))['alert']
        await hook(ctrl,B,'up')
        for _ in range(245):h.operator.event({'type':'ButtonPressed','payload':{'button_id':1}})
        data=await getop(op,after=1,stream='stale')
        assert data['gap'] and len(data['items'])==240 and data['alerts']==[a]
        assert not changes(data)
        current=await getop(op,after=data['cursor'],stream=data['stream'])
        assert not changes(current) and current['alert']==a

