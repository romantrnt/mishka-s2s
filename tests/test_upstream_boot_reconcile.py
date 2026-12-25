"""Actual SQLite ledger and host reducer, synthesized native/guardian observations."""
from dataclasses import replace,asdict
import sqlite3,copy,pytest
from deploy.clinical import upstream_pnp_actuator as a, upstream_boot_reconcile as b, host_orchestration as h
from test_upstream_pnp_actuator import e,KEY,EPOCH,OWNER,FENCE,Clock,lease

NEW='c'*32;OTHER='d'*32;NEW_OWNER='e'*64;OLD_WALL=1_900_000_000_000;NEW_WALL=OLD_WALL+300000

def healthy(en,t,seq,*,epoch=NEW,wall=NEW_WALL,phase='open'):
 specs={x.role:x.instance_hash for x in en.roles};rows=tuple(h.RoleObservation(r,h.Fact('present',t),h.Fact('bound',t),1,1,1,True,specs[r]) for r in h.CHAIN)
 f=h.FenceObservation(t,epoch,1,1,FENCE,NEW_OWNER if phase=='open' else OWNER,True,phase!='open',phase!='open',phase!='open',phase!='open',True,True,None,0)
 r=h.RebindObservation(t,epoch,1,FENCE,1,NEW_OWNER,2,True,True,True,True,True,True,True,True,True) if phase=='rebind' else None
 o=h.OpenObservation(t,epoch,1,FENCE,1,NEW_OWNER,2,True,True,True,True) if phase=='open' else None
 vals={k:h.Fact(v,t) for k,v in (('windows','alive'),('usbipd','reachable'),('wsl_listed','running'),('wsl_shell','responsive'),('guest','fresh'),('core','owned'),('api','ready'),('observer','fresh'),('power','verified'),('visit','clear'),('boot_task','running'))}
 return h.HostEvidence(epoch,seq,t,wall+t,**vals,roles=rows,fence=f,rebind=r,opened=o)


def lost(en,t,seq):
 c=Clock();c.t=t;specs={x.role:x.instance_hash for x in en.roles};rows=tuple(h.RoleObservation(r,h.Fact('missing',t),h.Fact(),0,0,0,True,specs[r]) for r in h.CHAIN)
 f=h.FenceObservation(t,EPOCH,1,1,FENCE,OWNER,True,True,True,True,True,True,True,None,0)
 br=h.BranchObservation(t,en.fingerprint(),True,True,1,1,43,True,True,0,0,0,False,h.CHAIN)
 return h.HostEvidence(EPOCH,seq,t,OLD_WALL+t,windows=h.Fact('alive',t),usbipd=h.Fact('reachable',t),power=h.Fact('verified',t),roles=rows,branch=br,fence=f)


def wit(en,t,seq):
 c=Clock();c.t=t
 return h.sign_host_lease(lease(en,c,observed_seq=seq),KEY)


def closed_policy(en):
 # Exercise existing actual host policy, including actual reservation + final
 # preflight + uncertain action, new boot, verified rebind, two fresh opens.
 he=h.Enrollment(en.fingerprint(),None,en.authority_key_sha256,True,True);s=h.initial()
 for n,t in enumerate((1000,16000,31000),1):s,_=h.step(s,lost(en,t,n),he)
 s,p=h.step(s,lost(en,32000,4),he,wit(en,32000,4),KEY);assert p
 s,r=h.reserve(s,p,lost(en,33000,5),he,wit(en,33000,5),KEY);assert r
 x=lost(en,34000,6);s,ok=h.final_preflight(s,r,x,he,wit(en,34000,6),KEY);assert ok
 s=h.finish(s,r,x,'simulated_uncertain');assert s['incident']['reconcile']
 s,_=h.step(s,healthy(en,500,1,phase='rebind'),he);assert s['incident']['reconcile']
 s,_=h.step(s,healthy(en,1000,2,phase='rebind'),he);assert s['incident']['rebind']
 first=healthy(en,4000,3);s,_=h.step(s,first,he)
 second=healthy(en,6000,4);s,_=h.step(s,second,he)
 assert s['incident'] is None and s['completion']['kind']=='reconciled_handoff_open' and h.valid_state(s)
 return first,second,s


