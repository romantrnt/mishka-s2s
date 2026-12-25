"""Combined real HostAttachRecovery producer → passive telemetry/UI consumer.
Only a synthetic host-query replacement is invoked; no USB/PNP/stand access.
"""
from types import SimpleNamespace as N
import json
import pytest
from app.foundation import runtime_env
from app.foundation.usb_host_recovery import HostAttachRecovery
from app.foundation.desk_telemetry import projection, realtime_projection
from scripts.stand_desk import History, view, paint
from test_server_desk import stand


@pytest.mark.asyncio
async def test_real_host_dispatcher_repeated_attach_attention_and_actual_clear(monkeypatch):
    now=[0.];host=HostAttachRecovery(lambda:now[0]);calls=[]
    fake_id='SYNTHETIC_PRIVATE_ID'
    usb=N(roles={'audio':fake_id},approved={fake_id},status={'audio':'missing_or_unapproved'},bound={})
    monkeypatch.setenv('WSL_DISTRO_NAME','synthetic-only')
    monkeypatch.setattr(runtime_env,'attach_wsl_usb',lambda **kw:(calls.append(kw) or {'already_attached':[fake_id]}))
    s=stand();s._usb=usb;s._usb_host=host
    for n,t in enumerate((0,5,15),1):
        now[0]=t;host.observe(usb,['audio']);await host.task
        snapshot=host.snapshot();d=projection(s)
        assert 'SYNTHETIC_PRIVATE_ID' not in json.dumps(d)
        assert d['usb_host_recovery']['roles']['audio']=='already_attached'
        assert d['usb']['audio']['bound'] is False
        assert not d['usb_host_recovery']['attention'] if n<3 else d['usb_host_recovery']['attention']==snapshot['attention']
    assert len(calls)==3
    d=realtime_projection(s);expected={'reason':'host_attached_guest_missing','required':True,'consecutive':3,'age_s':15}
    assert d['usb_host_recovery']['attention']['audio']==expected
    h=History();h.update(d,None,10);detail=paint(view(h,1,120,54,now=10),False)
    assert 'ATTENTION AUDIO' in detail and 'host attached / guest missing' in detail
    usb.status['audio']='present';host.observe(usb,[])
    assert 'attention' not in host.snapshot()
    clean=projection(s);assert clean['usb_host_recovery']['attention']=={}
    assert clean['usb_host_recovery']['state']=='idle' and len(calls)==3
    h.update(clean,None,11);assert 'ATTENTION AUDIO' not in paint(view(h,1,120,54,now=11),False)
