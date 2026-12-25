"""Synthetic exact native and guardian inputs; actual pure transaction + private IO."""
from dataclasses import replace
import json,copy,hashlib,pytest
from deploy.clinical import usbip_claim_quarantine as c,native_quarantine_contract as q,upstream_pnp_actuator as u
from test_upstream_pnp_actuator import e,pre,restored,KEY

EPOCH='a'*32;OWNER='b'*64;FENCE='c'*64;NEW='d'*64;WALL=1_900_000_000_000
NOW=[1000,WALL+1000]
BASELINE_SHA=['0'*64]
def native_clock():return tuple(NOW)
V=c.ReadbackVerifiers(lambda a,s:True,lambda a,p:True,native_clock)

def G(n):return f'00000000-0000-0000-0000-{n:012x}'

def enrollment(e,scope='exact_role_ingress'):
 return c.Enrollment(e,'1'*64,'2'*64,'3'*64,'4'*64,scope,q.MANDATORY_ROUTE_TESTS,hashlib.sha256(KEY).hexdigest(),True)

def S(en,seq,t,kind='absent',*,left=None,new=None,foreign=True,policy_unknown=0,allows=0,epoch=EPOCH,owner=None,gen=None,healthy=False,hid_claim=False):
 NOW[:]=[t,WALL+t]
 specs=en.role_specs();roles=[];shares=[];new=set(new or ());left=set(c.CHAIN if left is None else left)
 for i,role in enumerate(c.CHAIN,1):
  ins,loc=specs[role];bus=f'1-{i}'
  if kind=='absent':
   roles.append(c.CurrentRole(role,ins,loc,'absent',True,None,None,0,None))
   if role in left:shares.append(c.ShareRow(G(i+10) if role in new else G(i),ins,None,'enrolled',False,None,0,False))
  elif kind=='healthy':
   g=G(i+10) if role in new else G(i);roles.append(c.CurrentRole(role,ins,loc,'stub',True,bus,g,1,False));shares.append(c.ShareRow(g,ins,loc,'enrolled',False,bus,1,False))
  else:
   g=G(i+10) if role in new else None;claimed=1 if role=='hid' and hid_claim else 0
   roles.append(c.CurrentRole(role,ins,loc,'stub' if claimed else 'original',True,bus,g,claimed,False))
   if g:shares.append(c.ShareRow(g,ins,loc,'enrolled',False,bus,claimed,False))
 if foreign:
  # Historical same VID/PID intentionally NOT selected; verified distinct
  # instance IDs, exact original GUIDs left unchanged throughout.
  for i in range(20,30):shares.append(c.ShareRow(G(i),hashlib.sha256(f'foreign{i}'.encode()).hexdigest(),None,'foreign',True,None,0,False))
 native=u.Observation(t-10,t,pre(en.native) if kind=='absent' else restored(en.native)) if kind!='healthy' else None
 return c.Snapshot(epoch,seq,t,WALL+t,en.native.usbipd_executable_sha256,en.transport_fingerprint,True,True,policy_unknown,allows,'5'*64,True,tuple(roles),tuple(shares),owner,gen,healthy,native)

def P(en,s,op='clear_absent',nonce='1'*32,**bad):
 d=dict(operation=op,enrollment_fingerprint=en.fingerprint(),baseline_fingerprint=BASELINE_SHA[0],snapshot_fingerprint=c.snapshot_fingerprint(s),host_epoch=s.host_epoch,incident=1,generation=1,owner_key=OWNER,old_owner_generation=1,fence_fingerprint=FENCE,nonce=nonce,
   observed_seq=s.seq,issued_mono_ms=s.mono_ms,expires_mono_ms=s.mono_ms+5000,barrier_closed_since_ms=4000,durable_ack=True,actual_ingress_closed=True,attach_dispatch_exclusive=True,admission_closed=True,old_guest_egress_impossible=True,prior_protected_clear=True,current_protected=False,
   independent_output_inhibition=True,output_qualification_verified=True,old_guest_cleanup_complete=True,new_owner_key=NEW if op!='clear_absent' else None,new_owner_generation=2 if op!='clear_absent' else None,
   rebind_dark_permit=op!='clear_absent',staged_hid_only=op=='restore_remaining',staged_hid_onhook=op=='restore_remaining',staged_hid_probe_closed=op=='restore_remaining',staged_hid_mono_ms=s.mono_ms-100 if op=='restore_remaining' else None,full_handoff_verified=op=='close_handoff')
 if op=='close_handoff':d.update(actual_ingress_closed=False,admission_closed=False,independent_output_inhibition=False)
 return c.sign(c.FenceProof(**{**d,**bad}),KEY)

