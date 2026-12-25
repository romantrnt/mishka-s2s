"""Read-only safe display of host_orchestration.status; no probe or recovery.

Call only on the same host monotonic/wall clock domain. The enclosing native
readback must establish source provenance; arbitrary JSON is not attestation.
This module never opens a private path, changes state, executes or sends alerts.
"""
from __future__ import annotations

import re

ROLES=('hid','lighting','audio','rfid'); CHAIN=ROLES[:3]
ACTIONS=('native_upstream_reenumerate','terminate_exact_wsl')
FAULTS=('healthy','native_windows_unavailable','usbipd_unavailable','all_roles_lost_code43',
        'all_roles_lost','partial_role_loss','ambiguous_identity','power_unproved',
        'wsl_unavailable','wsl_unresponsive','guest_missing','guest_stale','core_unavailable',
        'api_unreachable','api_auth_failed','api_degraded','observer_stale','boot_task_unavailable','unknown')
PHASES=('unknown','suspect','blocked','escalated','planned','verifying','handoff','healthy','recovered')
REASONS=('initial','healthy','insufficient_samples','clock_changed','source_stale','protected_owner',
         'maintenance_unknown','authority_unenrolled','lease_missing_or_stale','fence_unproved',
         'power_unproved','native_identity_unproved','native_branch_not_exclusive','native_loss_unproved',
         'wsl_scope_unproved','wsl_consumers_unproved','physical_interlock_unproved',
         'existing_role_dispatcher','existing_boot_owner','existing_boot_retry','no_safe_action',
         'attempt_budget','backoff','plan_available','attempt_reserved','final_preflight_denied',
         'await_native_enumeration','native_enumeration_observed','await_new_guest_owner',
         'guest_handoff_only','await_verified_open','reconciliation_required','observer_stale',
         'remote_maintenance','recovered','ledger_invalid')
OUTCOMES=('reserved','blocked_after_reservation','simulated_native_ok','simulated_wsl_ok',
          'simulated_failed','simulated_uncertain','native_enumeration_observed','guest_handoff_only',
          'recovered','reconciled')
LAYER_VALUES={
 'windows':('alive','unavailable','unknown'),'usbipd':('reachable','unavailable','unknown'),
 'wsl_listed':('running','stopped','unknown'),'wsl_shell':('responsive','unresponsive','unknown'),
 'guest':('fresh','missing','stale','duplicate','previous','timeout','unknown'),
 'core':('owned','absent','unproven','unknown'),'api':('ready','degraded','unreachable','timeout','auth_failed','unknown'),
 'observer':('fresh','stale','missing','previous','unknown'),'power':('verified','unstable','unknown'),
 'visit':('clear','active','urgent','unknown'),'boot_task':('running','ready','disabled','mismatch','unknown'),
 'observer_task':('running','ready','disabled','mismatch','unknown'),'boot_retry_policy':('bounded_3x1m','unproved','unknown'),
 'native_role':('present','missing','code43','ambiguous','unknown'),
 'guest_role':('bound','absent','unbound','unknown')}
TTL={k:30_000 for k in LAYER_VALUES};TTL.update(guest=45_000,observer=90_000)
DISPLAY_VALUES={k:v for k,v in LAYER_VALUES.items() if k not in ('native_role','guest_role')}
DISPLAY_VALUES.update(fence=('closed','open','unknown'),lease=('unknown',))
DISPLAY_TTL={k:TTL[k] for k in DISPLAY_VALUES if k in TTL};DISPLAY_TTL.update(fence=5000,lease=5000)
# Owner/safety observations have shorter display freshness than ambient status.
# This does not grant authorization. A later unknown is never a cleared owner.
DISPLAY_TTL['visit']=5000
PROOF_VALUES={'native_enumeration':('unverified','pending','observed'),
              'guest_rebind':('unverified','observed'),'hook':('unverified','on_hook'),
              'dark':('unverified','host_baseline_written'),
              'admission':('unknown','closed','handoff_only','observed_open'),
              'runtime':('unknown','ready','not_ready')}
