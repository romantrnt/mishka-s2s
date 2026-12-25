"""Read-only safe display of host_service_restart_guard projections.
No SCM control, restart, retry, lease, scheduling, network or file I/O. A
receipt is not authority. Caller must attest the native readback and use its
same clock domain; simulation is explicitly labeled.
"""
from __future__ import annotations

SCM_STATES=('unknown','stopped','start_pending','stop_pending','running','continue_pending','pause_pending','paused')
SCM_PHASES=('unknown','observed','stop_pending','no_progress_signal','stalled','reconciliation_required')
RESTART_PHASES=('not_reserved','reserved','blocked_after_reservation','simulated_dispatched','uncertain','new_boot_observed','verified_postboot')
SCM_KEYS=('v','mode','sampled_wall_ms','sampled_monotonic_ms','service','state','checkpoint','wait_hint_ms','win32_exit','service_exit','phase','operation_uncertain','pending_elapsed_ms','absolute_limit_ms','automatic_retry_allowed','force_allowed','start_authorized')
RESTART_KEYS=('v','mode','sampled_wall_ms','sampled_monotonic_ms','approval_required','budget_spent','repeat_allowed','phase','new_boot_observed','postboot_verified','actual_restart_executor')
MAX=(1<<53)-1;TTL_MS=30_000;ABSOLUTE_MS=45_000


def _enum(x,xs):return type(x) is str and x in xs

def _obj(x,keys):return type(x) is dict and set(x)==set(keys)

def _int(x,lo=0,hi=MAX):return type(x) is int and lo<=x<=hi

def _source(x):return x if _enum(x,('observed','simulation','unverified')) else 'unverified'


def _age(s,w,m):
    if not (_int(w,1) and _int(m,1) and _int(s['sampled_wall_ms'],1) and _int(s['sampled_monotonic_ms'],1)):return None
    a=w-s['sampled_wall_ms'];b=m-s['sampled_monotonic_ms']
    return max(a,b) if min(a,b)>=0 and abs(a-b)<=2000 else None


def _heading(s,source):return ('SIMULATION / ' if source=='simulation' else 'UNVERIFIED / ' if source!='observed' else '')+s


def _unknown_service(source):
    return {'v':1,'kind':'wsl_service','source':source,'receipt':'unproven','age_ms':None,'status':_heading('SCM STATUS UNAVAILABLE',source),
            'state':'unknown','phase':'unknown','checkpoint':None,'wait_hint_ms':None,'win32_exit':None,'service_exit':None,'pending_elapsed_ms':None,'absolute_limit_ms':ABSOLUTE_MS,'operation_uncertain':None,
            'ready':False,'automatic_retry_allowed':False,'force_allowed':False,'start_authorized':False,'restarted':False}


def project_service_status(s,*,wall_ms,monotonic_ms,source='unverified'):
    source=_source(source);r=_unknown_service(source)
    if not (_obj(s,SCM_KEYS) and type(s['v']) is int and s['v']==1 and s['mode']=='observe' and s['service']=='wsl_service'
            and _enum(s['state'],SCM_STATES) and _enum(s['phase'],SCM_PHASES)
            and type(s['operation_uncertain']) is bool and type(s['absolute_limit_ms']) is int and s['absolute_limit_ms']==ABSOLUTE_MS
            and all(s[k] is False for k in ('automatic_retry_allowed','force_allowed','start_authorized'))
            and all(s[k] is None or _int(s[k],0,0xffffffff) for k in ('checkpoint','wait_hint_ms','win32_exit','service_exit'))
            and (s['pending_elapsed_ms'] is None or _int(s['pending_elapsed_ms']))):return r
    a=_age(s,wall_ms,monotonic_ms)
    if a is None:return r
    if a>TTL_MS:
        return {**r,'receipt':'stale','age_ms':a,'status':_heading('SCM RECEIPT STALE / CURRENT STATE UNKNOWN',source),
                'last_observed_state':s['state'],'last_observed_phase':s['phase'],'last_operation_uncertain':s['operation_uncertain']}
    state=s['state'];phase=s['phase'];pending=s['pending_elapsed_ms']
    if state=='unknown':head='SCM QUERY UNAVAILABLE'
    elif state=='stop_pending':
        if phase=='stalled':head='WSLSERVICE STOP_PENDING / ABSOLUTE BOUND REACHED' if pending is not None and pending>=ABSOLUTE_MS else 'WSLSERVICE STOP_PENDING / NO PROGRESS WITHIN BOUND'
        elif phase=='no_progress_signal':head='WSLSERVICE STOP_PENDING / NO PROGRESS SIGNAL'
        else:head='WSLSERVICE STOP_PENDING / STOP NOT CONFIRMED'
    elif state=='stopped':head='WSLSERVICE STOPPED OBSERVED / NO START AUTHORITY'
    elif state=='running':head='WSLSERVICE RUNNING OBSERVED / NOT PROOF OF RESTART'
    else:head='WSLSERVICE '+state.upper()+' OBSERVED / NO READY CLAIM'
    if s['operation_uncertain'] or phase=='reconciliation_required':head+=' / OPERATION UNRECONCILED'
    # Pending duration is actual at receipt, not extrapolated when no later
    # readback exists. No successful stop/start/restart is inferred.
    return {**r,'receipt':'current','age_ms':a,'status':_heading(head,source),
            **{k:s[k] for k in ('state','phase','checkpoint','wait_hint_ms','win32_exit','service_exit','pending_elapsed_ms','operation_uncertain')}}