def base(en,foreign=True):
 a=S(en,1,1000,'healthy',owner=OWNER,gen=1,healthy=True,foreign=foreign);b=S(en,2,3000,'healthy',owner=OWNER,gen=1,healthy=True,foreign=foreign)
 st=c.capture_baseline(c.initial(en),a,b,en,V);assert c.valid_state(st,en);BASELINE_SHA[0]=c.sha(st['baseline']);return st

def start(en,foreign=True):
 st=base(en,foreign);obs=S(en,3,5000,foreign=foreign)
 st=c.begin(st,en,obs,P(en,obs),KEY,V);assert c.valid_state(st,en);return st

class Clock:
 def __init__(self):self.seq=3;self.t=5000
 def next(self,en,kind='absent',**kwargs):
  self.seq+=1;self.t+=2500;return S(en,self.seq,self.t,kind,**kwargs)


def clear_one(st,en,clock,role,remaining,*,foreign=True,journal=None):
 nonce=hashlib.sha256(('clear'+role).encode()).hexdigest()[:32]
 def save(old,new):
  assert c.valid_state(new,en)
  if journal:journal.persist(old,new)
  return new
 a=clock.next(en,left=remaining,foreign=foreign);old=st;st,r=c.reserve_next(st,en,a,P(en,a,nonce=nonce),KEY,V);save(old,st)
 assert r['role']==role and r['action']=='unbind_absent_guid' and r['guid']==st['baseline']['roles'][role]['guid'] and r['bus_id'] is None
 b=clock.next(en,left=remaining,foreign=foreign);old=st;st,x=c.final_preflight(st,r,en,b,P(en,b,nonce=nonce),KEY,V);save(old,st)
 rec=c.CommandReceipt(x['id'],True,b.mono_ms+1,b.mono_ms+100,0);old=st;st=c.finish(st,x,rec,en,lambda a,r:True);save(old,st);assert st['incident']['clear'][role]=='returned'
 remain=set(remaining)-{role};z=clock.next(en,left=remain,foreign=foreign);old=st;st=c.verify_action(st,en,z,P(en,z,nonce=nonce),KEY,V);save(old,st);assert st['incident']['clear'][role]=='verified'
 return st


def quarantine(en,journal=None,foreign=True):
 st=start(en,foreign);cl=Clock()
 if journal:journal.persist(journal.load(),st)
 remain=set(c.CHAIN)
 for r in c.CHAIN:st=clear_one(st,en,cl,r,remain,foreign=foreign,journal=journal);remain.remove(r)
 for _ in range(2):
  z=cl.next(en,left=(),foreign=foreign);old=st;st=c.verify_empty(st,en,z,P(en,z),KEY,V);assert c.valid_state(st,en)
  if journal:journal.persist(old,st)
 assert st['incident']['phase']=='quarantined';return st,cl


def restore_one(st,en,clock,role,new,current_hid_claim=False):
 op='restore_hid' if role=='hid' else 'restore_remaining';nonce=hashlib.sha256(('bind'+role).encode()).hexdigest()[:32]
 args=dict(new=new,hid_claim=current_hid_claim,owner=NEW if current_hid_claim else None,gen=2 if current_hid_claim else None)
 a=clock.next(en,'returned',**args);st,r=c.reserve_next(st,en,a,P(en,a,op,nonce=nonce),KEY,V);assert c.valid_state(st,en) and r['action']=='bind_original_nonforce' and r['role']==role and r['guid'] is None
 b=clock.next(en,'returned',**args);st,x=c.final_preflight(st,r,en,b,P(en,b,op,nonce=nonce),KEY,V);assert c.valid_state(st,en)
 st=c.finish(st,x,c.CommandReceipt(x['id'],True,b.mono_ms+1,b.mono_ms+100,0),en,lambda a,r:True);assert c.valid_state(st,en)
 args['new']=set(new)|{role};z=clock.next(en,'returned',**args);st=c.verify_action(st,en,z,P(en,z,op,nonce=nonce),KEY,V);assert c.valid_state(st,en) and st['incident']['restore'][role]=='verified';return st