HEADER=('v','host_epoch','sequence','sampled_wall_ms','sampled_monotonic_ms','mode','remote_maintenance','failure_class','phase','reason','layers','layer_age_ms','verification','recovery_completion','incident')
COMPLETION_KINDS=('observed_runtime_only','verified_handoff_open','reconciled_handoff_open')
AGE_KEYS=(*DISPLAY_VALUES,'native_roles','guest_roles','verification','branch','wsl_scope')
PROOF_TTL=dict.fromkeys(PROOF_VALUES,5000);PROOF_TTL['runtime']=30_000
LAYER_KEYS=(*DISPLAY_VALUES,'native_roles','guest_roles')
# Exact source schema checked in producer-consumer tests, never guessed.
MAX_INT=(1<<53)-1
PHYSICAL_SCOPE='unverified; host/software observation only (no acoustic, optical or firmware acceptance)'


def _enum(x,xs):return type(x) is str and x in xs

def _obj(x,keys):return type(x) is dict and set(x)==set(keys)

def _int(x,lo=0,hi=MAX_INT):return type(x) is int and lo<=x<=hi

def _age(x):return x is None or _int(x)

def _role_values(x,allowed):return _obj(x,ROLES) and all(_enum(v,allowed) for v in x.values())

def _unknown_layers():
    out=dict.fromkeys(DISPLAY_VALUES,'unknown');out.update(native_roles=dict.fromkeys(ROLES,'unknown'),guest_roles=dict.fromkeys(ROLES,'unknown'));return out

def _unknown_ages():
    out=dict.fromkeys(DISPLAY_VALUES,None);out.update(native_roles=dict.fromkeys(ROLES,None),guest_roles=dict.fromkeys(ROLES,None),verification=dict.fromkeys(PROOF_VALUES,None),branch=None,wsl_scope=None);return out

def _unknown_proof():return {k:('unverified' if k in ('native_enumeration','guest_rebind','hook','dark') else 'unknown') for k in PROOF_VALUES}


def validate_snapshot(s):
    if not (_obj(s,HEADER) and type(s['v']) is int and s['v']==1 and type(s['host_epoch']) is str
            and re.fullmatch(r'[0-9a-f]{32}',s['host_epoch']) and _int(s['sequence'],1)
            and _int(s['sampled_wall_ms'],1) and _int(s['sampled_monotonic_ms'],1)
            and _enum(s['mode'],('observe','simulate')) and type(s['remote_maintenance']) is bool
            and _enum(s['failure_class'],FAULTS) and _enum(s['phase'],PHASES) and _enum(s['reason'],REASONS)):
        return False
    l=s['layers'];a=s['layer_age_ms'];v=s['verification'];i=s['incident'];c=s['recovery_completion']
    return (_obj(l,LAYER_KEYS) and _obj(a,AGE_KEYS) and _obj(v,PROOF_VALUES) and _obj(a['verification'],PROOF_VALUES)
        and all(_age(x) for x in a['verification'].values()) and _age(a['branch']) and _age(a['wsl_scope'])
        and (c is None or _obj(c,('kind','wall_ms','sequence')) and _enum(c['kind'],COMPLETION_KINDS)
             and _int(c['wall_ms'],1) and _int(c['sequence'],1,s['sequence']))
        and all(_enum(l[k],xs) and _age(a[k]) for k,xs in DISPLAY_VALUES.items())
        and all(_role_values(l[k],LAYER_VALUES[rule]) and _obj(a[k],ROLES) and all(_age(x) for x in a[k].values())
                for k,rule in (('native_roles','native_role'),('guest_roles','guest_role')))
        and all(_enum(v[k],xs) for k,xs in PROOF_VALUES.items())
        and (i is None or _obj(i,('ordinal','attempts','last_action','last_outcome'))
             and _int(i['ordinal'],1) and _int(i['attempts'],0,len(ACTIONS))
             and (i['last_action'] is None or _enum(i['last_action'],ACTIONS))
             and (i['last_outcome'] is None or _enum(i['last_outcome'],OUTCOMES))))


