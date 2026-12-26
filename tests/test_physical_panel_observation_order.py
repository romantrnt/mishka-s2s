"""Local synthetic physical projection. No hardware/device query or ownership mutation."""
import copy
import threading
import time
import pytest
from app.foundation.simulator import SimulatorAcceptanceHarness
from app.foundation.stand import HardwareIntegrationStand
from test_manual_operator_control import make


def observations(*,space=True,light='ready',age=.01):
    writer={'ready':True,'output_ready':light=='ready','initial_dark_pending':light=='checking',
            'owner_fault_latched':light=='fault','generation_failed':light=='fault'}
    return {'hardware':{'input':{'status':'active','ready':True,'reader_alive':True,'physical_ready':True,
                     'input_desynchronized':False,'pressed_buttons':[57] if space else [],
                     'last_read_attempt_monotonic':time.monotonic()-age},'lighting':writer}}


@pytest.mark.asyncio
async def test_real_panel_capture_order_for_physical_and_redacted_observation():
    h=SimulatorAcceptanceHarness();stand=h.stand;original=stand.snapshot;old_mode=stand.hardware_mode
    snap=original();snap['session']['handset_up']=True  # canonical not hardware
    frames=[]
    async def publish(frame):frames.append(frame['state'])
    stand.hub.clients.add(object());stand.hub.publish=publish
    try:
        # Physical-shaped snapshot on already-created local simulator stand;
        # no native reader is opened. Reuse real panel capture and publisher.
        stand.hardware_mode='physical';stand.snapshot=lambda:copy.deepcopy({**snap,**observations(space=True)})
        first=stand.panel_snapshot();await stand._publish_lighting_effect_frame({});await stand._publish_lighting_effect_frame({});last=stand.panel_snapshot()
        rows=[first,*frames,last];orders=[x['panel_order'] for x in rows]
        assert len(rows)==4 and all('simulator' not in x for x in rows)
        assert all(x['instance_id']==orders[0]['instance_id'] for x in orders)
        assert [x['revision'] for x in orders]==list(range(orders[0]['revision'],orders[0]['revision']+4))
        assert first['session']['handset_up'] is True and first['physical_observation']=={'hook':'down','hook_status':'observed','lighting_status':'commanded'}
        stand.snapshot=lambda:copy.deepcopy({**snap,**observations(space=False,light='fault')})
        fail=stand.panel_snapshot();assert fail['physical_observation']=={'hook':'up','hook_status':'observed','lighting_status':'write_fault'}
        assert fail['physical_lighting']==snap['physical_lighting']  # targets retained as separate diagnostics
        stand.snapshot=lambda:copy.deepcopy({**snap,**observations(light='checking',age=2.)})
        stale=stand.panel_snapshot();assert stale['physical_observation']=={'hook':'unknown','hook_status':'reader_stale','lighting_status':'checking'}
    finally:
        stand.snapshot=original;stand.hardware_mode=old_mode;stand.hub.clients.clear();await stand.aclose()


def test_projection_never_promotes_cached_or_unqualified_hid_or_writer():
    p=HardwareIntegrationStand._panel_physical_observation
    raw=observations()
    for key,value in (('reader_alive',False),('physical_ready',False),('status','reader_exception'),('input_desynchronized',True),('last_read_attempt_monotonic',time.monotonic()+2),('pressed_buttons',None)):
        mutated=copy.deepcopy(raw);mutated['hardware']['input'][key]=value
        assert p(mutated)['hook']=='unknown'
    for key,value in (('ready',False),('output_ready',False),('generation_failed',True),('owner_fault_latched',True),('initial_dark_pending',True)):
        mutated=copy.deepcopy(raw);mutated['hardware']['lighting'][key]=value
        assert p(mutated)['lighting_status']!='commanded'
    assert p({})=={'hook':'unknown','hook_status':'unavailable','lighting_status':'unavailable'}


def test_manual_snapshot_stamps_capture_floor_before_existing_readiness_not_after():
    owner,_,out,_=make();s=owner.stand;s._panel_snapshot_lock=threading.Lock();s._panel_instance_id='a'*16;s._panel_snapshot_revision=8
    def ready():
        # A concurrent newer panel capture could happen during the slow
        # existing hardware check; no panel acquisition lock is held here.
        assert s._panel_snapshot_lock.acquire(blocking=False)
        try:s._panel_snapshot_revision=9
        finally:s._panel_snapshot_lock.release()
        return True
    s.physical_hardware_ready=ready;result=owner.snapshot()
    assert result['panel_order']=={'instance_id':'a'*16,'revision':8}
    assert result['writable'] and len(result['channels'])==18 and not out.commands