def test_exact_full_quarantine_review_and_staged_nonforce_restore_no_admission(e):
 en=enrollment(e);st,cl=quarantine(en)
 assert len(st['incident']['removed'])==3 and c.status(st,en)['hardware_dark_attested'] is False
 z=cl.next(en,left=());old=st;st,a=c.guardian_review(st,en,z,P(en,z,independent_output_inhibition=False,output_qualification_verified=False),KEY,V)
 assert not a.evidence_qualified_for_guardian_review and not a.actuator_authorized and st!=old
 z=cl.next(en,left=());st,a=c.guardian_review(st,en,z,P(en,z),KEY,V);assert a.evidence_qualified_for_guardian_review and not a.actuator_authorized and not a.guest_admission_authorized
 # Replay same observation cannot make another proof.
 same,deny=c.guardian_review(st,en,z,P(en,z),KEY,V);assert same==st and not deny.evidence_qualified_for_guardian_review
 r=cl.next(en,'returned',new=());st=c.start_restore(st,en,r,P(en,r,'restore_hid'),KEY,V);assert c.valid_state(st,en)
 st=restore_one(st,en,cl,'hid',());assert st['incident']['phase']=='restore_remaining'
 x=cl.next(en,'returned',new=('hid',),hid_claim=True,owner=NEW,gen=2)
 with pytest.raises(ValueError):c.reserve_next(st,en,x,P(en,x,'restore_remaining',staged_hid_onhook=False),KEY,V)
 st=restore_one(st,en,cl,'lighting',('hid',),True);st=restore_one(st,en,cl,'audio',('hid','lighting'),True);assert c.status(st,en)['phase']=='shares_restored'
 assert not c.status(st,en)['guest_admission_authorized'] and not c.status(st,en)['automatic_attach']
 # Merely restoring shares cannot capture a new baseline. Actual external
 # full owner handoff/admission and two fresh healthy observations required.
 first=cl.next(en,'healthy',new=c.CHAIN,owner=NEW,gen=2,healthy=True);second=cl.next(en,'healthy',new=c.CHAIN,owner=NEW,gen=2,healthy=True)
 with pytest.raises(ValueError):c.capture_baseline(st,first,second,en,V)
 with pytest.raises(ValueError):c.close_after_handoff(st,en,first,second,P(en,second,'close_handoff',full_handoff_verified=False),KEY,V)
 st=c.close_after_handoff(st,en,first,second,P(en,second,'close_handoff'),KEY,V);assert c.valid_state(st,en) and st['incident'] is None and st['highwater']==1 and st['baseline']['owner']==NEW
 assert all(st['baseline']['roles'][r]['guid']==G(i+10) for i,r in enumerate(c.CHAIN,1))
 public=json.dumps(c.status(st,en));assert not any(G(i) in public for i in range(1,31)) and 'false' in public


def test_real_private_journal_persists_before_each_advisory_no_replay(e,tmp_path):
 en=enrollment(e);tmp_path.chmod(0o700)
 with c.Journal(tmp_path,en) as j:j.provision_new();initial=j.load();base_state=base(en);j.persist(initial,base_state);st,cl=quarantine(en,j)
 with c.Journal(tmp_path,en) as j:
  assert j.load()==st and j.load()['highwater']==1
  with pytest.raises(FileExistsError):j.provision_new()
  j.persist(st,st) # no new action or budget
  with pytest.raises(ValueError):j.persist(st,c.initial(en))
 (tmp_path/c.JOURNAL).unlink()
 with c.Journal(tmp_path,en) as j:
  with pytest.raises(FileNotFoundError):j.load()
  with pytest.raises(FileExistsError):j.provision_new()

@pytest.mark.parametrize('bad',[{'policy_complete':False},{'policy_unknown_rows':1},{'applicable_autobind_allows':1},{'inventory_complete':False},{'rfid_absent':False},{'policy_fingerprint':'6'*64},{'transport_fingerprint':'6'*64},{'executable_sha256':'6'*64}])
def test_unknown_policy_partial_inventory_or_changed_transport_denied(e,bad):
 en=enrollment(e);st=base(en);obs=replace(S(en,3,5000),**bad)
 with pytest.raises(ValueError):c.begin(st,en,obs,P(en,obs),KEY,V)

@pytest.mark.parametrize('bad',[{'actual_ingress_closed':False},{'attach_dispatch_exclusive':False},{'admission_closed':False},{'old_guest_egress_impossible':False},{'prior_protected_clear':False},{'current_protected':True},{'current_protected':None,'independent_output_inhibition':False},{'durable_ack':False},{'old_owner_generation':2},{'owner_key':'f'*64}])
def test_held_independent_ingress_and_protected_owner_required(e,bad):
 en=enrollment(e);st=base(en);obs=S(en,3,5000)
 with pytest.raises(ValueError):c.begin(st,en,obs,P(en,obs,**bad),KEY,V)


