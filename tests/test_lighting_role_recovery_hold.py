"""Actual isolated PTY failure/replacement, durable local reservation; no native action."""
from dataclasses import replace
import json
import os
import time
import httpx
import pytest
from app.foundation import stand,lighting_role_recovery as role,runtime_env
from test_bench_restart_admission import BootReader
from test_clinical_light_start import physical,eventually
from test_clinical_usb import rig,ports

@pytest.mark.parametrize('digit_mode',['legacy','fill_color'])
@pytest.mark.asyncio
async def test_present_cdc_three_initial_timeouts_release_hold_reserve_and_normal_reattach(rig,ports,monkeypatch,tmp_path,digit_mode):
    rig.settings=replace(rig.settings,lighting_digit_mode=digit_mode)
    marker=tmp_path/'reservation.json'
    monkeypatch.setattr(role,'marker_path',lambda:marker)
    monkeypatch.setenv('MISHKA_BENCH_RESTART_ADMISSION_REQUIRED','1')
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',BootReader)
    monkeypatch.setattr(BootReader,'down',True);monkeypatch.setattr(BootReader,'verified',True)
    monkeypatch.setattr(BootReader,'wait',None)
    writes=[];fail=True;real_write=os.write
    def write(fd,data):
        wire=bytes(data)
        if wire.endswith(b',0,0\n'):
            writes.append(wire)
            if fail:raise TimeoutError('synthetic present CDC first frame failed')
        return real_write(fd,data)
    async with physical(rig,monkeypatch,late=True) as (api,owner,tty):
        monkeypatch.setattr(os,'write',write)
        for i in range(9):
            await owner._clinical_hardware_once()
            if owner._lighting_role_recovery.phase=='retired_wait_host_detach':break
            await eventually(lambda:role.terminal_settled(owner.lighting_output.diagnostics()) and not owner.lighting_output._draining)
        else:pytest.fail('present CDC never retired')
        assert owner._lighting_role_recovery.failures==3
        assert owner._clinical_host_role_released('lighting') and owner.lighting_serial is None
        assert owner.lighting_output.diagnostics()['closed']
        assert not api.state.lifecycle.admits_users()
        before=len(writes)
        # Exactly one failed initial and one terminal retry per native owner;
        # no repeated third close-time dark on this already failed owner.
        assert before==6
        for _ in range(4):await owner._clinical_hardware_once()
        assert len(writes)==before and owner._clinical_host_role_released('lighting')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://test',headers={'x-stand-token':rig.settings.stand_access_token}) as client:
            url='/stand/lighting-recovery-guard'
            response=await client.get(url);assert response.status_code==200
            evidence=response.json()
            assert evidence['phase']=='retired_wait_host_detach' and evidence['same_guest_incarnation']
            assert evidence['known_unprotected'] and evidence['lighting_role_present']
            assert evidence['bench_admission_closed'] and evidence['lighting_released']
            assert evidence['pending_writes']==0 and evidence['in_flight'] is False
            assert evidence['failed_fresh_dark_count']==3 and evidence['firmware_acknowledged'] is False
            body={k:evidence[k] for k in ('schema','incident_id','incarnation_sha256','failure_generation')};body['reservation_id']='a'*32
            wrong={**body,'incarnation_sha256':'b'*64}
            assert (await client.post(url+'/reserve',json=wrong)).status_code==409
            manager=owner._manual_control_owner;manager.busy=True
            assert (await client.post(url+'/reserve',json=body)).status_code==409
            manager.busy=False
            reserve=await client.post(url+'/reserve',json=body)
            assert reserve.status_code==200,reserve.text
            assert reserve.json()['phase']=='held_reserved' and marker.exists()
            assert (await client.post(url+'/reserve',json=body)).status_code==409
            after_restart=role.LightingRoleRecovery(True,path=marker)
            assert after_restart.blocked() and after_restart.phase=='held_reserved'
            # Actual synthetic native disappearance cannot bypass reserved hold.
            parent=rig.parents['lighting'];(parent/'idProduct').rename(parent/'gone')
            seen=[]; original=owner._usb_host.observe
            def observe(usb,missing):seen.append(tuple(missing));return original(usb,missing)
            monkeypatch.setattr(owner._usb_host,'observe',observe)
            await owner._clinical_hardware_once()
            assert all('lighting' not in selected for selected in seen)
            assert len(writes)==before and marker.exists()
            # Boot attach helper must likewise skip the lighting id (no shell).
            monkeypatch.setenv('WSL_DISTRO_NAME','synthetic')
            assert runtime_env.attach_wsl_usb(best_effort=True,only_ids=(rig.usb.roles['lighting'],))['error']=='lighting_role_host_reserved'
            monkeypatch.delenv('WSL_DISTRO_NAME',raising=False)
            assert (await client.post(url+'/complete',json={**body,'outcome':'unknown'})).status_code==409
            complete=await client.post(url+'/complete',json={**body,'outcome':'detached_verified'})
            assert complete.status_code==200,complete.text
            assert complete.json()['phase']=='waiting_reattach'
            assert (await client.post(url+'/complete',json={**body,'outcome':'detached_verified'})).status_code==409
            assert role.LightingRoleRecovery(True,path=marker).phase=='waiting_reattach'
            seen.clear();await owner._clinical_hardware_once()
            assert not marker.exists() and any('lighting' in x for x in seen)
            assert len(writes)==before
            # Genuine later new device identity and successful actual dark.
            fail=False
            (parent/'devnum').write_text('99');(parent/'gone').rename(parent/'idProduct')
            await owner._clinical_hardware_once()
            if not api.state.lifecycle.admits_users():await owner._clinical_hardware_once()
            assert api.state.lifecycle.admits_users()
            assert owner._lighting_role_recovery.failures==0
            assert owner._bench_admission_status()['dark_host_written']
        fail=False