def _available_value(v,age,elapsed,ttl):
    total=age+elapsed if age is not None and _int(age+elapsed) else None
    if total is None or total>ttl:return 'unknown',total
    return v,total


def _source_support(f,l):
    """Display validity only: never replace the producer's fault classifier.

    If the decisive proof has expired since serialization, do not assert an
    old fault as current. Keep still-current independent lower-level rows.
    """
    n=l['native_roles'];g=l['guest_roles'];lost=('missing','code43')
    if f=='native_windows_unavailable':return l['windows']=='unavailable'
    if f=='usbipd_unavailable':return l['windows']=='alive' and l['usbipd']=='unavailable'
    if f=='ambiguous_identity':return any(n[k]=='ambiguous' for k in CHAIN)
    if f=='power_unproved':return l['power']=='unstable'
    if f in ('all_roles_lost','all_roles_lost_code43'):return all(n[k] in lost for k in CHAIN)
    if f=='partial_role_loss':return any(n[k] in lost for k in CHAIN) and any(n[k]=='present' for k in CHAIN)
    if f=='wsl_unavailable':return l['wsl_listed']=='stopped'
    if f=='wsl_unresponsive':return l['wsl_listed']=='running' and l['wsl_shell']=='unresponsive'
    if f=='boot_task_unavailable':return l['boot_task'] in ('disabled','mismatch')
    if f=='guest_missing':return l['guest']=='missing'
    if f=='guest_stale':return l['guest'] in ('stale','duplicate','previous','timeout')
    if f=='core_unavailable':return l['core'] in ('absent','unproven')
    if f=='api_unreachable':return l['api'] in ('unreachable','timeout')
    if f=='api_auth_failed':return l['api']=='auth_failed'
    if f=='api_degraded':return l['api']=='degraded'
    if f=='observer_stale':return l['observer'] in ('stale','missing','previous')
    if f=='healthy':return (all(n[k]=='present' and g[k]=='bound' for k in CHAIN)
        and all(l[k]==v for k,v in (('windows','alive'),('usbipd','reachable'),('wsl_listed','running'),
            ('wsl_shell','responsive'),('guest','fresh'),('core','owned'),('api','ready'),('observer','fresh'),('boot_task','running'))))
    return f=='unknown'


def _headline(f,l,ready,recovered,phase,reason):
    if ready:return 'RECOVERY VERIFIED / OBSERVED SOFTWARE READY' if recovered else 'OBSERVED SOFTWARE READY'
    if f=='native_windows_unavailable':return 'NATIVE WINDOWS STATUS UNAVAILABLE'
    if f=='usbipd_unavailable':return 'WINDOWS ALIVE / USBIPD UNAVAILABLE'
    if f=='all_roles_lost_code43':return 'REQUIRED NATIVE ROLES LOST / CODE 43 AT SAMPLE'
    if f=='all_roles_lost':return 'REQUIRED NATIVE ROLES LOST'
    if f=='partial_role_loss':return 'PARTIAL NATIVE ROLE LOSS'
    if f=='ambiguous_identity':return 'NATIVE ROLE IDENTITY AMBIGUOUS'
    if f=='power_unproved':return 'POWER CONDITION UNPROVED'
    if f=='wsl_unavailable':return 'WSL LISTED STOPPED'
    if f=='wsl_unresponsive':return 'WSL LISTED RUNNING / SHELL UNRESPONSIVE'
    if f=='boot_task_unavailable':return 'CLINICAL BOOT TASK '+l['boot_task'].upper()
    if f=='guest_missing':return 'GUEST RECEIPT MISSING'
    if f=='guest_stale':return 'GUEST DIAGNOSTIC TIMEOUT' if l['guest']=='timeout' else 'GUEST RECEIPT '+l['guest'].upper()
    if f=='core_unavailable':return 'OWNED CLINICAL CORE ABSENT' if l['core']=='absent' else 'CLINICAL CORE OWNERSHIP UNPROVEN'
    if f=='api_unreachable':return 'API '+l['api'].upper()
    if f=='api_auth_failed':return 'API AUTHENTICATION FAILED'
    if f=='api_degraded':return 'API DEGRADED'
    if f=='observer_stale':
        if l['observer_task']=='ready' and l['observer']=='missing':return 'OBSERVER TASK READY / NO CURRENT WATCHDOG RECEIPT'
        return 'OBSERVER RECEIPT '+l['observer'].upper()
    if reason=='remote_maintenance' or l['fence']=='closed':return 'REMOTE MAINTENANCE / ADMISSION FENCED'
    if f=='healthy' and l['observer_task']!='running':return 'SOFTWARE HEALTH OBSERVED / WATCHDOG NOT VERIFIED RUNNING'
    if f=='healthy' and phase=='suspect' and reason=='insufficient_samples':return 'SOFTWARE HEALTH OBSERVED / AWAITING INDEPENDENT SAMPLE'
    if f=='healthy' and phase in ('verifying','handoff','recovered'):return 'CURRENT SOFTWARE HEALTH OBSERVED / RECOVERY NOT VERIFIED'
    return 'OBSERVATION INCOMPLETE / NOT VERIFIED READY'


