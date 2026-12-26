import copy,time
from scripts.stand_desk import History,view,paint,HardwareOrder
from scripts.desk_terminal import age_current_observations,hid_levels,raw_transport_readout,raw_transport_view
from test_desk_terminal_overview import data
def fixture(state,*,armed=False,irq=False,owner=True,report=0,semantic=0,age=None):
    v=data();v['boot']='ready' if state=='admitted_raw_owner' else 'degraded'
    for role in v['usb'].values():role.update(fresh=True,age_s=.02)
    v['hid']['raw_transport']={'state':state,'owner_current':owner,'control_onhook_verified':True,'interrupt_verified':irq,'standby_armed':armed,'report_count':report,'semantic_event_count':semantic,'last_report_age_s':age}
    return v
def render(v,age=.03):
    h=History();h.update(v,None,100.);h.source_age_at=age;h.source_age_mono=100.
    return h,paint(view(h,4,120,30,now=100.),False)
def test_control_baseline_armed_are_not_interrupt_or_current_controls():
    control=fixture('control_onhook_waiting_raw_interrupt')
    h,f=render(control);assert 'RAW CTRL IRQ wait' in f and 'RAW ARMED' not in f
    assert 'KEY 6 (obs)' not in f and 'HOOK —' in f and 'rpt 0 sem 0' in f
    armed=fixture('control_onhook_waiting_raw_interrupt',armed=True)
    h,f=render(armed);assert 'RAW ARMED IRQ wait' in f and 'Boot degraded' in f
    assert 'KEY 6 (obs)' not in f and 'HOOK —' in f and 'rpt 0 sem 0' in f
    assert all(len(line)<=120 for line in f.splitlines()) and len(f.splitlines())==29
    assert armed['hid']['pressed']==[6] # source left intact, never faked release
def test_actual_interrupt_idle_age_not_fault_but_owner_sample_expiry_is_unknown():
    v=fixture('admitted_raw_owner',irq=True,report=3,semantic=2,age=7.4);orig=copy.deepcopy(v)
    h,f=render(v);assert 'RAW IRQ verified' in f and 'KEY 6 (obs)' in f and 'rpt 3 sem 2 7.4s' in f
    stale=paint(view(h,4,120,30,now=100.4),False)
    assert 'RAW sample stale' in stale and 'KEY 6 (obs)' not in stale and 'HOOK —' in stale
    assert v==orig
    old=h.current(100.4);assert old['hid']['raw_transport']['owner_current'] is None
    h.source_age_at=None
    f=paint(view(h,4,120,30,now=100.1),False)
    assert 'RAW sample stale' in f and 'KEY 6 (obs)' not in f
def test_actual_raw_first_lift_pending_and_fenced_unknown_never_admit():
    pending=fixture('actual_first_lift',armed=True,irq=True,report=1,semantic=0,age=.03)
    h,f=render(pending);assert 'RAW lift rpt pending' in f and 'KEY 6 (obs)' not in f
    bad=fixture('fenced',owner=False,report=3,semantic=2,age=8.1)
    h,f=render(bad);assert 'RAW fenced' in f and 'KEY 6 (obs)' not in f
    bad['hid']['raw_transport']['state']='INVALID';h,f=render(bad)
    assert 'RAW owner unverified' in f and 'INVALID' not in f
def test_archive_reorder_masks_raw_owner_and_flags_only_historical_counts():
    d=fixture('admitted_raw_owner',irq=True,report=3,semantic=2,age=3.)
    order=HardwareOrder();x={**d,'sampled_unix':100.};assert order.select(x,10.,mono=10.,wall=100.) is x
    old=order.select({**d,'sampled_unix':99.9},10.1,mono=10.1,wall=100.1)
    y=old['hid']['raw_transport'];assert old['handset'] is None and old['hid']['pressed'] is None and y['stale'] and y['owner_current'] is None and y['interrupt_verified'] is None
    assert y['report_count']==3 and y['semantic_event_count']==2