def setup_j(tmp,en,status='reserved',*,legacy=False):
 j=a.Journal(tmp,en,lambda p,d:True);c=Clock();c.t=100000;c.w=OLD_WALL+100000;l=asdict(lease(en,c))
 if legacy:
  # Historical exact v1 schema from the preexisting native journal. No v2
  # tables and no hidden replacement of actual pending/nonce row.
  db=sqlite3.connect(j.path);db.executescript(a.SCHEMA);db.execute('INSERT INTO meta VALUES (1,1,?,?,0,0,NULL,0,0)',(en.fingerprint(),EPOCH));db.commit();db.close();j.path.chmod(0o600)
 else:j.provision_new(EPOCH)
 j.reserve(l,c.t,c.w)
 if status=='reserved':pass
 elif status=='cancelled':j.transition(1,'reserved','cancelled',clear=True)
 elif status=='uncertain':j.transition(1,'reserved','dispatching');j.transition(1,'dispatching','uncertain')
 elif status=='enumerated':j.transition(1,'reserved','dispatching');j.transition(1,'dispatching','returned',exit_code=0);j.transition(1,'returned','enumerated',exit_code=0,clear=True)
 elif status=='unverified':j.transition(1,'reserved','dispatching');j.transition(1,'dispatching','returned',exit_code=3);j.transition(1,'returned','unverified',exit_code=3)
 else:raise ValueError(status)
 return j,l


def snap(j):
 db=sqlite3.connect(j.path);m=db.execute('SELECT * FROM meta').fetchall();rows=db.execute('SELECT * FROM attempts ORDER BY incident').fetchall();tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
 extra=tuple(db.execute('SELECT * FROM '+x+' ORDER BY 1').fetchall() for x in ('boot_clock','boot_epochs','attempt_clock','boot_reconciliations')) if 'boot_clock' in tables else ()
 db.close();return m,rows,extra


def proof(j,en,first,second,policy,**updates):
 m,rows,_=snap(j);rid,ver,enfp,epoch,hi,gen,pending,mono,wall=m[0]
 d=dict(enrollment_fingerprint=en.fingerprint(),old_epoch=epoch,new_epoch=second.host_epoch,incident_highwater=hi,generation_highwater=gen,pending_incident=pending,latest_nonce_hash=rows[-1][1] if rows else None,
  first_evidence_sha=h._evidence_sha(first),second_evidence_sha=h._evidence_sha(second),policy_state_sha=b.sha(policy),issued_mono_ms=second.monotonic_ms,expires_mono_ms=second.monotonic_ms+5000,
  actual_distinct_os_boot=True,independently_attested_new_owner=True,old_owners_retired=True,output_safety_verified=True,prior_protected_clear=True,prior_incident_reconciled=True,pending_reconciled=pending is not None)
 return b.sign(b.BootProof(**{**d,**updates}),KEY)


def adopt(j,en,*,changes=None,policy_fn=lambda x:True,mutate=None):
 f,s,p=closed_policy(en)
 if mutate:f,s,p=mutate(f,s,p)
 w=proof(j,en,f,s,p,**(changes or {}));return j.adopt_boot(f,s,p,w,KEY,policy_fn,6500,NEW_WALL+6500)

@pytest.mark.parametrize('status',['reserved','cancelled','uncertain','enumerated','unverified'])
@pytest.mark.parametrize('legacy',[False,True])
def test_verified_adoption_preserves_every_original_attempt_and_nonce(e,tmp_path,status,legacy):
 j,l=setup_j(tmp_path,e,status,legacy=legacy);before=snap(j)
 assert adopt(j,e)
 after=snap(j);m=after[0][0];assert m[1]==2 and m[3]==NEW and m[4:7]==(1,1,None) and m[7:]==before[0][0][7:]
 assert after[1]==before[1] # Original raw disposition+exit+mono+wall retained
 clock,boots,attempt_clocks,reconciled=after[2];assert len(boots)==2 and len(attempt_clocks)==1
 assert clock[0][4]==attempt_clocks[0][2] # no elapsed budget minted by reboot
 if status in ('reserved','uncertain','unverified'):assert reconciled[0][0:4]==(1,EPOCH,NEW,status)
 else:assert reconciled==[]
 # Ledger remains spendable only for a different incident/gen after actual
 # cooldown. Same physical failure/nonce cannot get a new attempt on reboot.
 with pytest.raises(ValueError):j.reserve({**l,'host_epoch':NEW},7000,NEW_WALL+7000)
 with pytest.raises(ValueError):j.reserve({**l,'host_epoch':NEW,'incident_id':2,'generation':2,'nonce':'b'*32},7000,NEW_WALL+7000)
 with pytest.raises(ValueError):j.reserve({**l,'host_epoch':NEW,'incident_id':2,'generation':2},310000,NEW_WALL+310000)
 j.reserve({**l,'host_epoch':NEW,'incident_id':2,'generation':2,'nonce':'b'*32},310000,NEW_WALL+310000)
 assert snap(j)[0][0][4:7]==(2,2,2)

