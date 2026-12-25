"""Authenticated local retirement evidence, actual synthetic USB and native PTY."""
import asyncio
import fcntl

import httpx
import pytest

from app.foundation import stand
from app.foundation.canonical_contract import CanonicalState
from test_clinical_light_start import physical, eventually
from test_clinical_usb import rig, ports
from test_clinical_missing_hangup import SyncedReader


@pytest.mark.asyncio
async def test_exact_native_local_retirement_guard_requires_all_real_old_owners(rig,ports,monkeypatch):
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",SyncedReader)
    monkeypatch.setattr(SyncedReader,"down",True)
    monkeypatch.setattr(SyncedReader,"verified",True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        await eventually(owner.physical_hardware_ready)
        path="/stand/usb-recovery-guard"
        tr=httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=tr,base_url="http://127.0.0.1",
                      headers={"x-stand-token":owner.settings.stand_access_token}) as client:
            response=await client.get(path);assert response.status_code==200
            assert response.headers["cache-control"]=="no-store"
            a=response.json()
            assert a["known"] and not a["active_visit"] and not a["cleanup_complete"]
            assert not a["hid_released"] and not a["lighting_released"] and not a["audio_released"]
            # Exact all-three role disappearance, no real USB or host action.
            for role in ("hid","audio","lighting"):
                parent=rig.parents[role];(parent/"idProduct").rename(parent/"gone")
            # Pending native cleanup can take one or more lifecycle passes.
            for _ in range(6):
                await owner._clinical_hardware_once()
                if all(owner._clinical_host_role_released(role) for role in ("hid","audio","lighting")):
                    break
                await asyncio.sleep(.05)
            assert all(owner._clinical_host_role_released(role) for role in ("hid","audio","lighting"))
            # Make any accidental native ioctl by the permission projection fail.
            with monkeypatch.context() as mp:
                mp.setattr(fcntl,"ioctl",lambda *a,**k:pytest.fail("recovery receipt performed native ioctl"))
                b=(await client.get(path)).json()
            assert b["known"] and not b["active_visit"] and not b["urgent"] and not b["alerts"]
            assert b["cleanup_complete"] and b["physical_admission_closed"]
            assert b["hid_released"] and b["lighting_released"] and b["audio_released"]
            assert b["pending_writes"]==0 and b["in_flight"] is False
            assert b["firmware_acknowledged"] is False
            assert b["sampled_mono_us"]>a["sampled_mono_us"]
            # A pending real owner is never reported as a completed release.
            with monkeypatch.context() as mp:
                pending=asyncio.get_running_loop().create_future()
                mp.setattr(owner,"_clinical_cleanup_task",pending)
                c=(await client.get(path)).json()
                assert c["known"] and not c["cleanup_complete"]
                pending.cancel()
            # Canonical active visit can be true even with physical onhook.
            runtime=owner.application.canonical_runtime
            sid=owner.active_session_id
            previous=runtime.sessions.get(sid)
            runtime.sessions[sid]=CanonicalState(sid,mode="safety_stop",handset="down",interaction_route="panel")
            try:
                c=(await client.get(path)).json()
                assert c["active_visit"] is True
                runtime.sessions[sid].safety_severity="urgent"
                c=(await client.get(path)).json()
                assert c["urgent"] is True
            finally:
                if previous is None:runtime.sessions.pop(sid,None)
                else:runtime.sessions[sid]=previous
            # Actual manual manager direct state; no cleanup side effect.
            manager=owner._manual_control_owner
            with monkeypatch.context() as mp:
                mp.setattr(manager,"busy",True)
                c=(await client.get(path)).json()
                assert c["manual"] is True
            denied=await client.get(path,headers={"x-stand-token":"wrong"})
            assert denied.status_code==401
        async with httpx.AsyncClient(transport=tr,base_url="http://127.0.0.1") as guest:
            assert (await guest.get(path)).status_code==401