def test_guardian_source_attestation_and_separate_hardware_scope(e):
 en=enrollment(e);st=base(en);obs=S(en,3,5000);w=P(en,obs,independent_output_inhibition=False,output_qualification_verified=False)
 # Known clear absent role claim quarantine preparation can be considered
 # without calling it safe hardware reset; separate assessment denies later.
 assert c.begin(st,en,obs,w,KEY,V)['incident']['phase']=='clearing'
 for v in (c.ReadbackVerifiers(lambda a,b:False,lambda a,b:True,native_clock),c.ReadbackVerifiers(lambda a,b:True,lambda a,b:False,native_clock)):
  with pytest.raises(ValueError):c.begin(st,en,obs,w,KEY,v)
 with pytest.raises(ValueError):c.begin(st,en,obs,w,b'x'*32,V)


def test_foreign_historical_guid_not_touched_and_dedicated_ingress_denied(e):
 en=enrollment(e,'dedicated_usbipd_ingress');st=base(en);obs=S(en,3,5000)
 with pytest.raises(ValueError):c.begin(st,en,obs,P(en,obs),KEY,V)
 clean=base(en,foreign=False);obs=S(en,3,5000,foreign=False);assert c.begin(clean,en,obs,P(en,obs),KEY,V)['incident']['phase']=='clearing'

@pytest.mark.parametrize('case',['duplicate_guid','alias_same_original','foreign_enrolled_original','forced_target','claimed_absent','foreign_unverified','extra_foreign','missing_target','partial_native'])
def test_exact_persisted_inventory_no_vid_selector(e,case):
 en=enrollment(e);st=base(en);o=S(en,3,5000);rows=list(o.shares)
 if case=='duplicate_guid':rows.append(rows[0])
 elif case=='alias_same_original':rows.append(replace(rows[0],guid=G(50)))
 elif case=='foreign_enrolled_original':rows.append(replace(rows[0],guid=G(50),scope='foreign',foreign_attested=True))
 elif case=='forced_target':rows[0]=replace(rows[0],forced=True)
 elif case=='claimed_absent':rows[0]=replace(rows[0],claims=1)
 elif case=='foreign_unverified':rows[-1]=replace(rows[-1],foreign_attested=False)
 elif case=='extra_foreign':rows.append(replace(rows[-1],guid=G(50)))
 elif case=='missing_target':rows=rows[1:]
 else:o=replace(o,native=replace(o.native,facts={**o.native.facts,'count':2}))
 o=replace(o,shares=tuple(rows))
 with pytest.raises(ValueError):c.begin(st,en,o,P(en,o),KEY,V)


def test_exact_reservation_final_changed_or_repeated_and_unknown_outcome(e):
 en=enrollment(e);st=start(en);cl=Clock();a=cl.next(en);st,r=c.reserve_next(st,en,a,P(en,a),KEY,V)
 with pytest.raises(ValueError):c.reserve_next(st,en,a,P(en,a),KEY,V)
 denied,x=c.final_preflight(st,r,en,a,P(en,a),KEY,V);assert x is None and denied['incident']['phase']=='reconciliation_required'
 b=cl.next(en);rows=list(b.shares);rows[0]=replace(rows[0],guid=G(99));bad=replace(b,shares=tuple(rows))
 denied,x=c.final_preflight(st,r,en,bad,P(en,bad),KEY,V);assert x is None and denied['incident']['phase']=='reconciliation_required'
 st,x=c.final_preflight(st,r,en,b,P(en,b),KEY,V)
 with pytest.raises(ValueError):c.final_preflight(st,r,en,cl.next(en),P(en,b),KEY,V)
 st=c.finish(st,x,c.CommandReceipt(x['id'],None,None,None,None),en,lambda a,b:True);assert c.valid_state(st,en) and st['incident']['phase']=='reconciliation_required'
 z=cl.next(en)
 with pytest.raises(ValueError):c.reserve_next(st,en,z,P(en,z),KEY,V)
 with pytest.raises(ValueError):c.begin(st,en,z,P(en,z,incident=2),KEY,V)


