import json,time
import app.foundation.desk_telemetry as candidate
from test_desk_observer_age_projection import observer_fixture

def raw(state,*,armed=False,irq=False,owner=True,report=0,semantic=0,age=None):
    return {'state':state,'owner_current':owner,'control_onhook_verified':True,'interrupt_verified':irq,'standby_armed':armed,'report_count':report,'semantic_event_count':semantic,'last_report_age_s':age,'PRIVATE_BAIT':'raw bytes not allowed'}
def source(v):
    s=observer_fixture(False);f=s._input_diagnostics
    s._input_diagnostics=lambda:{**f(),'raw_transport':v}
    return s
def test_legacy_producer_unchanged_both_lanes():
    s=observer_fixture(False);now=time.monotonic();wall=time.time()
    for name in ('projection','realtime_projection'):
        assert 'raw_transport' not in getattr(candidate,name)(s,now=now,wall=wall)['hid']
def test_control_baseline_or_pending_lift_not_observed_raw_semantics():
    for name in ('projection','realtime_projection'):
        for x in (raw('control_onhook_waiting_raw_interrupt'),raw('control_onhook_waiting_raw_interrupt',armed=True),raw('actual_first_lift',armed=True,irq=True,report=1,age=.03)):
            s=source(x);d=getattr(candidate,name)(s)
            assert d['handset'] is None and d['hid']['pressed'] is None and d['hid']['level_status']=='unavailable'
            t=d['hid']['raw_transport'];assert t['standby_armed']==x['standby_armed'] and t['interrupt_verified']==x['interrupt_verified']
            assert 'PRIVATE_BAIT' not in json.dumps(d) and set(t)==set(x)-{'PRIVATE_BAIT'}
def test_actual_admitted_and_fault_or_invalid_remain_distinct():
    for name in ('projection','realtime_projection'):
        x=raw('admitted_raw_owner',irq=True,report=3,semantic=2,age=7.4)
        s=source(x);d=getattr(candidate,name)(s);assert d['hid']['pressed']==[1,2] and d['handset']=='up'
        v=raw('fenced',owner=False,report=3,semantic=2,age=8.)
        d=getattr(candidate,name)(source(v));assert d['hid']['level_status']=='fault_cached' and d['hid']['pressed'] is None and d['handset'] is None
        bad=raw('INVALID',irq=True,report=0,age=10**1000)
        d=getattr(candidate,name)(source(bad));assert d['hid']['pressed'] is None and d['hid']['raw_transport']['interrupt_verified'] is None and d['hid']['raw_transport']['last_report_age_s'] is None