@pytest.mark.parametrize('change',[{'actual_distinct_os_boot':False},{'independently_attested_new_owner':False},{'old_owners_retired':False},{'output_safety_verified':False},{'prior_protected_clear':False},{'prior_incident_reconciled':False},{'pending_reconciled':False},{'old_epoch':'f'*32},{'incident_highwater':2},{'generation_highwater':2},{'latest_nonce_hash':'f'*64},{'policy_state_sha':'f'*64},{'first_evidence_sha':'f'*64},{'second_evidence_sha':'f'*64}])
def test_signed_but_insufficient_or_wrong_boot_proof_never_migrates(e,tmp_path,change):
 j,_=setup_j(tmp_path,e,'uncertain',legacy=True);before=snap(j)
 with pytest.raises(ValueError):adopt(j,e,changes=change)
 assert snap(j)==before


def test_prior_guardian_unverified_no_migration(e,tmp_path):
 j,_=setup_j(tmp_path,e,'reserved',legacy=True);before=snap(j)
 with pytest.raises(ValueError):adopt(j,e,policy_fn=lambda x:False)
 assert snap(j)==before

@pytest.mark.parametrize('change',[{'visit':h.Fact('unknown',6000)},{'visit':h.Fact('urgent',6000)},{'power':h.Fact('unknown',6000)},{'api':h.Fact('ready',1)},{'guest':h.Fact('stale',6000)},{'remote_maintenance':True}])
def test_protected_or_stale_sample_denies_even_signed(e,tmp_path,change):
 j,_=setup_j(tmp_path,e,'reserved');before=snap(j)
 with pytest.raises(ValueError):adopt(j,e,mutate=lambda f,s,p:(f,replace(s,**change),p))
 assert snap(j)==before


def test_same_epoch_replayed_boot_receipt_does_not_replay(e,tmp_path):
 j,_=setup_j(tmp_path,e,'uncertain');f,s,p=closed_policy(e);w=proof(j,e,f,s,p)
 assert j.adopt_boot(f,s,p,w,KEY,lambda x:True,6500,NEW_WALL+6500)
 after=snap(j)
 with pytest.raises(ValueError):j.adopt_boot(f,s,p,w,KEY,lambda x:True,6500,NEW_WALL+6500)
 assert snap(j)==after


def test_two_attempt_rolling_budget_survives_reboot_and_wall_jump(e,tmp_path):
 j,l=setup_j(tmp_path,e,'cancelled');second={**l,'incident_id':2,'generation':2,'nonce':'b'*32};j.reserve(second,400000,OLD_WALL+400000);j.transition(2,'reserved','cancelled',clear=True)
 f,s,p=closed_policy(e)
 # Actual closed policy for higher durable incident is needed. A stale lower
 # policy ordinal cannot certify a later episode. Deny. Separate synthetic
 # test of exact v2 rolling clock below uses actual meta and known proof.
 before=snap(j);w=proof(j,e,f,s,p)
 with pytest.raises(ValueError):j.adopt_boot(f,s,p,w,KEY,lambda x:True,6500,NEW_WALL+6500)
 assert snap(j)==before
 # Simulate a genuinely later healthy policy closure using normal closed
 # schema with its ordinal increased by a distinct separately observed
 # episode; exact actual policy verification is injected synthetic here.
 # No command is run, and the previous two durable rows are untouched.
 # Generate additional ordinary observed fault/healthy episode via real step.
 he=h.Enrollment();unknown=h.HostEvidence(NEW,5,7000,NEW_WALL+7000,windows=h.Fact('alive',7000));p,_=h.step(p,unknown,he)
 for x in (healthy(e,9000,6),healthy(e,11000,7)):
  p,_=h.step(p,x,he)
 # This later observed-runtime-only closure cannot pretend verified old
 # handoff of incident 2; signed proof must not bypass that distinction.
 assert p['ordinal']==2 and p['completion']['kind']=='observed_runtime_only'
 f=healthy(e,9000,6);s=healthy(e,11000,7);w=proof(j,e,f,s,p)
 with pytest.raises(ValueError):j.adopt_boot(f,s,p,w,KEY,lambda x:True,11500,NEW_WALL+11500)
 assert snap(j)==before


