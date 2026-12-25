"""Regression for clean shutdown after prior exact retired lighting owner.
"""
import pytest
from app.foundation import stand
from test_clinical_light_start import physical,eventually
from test_clinical_usb import rig,ports
from test_clinical_missing_hangup import SyncedReader

@pytest.mark.asyncio
async def test_idle_absent_roles_after_runtime_retired_light_can_close_cleanly(rig,ports,monkeypatch):
    monkeypatch.setattr(stand,'KeyboardHIDInputAdapter',SyncedReader)
    monkeypatch.setattr(SyncedReader,'down',True);monkeypatch.setattr(SyncedReader,'verified',True)
    async with physical(rig,monkeypatch,late=False,monitor=False) as (api,owner,tty):
        await eventually(api.state.lifecycle.admits_users)
        old_light=owner.lighting_output
        for role in ('hid','lighting','audio'):
            p=rig.parents[role];(p/'idProduct').rename(p/'absent')
        await owner._clinical_hardware_once()
        assert not api.state.lifecycle.admits_users()
        assert old_light.diagnostics()['closed'] and not old_light.diagnostics()['in_flight']
        assert all(owner._clinical_host_role_released(r) for r in ('hid','lighting','audio'))
        # Never restore missing roles to force a successful shutdown. All
        # old owners already retired; the normal lifespan exit must be safe.
