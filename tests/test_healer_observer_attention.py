from types import SimpleNamespace as N
import copy
import json
import pytest
from app.foundation.recovery_observer import host_attention
from app.foundation.desk_telemetry import projection, realtime_projection
from scripts.stand_desk import HardwareOrder, History, view, paint
from scripts.desk_terminal import Grid, _device
from test_server_desk import stand


def valid():
    return {"hid":{"reason":"host_attached_guest_missing","consecutive":4,"required":True,"age_s":17.25,"hardware_id":"PRIVATE_DEVICE"},
            "rfid":{"reason":"unshared_role","consecutive":3,"required":False,"age_s":10.}}


def test_real_host_contract_allowlist_and_guest_readiness_separation():
    a=valid();s=stand();s._usb_host=N(snapshot=lambda:{"state":"retry","attempt":4,"retry_in_s":18,"roles":{"hid":"attached","rfid":"not_shared"},"attention":a})
    # The actual guest HID endpoint is unavailable despite Windows attach.
    s._usb.status["hid"]="missing_or_unapproved"
    for p in (projection,realtime_projection):
        d=p(s);attention=d['usb_host_recovery']['attention']
        assert attention==host_attention(a) and d['handset'] is None and d['hid']['pressed'] is None
        assert attention['hid']['required'] is True and attention['rfid']['required'] is False
        assert d['usb_host_recovery']['roles']['hid']=='attached' and d['usb']['hid']['bound'] is False
        assert 'PRIVATE' not in json.dumps(d)
        h=History();h.update(d,None,10);detail=paint(view(h,1,120,54,now=10),False)
        assert 'ATTENTION HID' in detail and 'host attached / guest missing' in detail and 'RFID  non-core attach role' in detail
        g=Grid(84,20);_device(g,0,0,84,20,d);assert 'ATTN 2 roles' in str(g.lines()[0][1])
    a.clear();assert projection(s)['usb_host_recovery']['attention']=={}


@pytest.mark.parametrize('bad',[None,True,{},'PRIVATE_TEXT',[],{'hid':{'reason':'PRIVATE','consecutive':30,'required':True,'age_s':2}}, {'rfid':{'reason':'unshared_role','consecutive':3,'required':True,'age_s':0}}, {'hid':{'reason':'approved_role_unrecovered','consecutive':2,'required':True,'age_s':0}}, {'hid':{'reason':'approved_role_unrecovered','consecutive':3,'required':True,'age_s':float('inf')}}])
def test_bad_attention_denied_never_exposes_untrusted_details(bad):
    assert host_attention(bad)=={}


def test_old_archive_never_reasserts_attention_as_current_after_fast_lane():
    old={'sampled_unix':100.,'usb':{},'usb_host_recovery':{'state':'retry','attention':host_attention(valid())},'pipeline':{'trace':'last'}}
    new={**old,'sampled_unix':101.,'usb_host_recovery':{'state':'idle','attention':{}}}
    order=HardwareOrder();assert order.select(old,1.,mono=1.,wall=100.) is old
    assert order.select(new,2.,mono=2.,wall=101.) is new
    d=order.select(old,1.,mono=2.1,wall=101.1)
    assert d['hardwareAwaiting'] and d['usb_host_recovery']=={} and d['pipeline']==old['pipeline'] and old['usb_host_recovery']['attention']