def test_success_code_without_exact_postread_is_not_removal(e):
 en=enrollment(e);st=start(en);cl=Clock();a=cl.next(en);st,r=c.reserve_next(st,en,a,P(en,a),KEY,V);b=cl.next(en);st,x=c.final_preflight(st,r,en,b,P(en,b),KEY,V)
 st=c.finish(st,x,c.CommandReceipt(x['id'],True,b.mono_ms+1,b.mono_ms+100,0),en,lambda a,b:True)
 z=cl.next(en);st=c.verify_action(st,en,z,P(en,z),KEY,V);assert c.valid_state(st,en) and st['incident']['phase']=='reconciliation_required' and not st['incident']['removed']


def test_boot_change_cannot_rearm_or_replace_pending(e):
 en=enrollment(e);st=start(en);x=S(en,4,7500,epoch='f'*32)
 with pytest.raises(ValueError):c.reserve_next(st,en,x,P(en,x),KEY,V)
 with pytest.raises(ValueError):c.begin(st,en,x,P(en,x,incident=2),KEY,V)


def test_bad_hid_staging_and_ephemeral_bus_change_blocks_bind(e):
 en=enrollment(e);st,cl=quarantine(en);z=cl.next(en,'returned',new=());st=c.start_restore(st,en,z,P(en,z,'restore_hid'),KEY,V);st=restore_one(st,en,cl,'hid',())
 x=cl.next(en,'returned',new=('hid',),hid_claim=True,owner=NEW,gen=2)
 for bad in ({'staged_hid_only':False},{'staged_hid_probe_closed':False},{'staged_hid_mono_ms':x.mono_ms-3000},{'new_owner_generation':3},{'output_qualification_verified':False},{'rebind_dark_permit':False}):
  with pytest.raises(ValueError):c.reserve_next(st,en,x,P(en,x,'restore_remaining',**bad),KEY,V)
 st,r=c.reserve_next(st,en,x,P(en,x,'restore_remaining'),KEY,V);assert r['role']=='lighting' and r['action']=='bind_original_nonforce'
 z=cl.next(en,'returned',new=('hid',),hid_claim=True,owner=NEW,gen=2);roles=tuple(replace(a,bus_id='1-99') if a.role=='lighting' else a for a in z.roles);z=replace(z,roles=roles)
 denied,x=c.final_preflight(st,r,en,z,P(en,z,'restore_remaining'),KEY,V);assert x is None and denied['incident']['phase']=='reconciliation_required'


def test_old_signed_snapshot_lease_cannot_authorize_by_delaying_poll(e):
 en=enrollment(e);st=base(en);obs=S(en,3,5000);w=P(en,obs)
 # Actual independent native clock advances past receipt TTL; matching signed
 # seq/epoch is not resurrected by the stale sample's own monotonic timestamp.
 NOW[:]=[11000,WALL+11000]
 with pytest.raises(ValueError):c.begin(st,en,obs,w,KEY,V)
 NOW[:]=[5000,WALL+5000];st=c.begin(st,en,obs,w,KEY,V)
 a=S(en,4,7500);w=P(en,a);NOW[:]=[13000,WALL+13000]
 with pytest.raises(ValueError):c.reserve_next(st,en,a,w,KEY,V)


def test_expired_lease_with_still_fresh_native_sample_denies(e):
 en=enrollment(e);st=base(en);obs=S(en,3,5000);w=P(en,obs,expires_mono_ms=5200)
 NOW[:]=[5250,WALL+5250]
 with pytest.raises(ValueError):c.begin(st,en,obs,w,KEY,V)


def test_fresh_signed_sample_but_stale_native_query_denies(e):
 en=enrollment(e);st=base(en);obs=S(en,3,5000);w=P(en,obs);NOW[:]=[8200,WALL+8200]
 with pytest.raises(ValueError):c.begin(st,en,obs,w,KEY,V)


def test_command_start_after_exact_held_lease_expiry_never_recorded_success(e):
 en=enrollment(e);st=start(en);cl=Clock();a=cl.next(en);st,r=c.reserve_next(st,en,a,P(en,a),KEY,V);b=cl.next(en)
 st,x=c.final_preflight(st,r,en,b,P(en,b,expires_mono_ms=b.mono_ms+100),KEY,V)
 y=c.finish(st,x,c.CommandReceipt(x['id'],True,b.mono_ms+101,b.mono_ms+150,0),en,lambda a,b:True)
 assert c.valid_state(y,en) and y['incident']['phase']=='reconciliation_required' and not y['incident']['removed']