def test_reboot_budget_uses_logical_clock_not_downtime(e,tmp_path):
 j,l=setup_j(tmp_path,e,'cancelled');f,s,p=closed_policy(e)
 # Same old ordinal and signed true healthy closure, but actual new boot wall
 # many days later. The previous reservation still consumes rolling budget.
 jump=10*a.WINDOW_MS
 f=replace(f,wall_ms=f.wall_ms+jump);s=replace(s,wall_ms=s.wall_ms+jump)
 # Re-run real policy in the new wall domain to avoid edited digest fixtures.
 he=h.Enrollment(e.fingerprint(),None,e.authority_key_sha256,True,True);state=h.initial()
 for i,t in enumerate((1000,16000,31000),1):state,_=h.step(state,lost(e,t,i),he)
 state,p0=h.step(state,lost(e,32000,4),he,wit(e,32000,4),KEY);state,r=h.reserve(state,p0,lost(e,33000,5),he,wit(e,33000,5),KEY);x=lost(e,34000,6);state,ok=h.final_preflight(state,r,x,he,wit(e,34000,6),KEY);assert ok;state=h.finish(state,r,x,'simulated_uncertain')
 for x in (healthy(e,500,1,wall=NEW_WALL+jump,phase='rebind'),healthy(e,1000,2,wall=NEW_WALL+jump,phase='rebind'),f,s):state,_=h.step(state,x,he)
 assert state['completion']['kind']=='reconciled_handoff_open'
 w=proof(j,e,f,s,state);assert j.adopt_boot(f,s,state,w,KEY,lambda x:True,6500,NEW_WALL+jump+6500)
 l2={**l,'host_epoch':NEW,'incident_id':2,'generation':2,'nonce':'b'*32};j.reserve(l2,310000,NEW_WALL+jump+310000);j.transition(2,'reserved','cancelled',clear=True)
 l3={**l2,'incident_id':3,'generation':3,'nonce':'c'*32}
 with pytest.raises(ValueError,match='attempt_budget'):j.reserve(l3,620000,NEW_WALL+jump+620000)
 # Only observed same-boot monotonic elapsed time (not downtime) refills.
 j.reserve(l3,a.WINDOW_MS+6501,NEW_WALL+jump+a.WINDOW_MS+6501)
 assert snap(j)[0][0][4:7]==(3,3,3) and len(snap(j)[1])==3


def test_second_healthy_natural_boot_preserves_reconciled_budget_without_fake_failure(e,tmp_path):
 j,l=setup_j(tmp_path,e,'uncertain');f,s,p=closed_policy(e);w=proof(j,e,f,s,p)
 assert j.adopt_boot(f,s,p,w,KEY,lambda x:True,6500,NEW_WALL+6500)
 first_after=snap(j);he=h.Enrollment();thirdwall=NEW_WALL+80000
 # Another actual OS boot after the exact old incident already reconciled.
 # No invented failure, no additional command or false handoff necessary.
 p,_=h.step(p,healthy(e,1000,1,epoch=OTHER,wall=thirdwall),he)
 f=healthy(e,2000,2,epoch=OTHER,wall=thirdwall);p,_=h.step(p,f,he)
 s=healthy(e,4000,3,epoch=OTHER,wall=thirdwall);p,_=h.step(p,s,he)
 assert p['phase']=='healthy' and p['ordinal']==1 and p['completion']['kind']=='reconciled_handoff_open'
 w=proof(j,e,f,s,p);assert j.adopt_boot(f,s,p,w,KEY,lambda x:True,4500,thirdwall+4500)
 after=snap(j);assert after[1]==first_after[1] and after[0][0][4:7]==(1,1,None) and len(after[2][1])==3
 assert after[2][0][0][4]==first_after[2][0][0][4] # same spent clock, no downtime credit
 with pytest.raises(ValueError):j.reserve({**l,'host_epoch':NEW,'incident_id':2,'generation':2,'nonce':'b'*32},400000,thirdwall+400000)
 j.reserve({**l,'host_epoch':OTHER,'incident_id':2,'generation':2,'nonce':'b'*32},310000,thirdwall+310000)
 assert snap(j)[0][0][4:7]==(2,2,2)