def _unknown_restart(source):
    return {'v':1,'kind':'host_restart','source':source,'receipt':'unproven','age_ms':None,'status':_heading('HOST RESTART STATUS UNAVAILABLE',source),
            'phase':'unknown','budget_spent':None,'new_boot_observed':None,'postboot_verified':None,'approval_required':True,
            'ready':False,'repeat_allowed':False,'actual_restart_executor':False,'recovery_authorized':False,'physical_acceptance':False}


def project_restart_status(s,*,wall_ms,monotonic_ms,source='unverified'):
    source=_source(source)
    if type(s) is dict and s.get('mode')=='simulate':source='simulation'
    r=_unknown_restart(source)
    if not (_obj(s,RESTART_KEYS) and type(s['v']) is int and s['v']==1 and _enum(s['mode'],('observe','simulate'))
            and _enum(s['phase'],RESTART_PHASES) and s['approval_required'] is True and s['repeat_allowed'] is False
            and s['actual_restart_executor'] is False and all(type(s[k]) is bool for k in ('budget_spent','new_boot_observed','postboot_verified'))
            and s['budget_spent']==(s['phase']!='not_reserved')
            and (s['new_boot_observed'] if s['phase'] in ('new_boot_observed','verified_postboot') else not s['new_boot_observed'] or s['phase']=='uncertain')
            and (not s['postboot_verified'] or s['phase']=='verified_postboot')):return r
    if s['mode']=='simulate':source='simulation';r=_unknown_restart(source)
    a=_age(s,wall_ms,monotonic_ms)
    if a is None:return r
    if a>TTL_MS:
        # Prior budget expenditure is historical only; stale receipt cannot
        # imply a new budget or a new current boot/owner/ready observation.
        return {**r,'receipt':'stale','age_ms':a,'status':_heading('HOST RESTART RECEIPT STALE / CURRENT OUTCOME UNKNOWN',source),
                'last_budget_spent':s['budget_spent'],'last_observed_phase':s['phase']}
    # Guard v1 does not expose per-proof age. Its positive current postboot
    # proof is safe at the exact source sample only, not for the display TTL.
    current_proof=bool(s['postboot_verified'] and a==0)
    head={'not_reserved':'HOST RESTART NOT RESERVED / EXPLICIT APPROVAL REQUIRED',
          'reserved':'HOST RESTART RESERVED / BUDGET SPENT, DISPATCH NOT PROVEN',
          'blocked_after_reservation':'HOST RESTART BLOCKED AFTER RESERVATION / BUDGET SPENT',
          'simulated_dispatched':'SIMULATED HOST RESTART DISPATCH / NOT ACTUAL REBOOT',
          'uncertain':'HOST RESTART OUTCOME UNCERTAIN / PRIOR BOOT MILESTONE, BUDGET SPENT, DO NOT REPEAT' if s['new_boot_observed'] else 'HOST RESTART OUTCOME UNCERTAIN / BUDGET SPENT, DO NOT REPEAT',
          'new_boot_observed':'DIFFERENT HOST BOOT OBSERVED / ORIGIN AND POSTBOOT READINESS UNPROVEN',
          'verified_postboot':'CURRENT POSTBOOT OWNER/HEALTH PROOF OBSERVED / CLINICAL READINESS SEPARATE' if current_proof else 'INCIDENT POSTBOOT PROOF RECORDED / CURRENT POSTBOOT UNVERIFIED'}[s['phase']]
    return {**r,'receipt':'current','age_ms':a,'status':_heading(head,source),
            **{k:s[k] for k in ('phase','budget_spent','new_boot_observed')},'postboot_verified':current_proof}