def _unavailable(source,reason):
    return {'v':1,'source':source,'receipt':'unproven','sample_age_ms':None,'status':'STATUS UNAVAILABLE / NOT VERIFIED READY',
            'severity':'warning','ready':False,'recovered':False,'failure_class':'unknown','phase':'unknown','reason':reason,
            'layers':_unknown_layers(),'layer_age_ms':_unknown_ages(),'verification':_unknown_proof(),'incident':None,'recovery_completion':None,'remote_maintenance':None,
            'native_enumeration_current':False,'guest_binding_current':False,'protected':'unknown',
            'maintenance_authority':False,'physical_acceptance':False}


def project_status(snapshot,*,wall_ms,monotonic_ms,source='unverified'):
    """Project exact closed producer output, stripping internal epoch/sequence.

    `source='observed'` is for an enclosing authenticated native readback only;
    it is not a CLI flag or self-attested field in a receipt. Simulation is
    explicitly labeled and never yields operational READY or a live alert.
    """
    source=source if _enum(source,('observed','simulation','unverified')) else 'unverified'
    if type(snapshot) is dict and snapshot.get('mode')=='simulate':source='simulation'
    if not validate_snapshot(snapshot) or not _int(wall_ms,1) or not _int(monotonic_ms,1):return _unavailable(source,'invalid_receipt')
    dw=wall_ms-snapshot['sampled_wall_ms'];dm=monotonic_ms-snapshot['sampled_monotonic_ms']
    if min(dw,dm)<0 or abs(dw-dm)>2000:return _unavailable(source,'clock_unverified')
    if snapshot['mode']=='simulate':source='simulation'
    elapsed=max(dw,dm)
    if elapsed>90_000:
        r=_unavailable(source,'stale_receipt');r.update(receipt='stale',sample_age_ms=elapsed,status='STATUS RECEIPT STALE / NOT VERIFIED READY');return r
    old=snapshot['layers'];ages=snapshot['layer_age_ms'];l={};a={}
    for k in DISPLAY_VALUES:l[k],a[k]=_available_value(old[k],ages[k],elapsed,DISPLAY_TTL[k])
    for k,kind in (('native_roles','native_role'),('guest_roles','guest_role')):
        l[k]={};a[k]={}
        for r in ROLES:l[k][r],a[k][r]=_available_value(old[k][r],ages[k][r],elapsed,TTL[kind])
    # Positive guest-owned state cannot survive an unavailable/stale receipt.
    # Independently observed native API timeout/unreachable/auth failure remains
    # visible; those negatives are not evidence of process death or safe idle.
    if l['guest']!='fresh':
        if l['core']=='owned':l['core']='unknown'
        l['guest_roles']={k:'unknown' if v=='bound' else v for k,v in l['guest_roles'].items()}
        if l['api']=='ready':l['api']='unknown'
        if l['visit']=='clear':l['visit']='unknown'
    if l['wsl_shell']=='unresponsive' or l['wsl_listed']=='stopped':
        if l['core']=='owned':l['core']='unknown'
        l['guest_roles']=dict.fromkeys(ROLES,'unknown')
        if l['api']=='ready':l['api']='unknown'
        if l['visit']=='clear':l['visit']='unknown'
    for k in ('branch','wsl_scope'):
        _,a[k]=_available_value('unknown',ages[k],elapsed,30_000)
    f=snapshot['failure_class'];phase=snapshot['phase'];reason=snapshot['reason'];current_receipt=elapsed<=30_000
    if f=='all_roles_lost_code43' and (a['branch'] is None or a['branch']>30_000):f='all_roles_lost';phase='unknown';reason='source_stale'
    if not _source_support(f,l) or not current_receipt:f='unknown';phase='unknown';reason='source_stale'
    p=_unknown_proof();a['verification']={}
    for k in PROOF_VALUES:
        value,total=_available_value(snapshot['verification'][k],ages['verification'][k],elapsed,PROOF_TTL[k]);a['verification'][k]=total
        if value in PROOF_VALUES[k]:p[k]=value
        elif k=='native_enumeration' and current_receipt and snapshot['verification'][k]=='pending':p[k]='pending'
    # Rebind proof expires at its oldest required owner/fence/guest sample,
    # not only at the newest receipt timestamp. No TTL renewal by serialization.
    deps=[a['fence'],a['guest'],a['wsl_shell'],a['core'],*[a['guest_roles'][k] for k in CHAIN]]
    if any(x is None or x>5000 for x in deps):
        for k in ('guest_rebind','hook','dark'):p[k]='unverified'
        if p['admission']=='handoff_only':p['admission']='unknown'
    if p['admission']=='observed_open' and (a['fence'] is None or a['fence']>5000 or f!='healthy'):p['admission']='unknown'
    if p['runtime']=='ready' and l['api']!='ready':p['runtime']='unknown'
    elif p['runtime']=='not_ready' and l['api'] not in ('unreachable','timeout','degraded','auth_failed'):p['runtime']='unknown'
    if p['admission']=='closed' and l['fence']!='closed':p['admission']='unknown'
    inc=dict(snapshot['incident']) if current_receipt and snapshot['incident'] is not None else None
    c=snapshot['recovery_completion'];completion=None
    if c is not None:completion={'kind':c['kind'],'age_ms':wall_ms-c['wall_ms'] if wall_ms>=c['wall_ms'] else None}
    completed_now=bool(c is not None and phase=='recovered' and c['sequence']==snapshot['sequence'] and c['wall_ms']==snapshot['sampled_wall_ms'])
    remote_maintenance=snapshot['remote_maintenance'] if current_receipt else None
    ready=bool(source=='observed' and f=='healthy' and inc is None and remote_maintenance is False
               and l['fence']!='closed' and l['observer_task']=='running' and p['runtime']=='ready'
               and (phase=='healthy' and reason=='healthy' or completed_now and reason=='recovered'))
    recovered=bool(ready and completed_now and c['kind'] in ('verified_handoff_open','reconciled_handoff_open'))
    headline=_headline(f,l,ready,recovered,phase,reason)
    if remote_maintenance is True:headline='REMOTE MAINTENANCE / '+headline if not headline.startswith('REMOTE MAINTENANCE') else headline
    severe=f not in ('healthy','unknown','guest_missing','guest_stale') or f=='guest_stale' and l['guest']=='timeout'
    severity='healthy' if ready else 'critical' if severe else 'warning'
    if source=='simulation':headline='SIMULATION / '+headline;severity='simulation';ready=False
    elif source!='observed':headline='UNVERIFIED / '+headline;severity='warning';ready=False
    if l['fence']=='closed' or reason=='remote_maintenance' or remote_maintenance is True:protected='fenced'
    elif l['visit']=='active':protected='active_visit'
    elif l['visit']=='urgent':protected='urgent_visit'
    elif reason=='protected_owner':protected='owner_clearance_unproved'
    else:protected='no_current_clearance' # even clear visit is not a lease/idle proof
    return {'v':1,'source':source,'receipt':'current' if current_receipt else 'stale','sample_age_ms':elapsed,
            'status':headline,'severity':severity,'ready':ready,'recovered':recovered,'failure_class':f,'phase':phase,'reason':reason,
            'layers':l,'layer_age_ms':a,'verification':p,'incident':inc,'remote_maintenance':remote_maintenance,'recovery_completion':completion,
            'native_enumeration_current':all(l['native_roles'][k]=='present' for k in CHAIN),
            'guest_binding_current':l['guest']=='fresh' and all(l['guest_roles'][k]=='bound' for k in CHAIN),
            'protected':protected,'maintenance_authority':False,'physical_acceptance':False}


