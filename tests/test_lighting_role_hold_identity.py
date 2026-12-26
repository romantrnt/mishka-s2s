"""One real failure incident survives bounded unreserved hold renewal; inert."""
from dataclasses import replace
from pathlib import Path
from app.foundation.clinical_usb import Endpoint
from app.foundation.lighting_role_recovery import LightingRoleRecovery

FAULT={'backend':'serial','fault_latched':True,'initial_dark_pending':True,'written_batches':0,
       'first_failure':{'stage':'output_batch_write','cause_type':'TimeoutError'},
       'dark_recovery_attempts':1,'dark_recovery':{'status':'failed','completed_at_monotonic':9.},
       'pending_batches':0,'in_flight':False}
def prepare(tmp_path):
    now=[10.];q=LightingRoleRecovery(True,path=tmp_path/'reservation',clock=lambda:now[0])
    c=Endpoint(Path('/synthetic/a'),('1','2',3),Path('/synthetic/tty'))
    for i in range(1,4):
        owner=object()
        assert q.note_failure(c,owner,i,FAULT) is (i==3)
    assert q.hold_released(c)
    return now,q,c,owner

def test_same_retired_owner_renews_bounded_hold_not_incident(tmp_path):
    now,q,c,owner=prepare(tmp_path)
    identity=q.identity()
    for _ in range(3):
        now[0]+=30.001
        assert not q.blocked(c) and q.phase=='idle'
        assert q.incident is None and not q.reserve({**identity,"reservation_id":"a"*32})
        assert q.note_failure(c,owner,3,FAULT) and q.failures==3
        assert q.hold_released(c) and q.identity()==identity
        assert q.until-now[0]==30 and q.reservation is None
        assert not q.path.exists()  # no native authority or durable reservation minted
    assert q.reserve({**identity,"reservation_id":"a"*32})
    now[0]+=300.
    assert q.blocked(c) and q.phase=='held_reserved'  # never renew/clear a durable reservation

def test_new_owner_or_actual_incarnation_absence_not_same_incident(tmp_path):
    now,q,c,old=prepare(tmp_path);identity=q.identity()
    now[0]+=31;assert not q.blocked(c)
    newer=object()
    assert q.note_failure(c,newer,4,FAULT) and q.hold_released(c)
    assert q.incident!=identity["incident_id"] and q.generation==4 and q.failures==4
    second=q.identity()
    now[0]+=61;assert not q.blocked(actual_absent=True)
    # Even exact same cached candidate after a real absence is not a
    # continuation of the old retired identity.
    assert q.note_failure(c,newer,4,FAULT) and q.hold_released(c)
    assert q.incident!=second["incident_id"]
    other=replace(c,generation=('1','3',4))
    assert not q.blocked(other)
    for i in range(3):q.note_failure(other,object(),5+i,FAULT)
    assert q.hold_released(other)
    assert q.identity()['incarnation_sha256']!=second['incarnation_sha256']