def test_failed_final_recheck_consumes_durable_reservation_no_later_retry(e,tmp_path):
 en=enrollment(e);tmp_path.chmod(0o700)
 with c.Journal(tmp_path,en) as j:
  j.provision_new();s=base(en);j.persist(j.load(),s);s=start(en);j.persist(j.load(),s);cl=Clock();a=cl.next(en);r=j.reserve_next(a,P(en,a),KEY,V)
  b=cl.next(en);assert j.final_preflight(r,b,P(en,b,actual_ingress_closed=False),KEY,V) is None
  assert j.load()['incident']['phase']=='reconciliation_required'
 with c.Journal(tmp_path,en) as j:
  x=cl.next(en)
  with pytest.raises(ValueError):j.final_preflight(r,x,P(en,x),KEY,V)
  with pytest.raises(ValueError):j.reserve_next(x,P(en,x),KEY,V)


def test_postread_journal_guard_cannot_backdate_verified_mark(e,tmp_path):
 en=enrollment(e);tmp_path.chmod(0o700)
 with c.Journal(tmp_path,en) as j:
  j.provision_new();s=base(en);j.persist(j.load(),s);s=start(en);j.persist(j.load(),s);cl=Clock();a=cl.next(en);r=j.reserve_next(a,P(en,a),KEY,V)
  b=cl.next(en);x=j.final_preflight(r,b,P(en,b),KEY,V);assert x
  old=j.load();assert old['incident']['clear']['hid']=='authorized'
  # Structurally restore earlier reserved state, but actual writer rejects.
  bad=copy.deepcopy(old);bad['incident']['clear']['hid']='reserved';bad['incident']['pending']['authorized_mono']=None;bad['incident']['pending']['authorized_until']=None
  assert c.valid_state(bad,en)
  with pytest.raises(ValueError):j.persist(old,bad)


def test_completed_verified_handoff_allows_new_real_episode_not_replayed_generation(e):
 en=enrollment(e);st,cl=quarantine(en);z=cl.next(en,'returned',new=());st=c.start_restore(st,en,z,P(en,z,'restore_hid'),KEY,V)
 st=restore_one(st,en,cl,'hid',());st=restore_one(st,en,cl,'lighting',('hid',));st=restore_one(st,en,cl,'audio',('hid','lighting'))
 a=cl.next(en,'healthy',new=c.CHAIN,owner=NEW,gen=2,healthy=True);b=cl.next(en,'healthy',new=c.CHAIN,owner=NEW,gen=2,healthy=True)
 st=c.close_after_handoff(st,en,a,b,P(en,b,'close_handoff'),KEY,V);assert c.valid_state(st,en) and st['generation_highwater']==1;BASELINE_SHA[0]=c.sha(st['baseline'])
 x=cl.next(en,new=c.CHAIN)
 with pytest.raises(ValueError):c.begin(st,en,x,P(en,x,incident=2,owner_key=NEW,old_owner_generation=2),KEY,V)
 # Fresh independent authority for a distinct real incident/generation only;
 # entire previous action history remains durable, no one-shot manual rearm.
 st=c.begin(st,en,x,P(en,x,incident=2,generation=2,owner_key=NEW,old_owner_generation=2),KEY,V);assert c.valid_state(st,en) and st['highwater']==st['generation_highwater']==2
 a=cl.next(en,new=c.CHAIN);old_nonce=hashlib.sha256(b'clearhid').hexdigest()[:32]
 with pytest.raises(ValueError):c.reserve_next(st,en,a,P(en,a,nonce=old_nonce,incident=2,generation=2,owner_key=NEW,old_owner_generation=2),KEY,V)
 st,r=c.reserve_next(st,en,a,P(en,a,nonce='f'*32,incident=2,generation=2,owner_key=NEW,old_owner_generation=2),KEY,V)
 assert r['guid']==G(11) and r['guid']!=G(1) and c.valid_state(st,en)


def test_signed_lease_binds_exact_baseline_and_actual_native_snapshot(e):
 en=enrollment(e);st=base(en);obs=S(en,3,5000)
 for bad in ({'baseline_fingerprint':'e'*64},{'snapshot_fingerprint':'f'*64}):
  with pytest.raises(ValueError):c.begin(st,en,obs,P(en,obs,**bad),KEY,V)
 # Both separately valid native snapshots and same sequence/current clocks,
 # but a different raw native readback cannot use the original signed proof.
 w=P(en,obs);facts=copy.deepcopy(obs.native.facts);facts['extra_observation']='not_same_signed_snapshot';other=replace(obs,native=replace(obs.native,facts=facts))
 assert c._snapshot_shape(en,other)
 with pytest.raises(ValueError):c.begin(st,en,other,w,KEY,V)