def alert_transition(previous,current):
    """Pure recommendation, no scheduler or delivery. Unknown != recovered."""
    if not isinstance(current,dict) or current.get('source')!='observed':return None
    if not _enum(current.get('failure_class'),FAULTS) or not _enum(current.get('severity'),('healthy','critical','warning')):return None
    if type(current.get('ready')) is not bool or type(current.get('recovered')) is not bool:return None
    fields=('failure_class','severity','ready','recovered','protected','phase','reason')
    key=tuple(current.get(k) for k in fields)
    prior=(tuple(previous.get(k) for k in fields) if isinstance(previous,dict) and previous.get('source')=='observed' else None)
    if key==prior:return None
    if current['ready']:
        if prior is None or previous.get('ready') is True:return None
        return {'kind':'recovery_verified' if current['recovered'] else 'software_ready_observed','severity':'info','failure_class':'healthy'}
    # No alert for each polling age. Notify on new critical failure, meaningful
    # blocked/protected/recovery-stage transition, or loss of prior readiness.
    if current['severity']=='critical':kind='critical_fault'
    elif previous is not None and isinstance(previous,dict) and previous.get('ready') is True:kind='readiness_lost'
    else:kind='readiness_unverified'
    return {'kind':kind,'severity':current['severity'],'failure_class':current['failure_class']}