def render_service_status(v):
    rows=[v['status']]
    if v['receipt']=='current':
        rows.append('SCM state %s / checkpoint %s / wait hint %s ms / native exit %s / service exit %s'%(v['state'],v['checkpoint'],v['wait_hint_ms'],v['win32_exit'],v['service_exit']))
        if v['pending_elapsed_ms'] is not None:rows.append('Observed pending at sample: %dms / absolute %dms; do not extend/retry from this view.'%(v['pending_elapsed_ms'],v['absolute_limit_ms']))
    elif 'last_observed_state' in v:rows.append('Last observation only: '+v['last_observed_state']+' / '+v['last_observed_phase'])
    rows.append('No completed restart, automatic retry, force, start or readiness authority.')
    return '\n'.join(rows)+'\n'


def render_restart_status(v):
    rows=[v['status']]
    if v['receipt']=='current':rows.append('Incident budget spent: '+str(v['budget_spent']).lower()+' | different boot observed: '+str(v['new_boot_observed']).lower()+' | current postboot proof: '+str(v['postboot_verified']).lower())
    elif 'last_budget_spent' in v:rows.append('Last receipt only: budget spent '+str(v['last_budget_spent']).lower()+' / '+v['last_observed_phase'])
    rows.append('No repeat, live executor, current readiness or cold-boot/pre-login guarantee.')
    return '\n'.join(rows)+'\n'


def recovery_transition_alert(previous,current):
    """Pure closed recommendation for SCM/reboot evidence changes; never send."""
    if not isinstance(current,dict) or current.get('source')!='observed':return None
    kind=current.get('kind');receipt=current.get('receipt');phase=current.get('phase')
    if not _enum(receipt,('current','stale','unproven')):return None
    old=previous if isinstance(previous,dict) and previous.get('kind')==kind and previous.get('source')=='observed' else None
    if kind=='wsl_service':
        if not _enum(phase,SCM_PHASES) or not _enum(current.get('state'),SCM_STATES):return None
        keys=('receipt','phase','state','operation_uncertain')
        if old is not None and all(old.get(k)==current.get(k) for k in keys):return None
        if receipt!='current':return {'kind':'scm_state_unverified','severity':'warning'} if old and old.get('receipt')=='current' else None
        if phase=='stalled':return {'kind':'scm_stop_not_confirmed','severity':'critical'}
        if current.get('operation_uncertain') is True or phase=='reconciliation_required':return {'kind':'service_operation_unreconciled','severity':'warning'}
        if current.get('state')=='stopped' and old and old.get('state')=='stop_pending':return {'kind':'scm_stopped_observed','severity':'info'}
    elif kind=='host_restart':
        if not _enum(phase,('unknown',*RESTART_PHASES)):return None
        keys=('receipt','phase','budget_spent','new_boot_observed','postboot_verified')
        if old is not None and all(old.get(k)==current.get(k) for k in keys):return None
        if receipt!='current':return {'kind':'host_restart_outcome_unverified','severity':'warning'} if old and old.get('receipt')=='current' else None
        if phase in ('uncertain','blocked_after_reservation'):return {'kind':'host_restart_outcome_uncertain','severity':'critical'}
        if phase=='new_boot_observed':return {'kind':'different_boot_observed','severity':'info'}
        if phase=='verified_postboot' and current.get('postboot_verified') is True:return {'kind':'postboot_owner_health_proof_observed','severity':'info'}
    return None
