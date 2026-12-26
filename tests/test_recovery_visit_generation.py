"""Owner-bound native recovery witness via the actual physical stand route."""
from dataclasses import replace
import asyncio
import time

import httpx
import pytest
from app.foundation import stand
from app.foundation.domain import Event
from app.foundation.input_adapters import NormalizedInputEvent
from test_clinical_light_start import physical, eventually
from test_clinical_missing_hangup import SyncedReader
from test_clinical_usb import rig, ports

async def wait_physical(owner):
    # The real native callback schedules on the owner loop; settle the
    # handset timer, exact dispatch task and its private down receipt.
    await asyncio.sleep(.02)
    await eventually(lambda: owner._handset_down_timer is None and owner._physical_pending_count==0,timeout=4)


def physical_edge(owner, edge):
    owner.input_adapter.down=edge=='SpacePressed'
    owner._on_physical_input(NormalizedInputEvent(edge,{},'hid',time.time()),owner._hid_generation)


@pytest.mark.asyncio
async def test_real_visit_generation_survives_terminal_state_retirement(rig,ports,monkeypatch):
    rig.settings=replace(rig.settings,runtime_mode='exhibition')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',SyncedReader)
    monkeypatch.setattr(SyncedReader,'down',True)
    monkeypatch.setattr(SyncedReader,'verified',True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        await eventually(owner.physical_hardware_ready)
        client=httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://127.0.0.1',headers={'x-stand-token':owner.settings.stand_access_token})
        async with client:
            async def guard():
                x=(await client.get('/stand/usb-recovery-guard')).json()
                return x
            g0=await guard();assert g0['known'] and g0['session_generation']==0 and not g0['active_visit']
            physical_edge(owner,'SpaceReleased');await wait_physical(owner)
            cur=owner.application.canonical_runtime.sessions[owner.active_session_id]
            g1=await guard(); assert g1['known'] and g1['active_visit'] and g1['session_generation']>0
            # Actual duplicate lift is not a new protected visit.
            physical_edge(owner,'SpaceReleased');await wait_physical(owner)
            assert (await guard())['session_generation']==g1['session_generation']
            # Advance the actual owned welcome deadline using the application's
            # existing deterministic clock seam, not a crafted caller timer.
            before_version=cur.state_version
            app=owner.application
            offset=cur.welcome_deadline_monotonic-app.monotonic_now()+0.1
            clock=lambda:time.monotonic()+offset
            app.monotonic_now=clock
            app.canonical_runtime.monotonic_now=clock
            actual=await app.flush_welcome_timers();assert actual
            current=app.canonical_runtime.sessions[owner.active_session_id]
            assert current.state_version>before_version
            mid=await guard();assert mid['known'] and mid['active_visit'] and mid['session_generation']==g1['session_generation']
            physical_edge(owner,'SpacePressed');await wait_physical(owner)
            assert any(x['type']=='exhibition_reset' for x in owner.application.last_canonical_effects)
            assert owner.active_session_id not in owner.application.canonical_runtime.sessions
            g2=await guard();print('real guard generations',g0['session_generation'],g1['session_generation'],g2['session_generation'])
            assert g2['known'] and not g2['active_visit'] and g2['session_generation']==g1['session_generation']
            # This fixture deliberately disables the hotplug monitor; allow the
            # actual ordinary lifecycle pass to requalify the current owner.
            await owner._clinical_hardware_once()
            await eventually(api.state.lifecycle.admits_users)
            observed=[];original=owner.inject_physical
            async def observed_route(payload):
                out=await original(payload);observed.append(out.get('reason'));return out
            monkeypatch.setattr(owner,'inject_physical',observed_route)
            physical_edge(owner,'SpaceReleased');await wait_physical(owner)
            assert owner.active_session_id in owner.application.canonical_runtime.sessions, observed
            g3=await guard();assert g3['known'] and g3['active_visit'] and g3['session_generation']==g2['session_generation']+1


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',[False,True])
async def test_real_terminal_not_clean_until_actual_owned_cleanup_finishes(rig,ports,monkeypatch,fault):
    rig.settings=replace(rig.settings,runtime_mode='exhibition')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',SyncedReader)
    monkeypatch.setattr(SyncedReader,'down',True)
    monkeypatch.setattr(SyncedReader,'verified',True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        await eventually(owner.physical_hardware_ready)
        physical_edge(owner,'SpaceReleased');await wait_physical(owner)
        app=owner.application
        original=app._cleanup_session_resources
        entered,release=asyncio.Event(),asyncio.Event()
        async def hold(*args,**kw):
            entered.set()
            await release.wait()
            x=await original(*args,**kw)
            if fault:x={**x,'cleanup_stale':True}
            return x
        monkeypatch.setattr(app,'_cleanup_session_resources',hold)
        g1=owner.usb_recovery_guard_snapshot();assert g1['known'] and g1['active_visit']
        physical_edge(owner,'SpacePressed')
        try:
            await asyncio.wait_for(entered.wait(),3)
            pending=app._recovery_visit_generation.pending;assert pending is not None
            waiting=owner.usb_recovery_guard_snapshot();assert not waiting['known'] and waiting['active_visit']
            assert waiting['session_generation']==g1['session_generation']
        finally:
            release.set();await wait_physical(owner)
        assert any(x['type']=='exhibition_reset' for x in app.last_canonical_effects)
        final=owner.usb_recovery_guard_snapshot()
        assert final['session_generation']==g1['session_generation']
        assert final['known'] is not fault and final['active_visit'] is fault
        if not fault:
            monkeypatch.setattr(app,'_cleanup_session_resources',original)
            await owner._clinical_hardware_once()
            await eventually(api.state.lifecycle.admits_users)
            physical_edge(owner,'SpaceReleased');await wait_physical(owner)
            newer=owner.usb_recovery_guard_snapshot();assert newer['known'] and newer['active_visit']
            assert newer['session_generation']==g1['session_generation']+1
            # A late old terminal object is physically incapable of settling the next visit.
            assert not app._recovery_visit_generation.completed(pending,app.canonical_runtime.sessions,terminal_verified=True)
            assert owner.usb_recovery_guard_snapshot()['session_generation']==newer['session_generation']
            assert owner.usb_recovery_guard_snapshot()['active_visit']


@pytest.mark.asyncio
async def test_actual_urgent_marker_stable_and_operator_handset_is_not_native_terminal(rig,ports,monkeypatch):
    rig.settings=replace(rig.settings,runtime_mode='exhibition')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',SyncedReader)
    monkeypatch.setattr(SyncedReader,'down',True)
    monkeypatch.setattr(SyncedReader,'verified',True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        await eventually(owner.physical_hardware_ready)
        physical_edge(owner,'SpaceReleased');await wait_physical(owner)
        app=owner.application;sid=owner.active_session_id
        a=owner.usb_recovery_guard_snapshot();assert a['known'] and a['active_visit']
        result=await app.receive_async(Event('SpeechReceived',sid,1,time.time(),'fixture',{},'urgent-fixture'),'Мне трудно дышать')
        assert owner.operator.snapshot()['alert']['kind']=='urgent_safety'
        b=owner.usb_recovery_guard_snapshot();assert b['urgent'] and b['active_visit'] and b['known']
        assert b['session_generation']==a['session_generation']
        tracker=app._recovery_visit_generation
        before=(tracker.generation,tracker.owner,tracker.pending,tracker.terminal,tracker.fenced)
        for _ in range(3):assert owner.usb_recovery_guard_snapshot()['session_generation']==a['session_generation']
        assert before==(tracker.generation,tracker.owner,tracker.pending,tracker.terminal,tracker.fenced)
        # Authenticated operator panel may end the canonical UI, but cannot
        # supply an owned physical down receipt or settle protection.
        await owner.inject('handset',{'state':'down'})
        c=owner.usb_recovery_guard_snapshot()
        assert not c['known'] and c['active_visit'] and c['session_generation']==a['session_generation']
        assert tracker.terminal is None and not owner.input_adapter.down


@pytest.mark.asyncio
async def test_real_quiet_onhook_chooser_expiry_closes_same_generation(tmp_path):
    from test_pickup_owner_page_two import phone
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        sid=h.stand.active_session_id
        tracker=h.app._recovery_visit_generation
        def read():return tracker.readback(h.app.canonical_runtime.sessions)
        first=read();assert first==(1,True) and h.state.interaction_open and h.state.handset=='down'
        await tap(1);assert read()==first
        owner=h.app._engagement_owners[sid]
        clock=h.harness.clock
        clock.advance(owner['deadline']-clock.now())
        result=await h.app.expire_engagement_sessions()
        assert [x['reason'] for x in result]==['interaction_idle']
        assert h.state.mode=='idle' and not h.state.interaction_open
        assert read()==first and tracker.terminal is not None
        await tap(6,5.2)
        assert h.state.mode=='menu_ready' and read()==(2,True)