def render_text(view):
    """Compact native remote readback; fixed labels, actual enums, no ANSI needed."""
    l=view['layers'];a=view['layer_age_ms'];p=view['verification'];i=view['incident']
    def fact(k):return l[k]+(' (%ds)'%(a[k]//1000) if a[k] is not None else '')
    def roles(k):return '  '.join(r.upper()+':'+l[k][r]+(' (%ds)'%(a[k][r]//1000) if a[k][r] is not None else '') for r in ROLES)
    out=[view['status'],
        'HOST       '+fact('windows')+' | USBIPD '+fact('usbipd')+' | power '+fact('power'),
        'NATIVE     '+roles('native_roles'),
        'WSL        listed '+fact('wsl_listed')+' | shell '+fact('wsl_shell'),
        'GUEST      '+fact('guest')+' | owned core '+fact('core')+' | API '+fact('api'),
        'REBIND     '+roles('guest_roles'),
        'WATCHDOG   receipt '+fact('observer')+' | task '+fact('observer_task')+' | boot task '+fact('boot_task'),
        'PROTECTION visit '+fact('visit')+' | fence '+fact('fence')+' | lease '+fact('lease'),
        'RECOVERY   '+view['phase']+' / '+view['reason'],
        'MILESTONES native enumeration '+p['native_enumeration']+' | guest rebind '+p['guest_rebind'],
        'HANDOFF    hook '+p['hook']+' | dark '+p['dark']+' (current proof, not clearance)',
        'ADMISSION  '+p['admission']+' | runtime '+p['runtime']]
    if i is not None:out.append('LAST       attempts %d | %s | %s'%(i['attempts'],i['last_action'] or 'none',i['last_outcome'] or 'none'))
    c=view['recovery_completion']
    if c is not None:out.append('COMPLETION historical '+c['kind']+(' (%ds)'%(c['age_ms']//1000) if c['age_ms'] is not None else ' (clock unverified)'))
    out+=['Physical acceptance: '+PHYSICAL_SCOPE,'Read-only; no maintenance or recovery authorization.']
    return '\n'.join(out)+'\n'