@pytest.mark.asyncio
async def test_corrupt_durable_marker_fails_closed_even_after_process_replacement(tmp_path,monkeypatch):
    p=tmp_path/'reservation.json';p.write_text('broken');p.chmod(0o600)
    monkeypatch.setattr(role,'marker_path',lambda:p)
    recovery=role.LightingRoleRecovery(False,path=p)
    assert recovery.blocked() and recovery.phase=='reservation_unverified' and role.marker_present()
    monkeypatch.setenv('WSL_DISTRO_NAME','synthetic');monkeypatch.setenv('MISHKA_USB_IDS','0000:0004')
    assert runtime_env.attach_wsl_usb(best_effort=True)['error']=='lighting_role_reservation_unverified'

def test_exact_distinct_first_timeout_count_and_bounded_unreserved_hold(tmp_path):
    from app.foundation.clinical_usb import Endpoint
    from pathlib import Path
    now=[10.0]; q=role.LightingRoleRecovery(True,path=tmp_path/'reservation',clock=lambda:now[0])
    a=Endpoint(Path('/synthetic/a'),('1','2',3),Path('/synthetic/ttyA'))
    b=replace(a,generation=('1','3',4))
    fault={'backend':'serial','fault_latched':True,'initial_dark_pending':True,'written_batches':0,
            'first_failure':{'stage':'output_batch_write','cause_type':'TimeoutError'},
            'dark_recovery_attempts':1,'dark_recovery':{'status':'failed','completed_at_monotonic':9.},
            'pending_batches':0,'in_flight':False}
    o1,o2,o3=object(),object(),object()
    for _ in range(5):assert not q.note_failure(a,o1,1,fault)
    assert q.failures==1
    assert not q.note_failure(a,o2,2,{**fault,'written_batches':1})
    assert not q.note_failure(a,o2,2,{**fault,'first_failure':{'stage':'serial_read','cause_type':'TimeoutError'}})
    assert not q.note_failure(a,o2,2,{**fault,'first_failure':{'stage':'output_batch_write','cause_type':'OSError'}})
    assert not q.note_failure(a,o2,2,{**fault,'in_flight':True})
    assert not q.note_failure(b,o2,2,fault) and q.failures==1
    assert not q.note_failure(b,o1,3,fault) and q.failures==2
    assert q.note_failure(b,o3,4,fault) and q.hold_released(b)
    assert q.blocked(b) and q.until-now[0]==30
    now[0]+=30;assert not q.blocked(b)
    assert q.note_failure(b,object(),5,fault) and q.hold_released(b)
    assert q.until-now[0]==60
    # Changed actual incarnation before any host reservation allows local recovery.
    assert not q.blocked(a)

def test_changed_profile_cannot_use_an_old_durable_reserved_lighting_marker(tmp_path,monkeypatch):
    from app.foundation.clinical_usb import Endpoint
    from pathlib import Path
    p=tmp_path/'reservation.json'; monkeypatch.setattr(role,'marker_path',lambda:p)
    r=role.LightingRoleRecovery(True,path=p); c=Endpoint(Path('/synthetic'),('1','2',3),Path('/synthetic/tty'))
    r.candidate=c;r.failures=3;r.generation=9;assert r.hold_released(c)
    body={**r.identity(),'reservation_id':'a'*32};assert r.reserve(body)
    monkeypatch.setenv('MISHKA_CLINICAL_LIGHTING_ID','0000:0008')
    reboot=role.LightingRoleRecovery(True,path=p)
    assert reboot.phase=='reservation_unverified' and reboot.blocked()
    monkeypatch.setenv('WSL_DISTRO_NAME','synthetic');monkeypatch.setenv('MISHKA_USB_IDS','0000:0004,0000:0008')
    assert runtime_env.attach_wsl_usb(best_effort=True)['error']=='lighting_role_reservation_unverified'
