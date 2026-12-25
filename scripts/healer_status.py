#!/usr/bin/env python3
"""Read one current, bounded supervisor receipt. Never probes/repairs the stand."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import time

RECEIPT_NAME = 'healer-status.json'
LIMIT = 64 * 1024
TTL_MS = 90_000
CLOCK_SKEW_MS = 2_000
MAX_INT = 2**63 - 1
PHASES = frozenset('healthy suspect blocked waiting planned verifying escalated unknown'.split())
REASONS = frozenset('''initial healthy insufficient_samples probe_stale clock_changed task_mismatch task_unavailable
wsl_unavailable owner_unproven service_absent api_unreachable api_degraded role_fault role_unknown protected_owner
lease_missing dispatcher_busy backoff plan_available attempt_pending awaiting_verification recovered attempt_budget
reconciliation_required ledger_invalid remote_maintenance'''.split())
ACTIONS = frozenset(('start_existing_boot', 'pnp_restart_exact_role'))
ACTION_ROLES = frozenset(('hid', 'lighting', 'audio', 'rfid'))
OUTCOMES = frozenset('planned simulated_ok simulated_failed simulated_uncertain recovered reconciled'.split())
ROLE_KEYS = ('hid', 'lighting', 'audio', 'capture', 'playback', 'rfid')
ROLE_VALUES = frozenset(('ready', 'failed', 'unknown', 'not_required'))
CHECKS = {
    'task': frozenset('running ready disabled mismatch unknown'.split()),
    'wsl': frozenset('running stopped unknown'.split()),
    'process': frozenset('owned absent foreign_or_unproven unknown'.split()),
    'api': frozenset('ready degraded unreachable auth_failed unknown'.split()),
    'safety': frozenset('protected unproven leased_idle'.split()),
}
TOP_FIELDS = frozenset('v supervisor_epoch sequence sampled_wall_ms sampled_monotonic_ms mode phase reason checks incident recent'.split())
INCIDENT_FIELDS = frozenset('ordinal started_wall_ms attempts last_action last_role last_outcome'.split())
RECENT_FIELDS = frozenset('sequence wall_ms monotonic_ms phase reason action role outcome'.split())


def _int(value, minimum=0):
    return type(value) is int and minimum <= value <= MAX_INT


def _choice(value, values, *, nullable=False):
    return (nullable and value is None) or (isinstance(value, str) and value in values)


def _obj(value, fields):
    return isinstance(value, dict) and set(value) == fields


def _action_tuple(action, role, outcome):
    return (_choice(action, ACTIONS, nullable=True) and _choice(role, ACTION_ROLES, nullable=True)
            and _choice(outcome, OUTCOMES, nullable=True))


def _safe_checks(value):
    if not _obj(value, set(CHECKS) | {'roles'}):
        return None
    if any(not _choice(value[name], allowed) for name, allowed in CHECKS.items()):
        return None
    roles = value['roles']
    if not _obj(roles, set(ROLE_KEYS)) or any(not _choice(roles[name], ROLE_VALUES) for name in ROLE_KEYS):
        return None
    return {**{name: value[name] for name in CHECKS}, 'roles': {name: roles[name] for name in ROLE_KEYS}}


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate field')
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError('nonfinite number')


def _unavailable(reason):
    return {'status': 'INACCESSIBLE', 'ready': False, 'mode': None, 'phase': None,
            'reason': reason, 'sample_age_s': None, 'checks': None, 'incident': None,
            'recent_count': None, 'last_transition': None, 'last_recorded_action': None,
            'physical_acceptance': False, 'observer_only': True}


def _age_ms(stamp, now):
    return (now-stamp) if stamp <= now else None


def validate(value):
    """Versioned closed receipt schema; never forward unrecognized values."""
    if (not _obj(value, TOP_FIELDS) or type(value['v']) is not int or value['v'] != 1
            or not isinstance(value['supervisor_epoch'], str)
            or re.fullmatch(r'[0-9a-fA-F]{16,64}', value['supervisor_epoch']) is None
            or not _int(value['sequence']) or not _int(value['sampled_wall_ms'], 1)
            or not _int(value['sampled_monotonic_ms'])
            or not _choice(value['mode'], {'observe','simulate'})
            or not _choice(value['phase'], PHASES) or not _choice(value['reason'], REASONS)):
        return False
    if _safe_checks(value['checks']) is None:
        return False
    incident = value['incident']
    if incident is not None and (not _obj(incident, INCIDENT_FIELDS)
            or not _int(incident['ordinal'], 1) or not _int(incident['started_wall_ms'], 1)
            or not _int(incident['attempts']) or not _action_tuple(incident['last_action'], incident['last_role'], incident['last_outcome'])):
        return False
    recent = value['recent']
    if not isinstance(recent,list) or len(recent)>32:
        return False
    prior = -1
    for row in recent:
        if (not _obj(row, RECENT_FIELDS) or not _int(row['sequence'])
                or not prior < row['sequence'] <= value['sequence']
                or not _int(row['wall_ms'],1) or not _int(row['monotonic_ms'])
                or not _choice(row['phase'],PHASES) or not _choice(row['reason'],REASONS)
                or not _action_tuple(row['action'], row['role'], row['outcome'])):
            return False
        prior = row['sequence']
    return True


def _service_verified(checks):
    # Optional identity is explicit, never inferred from unknown. Protected
    # owner is not an admission failure and a safe-to-repair lease is not proof
    # of service health. Successful planned actions do not participate here.
    roles=checks['roles']
    return (checks['task'] in ('running','ready') and checks['wsl']=='running'
            and checks['process']=='owned' and checks['api']=='ready'
            and all(roles[r]=='ready' for r in ROLE_KEYS if r!='rfid')
            and roles['rfid'] in ('ready','not_required'))


def project_status(value, *, wall_ms, monotonic_ms):
    if not validate(value):
        return _unavailable('invalid_status_receipt')
    if not _int(wall_ms,1) or not _int(monotonic_ms):
        return _unavailable('observer_clock_unavailable')
    w = _age_ms(value['sampled_wall_ms'],wall_ms)
    m = _age_ms(value['sampled_monotonic_ms'],monotonic_ms)
    if w is None or m is None or abs(w-m)>CLOCK_SKEW_MS:
        return _unavailable('clock_domain_unverified')
    if max(w,m)>TTL_MS:
        return _unavailable('stale_status_receipt')
    mode,phase,reason = (value[k] for k in ('mode','phase','reason'))
    checks=_safe_checks(value['checks'])
    ready = (mode=='observe' and phase=='healthy' and reason in ('healthy','recovered')
             and _service_verified(checks))
    if mode=='simulate':
        label = 'SIMULATED / '+phase.upper()
    elif reason=='remote_maintenance' and phase=='blocked':
        label = 'REMOTE MAINTENANCE'
    elif ready:
        label = 'READY (verified observation)'
    elif phase=='healthy':
        # Never use a healthy headline to override incomplete checks.
        label = 'INACCESSIBLE / readiness unverified'
    elif reason=='protected_owner':
        label = 'PROTECTED / recovery blocked'
    elif phase=='verifying':
        label = 'RECOVERY / verifying observations'
    elif phase=='waiting':
        label = 'RECOVERY / waiting'
    elif phase=='planned':
        label = 'RECOVERY PLAN / not executed'
    elif phase in ('suspect','unknown','blocked') and checks['api'] in ('unreachable','auth_failed','unknown'):
        label = 'INACCESSIBLE / '+phase
    elif phase=='suspect':
        label = 'ATTENTION / observing'
    elif phase=='escalated':
        label = 'ATTENTION / escalated'
    elif phase=='blocked':
        label = 'ATTENTION / recovery blocked'
    else:
        label = 'INACCESSIBLE / current readiness unknown'
    incident=None
    if value['incident'] is not None:
        item=value['incident'];elapsed=_age_ms(item['started_wall_ms'],wall_ms)
        incident={'ordinal':item['ordinal'], 'age_s':round(elapsed/1000,1) if elapsed is not None else None,
                  'attempts':item['attempts'],'last_action':item['last_action'],
                  'last_role':item['last_role'],'last_outcome':item['last_outcome']}
    # The supervisor owns incident recording. A reader never appends events,
    # overwrites a ledger or exposes the raw epoch/timestamps or private journal.
    last=None
    if value['recent']:
        item=value['recent'][-1]
        last={k:item[k] for k in ('phase','reason','action','role','outcome')}
    action_record=None
    if incident is not None and incident['last_action'] is not None:
        action_record={k:incident['last_'+k] for k in ('action','role','outcome')}
    else:
        item=next((x for x in reversed(value['recent']) if x['action'] is not None),None)
        if item is not None:action_record={k:item[k] for k in ('action','role','outcome')}
    return {'status':label,'ready':ready,'mode':mode,'phase':phase,'reason':reason,
            'sample_age_s':round(max(w,m)/1000,1),'checks':checks,'incident':incident,
            'recent_count':len(value['recent']),'last_transition':last,'last_recorded_action':action_record,
            'physical_acceptance':False,'observer_only':True}


def _reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400))


def _check_private(info, *, directory=False):
    correct = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not correct or _reparse(info):
        raise OSError('not a direct receipt object')
    # Linux/WSL file owner and permissions. On Windows the supervisor-selected
    # single-account directory is an installation prerequisite; this reader
    # neither creates it nor alters ACLs, and refuses links/reparse objects.
    if os.name=='posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise OSError('receipt not private')


def _read_current(path):
    """One direct regular file, bounded bytes, no links and no private journal."""
    path=Path(path).absolute()
    if path.name != RECEIPT_NAME or path.parent.resolve(strict=True)!=path.parent:
        raise OSError('unexpected receipt selection')
    flags=os.O_RDONLY | getattr(os,'O_CLOEXEC',0) | getattr(os,'O_NOINHERIT',0) | getattr(os,'O_BINARY',0) | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0)
    directory=None;fd=None
    try:
        if os.name=='posix':
            directory=os.open(path.parent,os.O_RDONLY | getattr(os,'O_DIRECTORY',0) | getattr(os,'O_CLOEXEC',0) | getattr(os,'O_NOFOLLOW',0))
            _check_private(os.fstat(directory),directory=True)
            before=os.stat(RECEIPT_NAME,dir_fd=directory,follow_symlinks=False)
            _check_private(before)
            fd=os.open(RECEIPT_NAME,flags,dir_fd=directory)
        else:
            _check_private(path.parent.lstat(),directory=True)
            before=path.lstat();_check_private(before);fd=os.open(path,flags)
        info=os.fstat(fd);_check_private(info)
        same=lambda a,b:(a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns)==(b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns)
        if not same(before,info) or not 1<=info.st_size<=LIMIT:
            raise OSError('receipt changed or exceeds bound')
        data=bytearray()
        while len(data)<=LIMIT:
            chunk=os.read(fd,min(8192,LIMIT+1-len(data)))
            if not chunk:break
            data.extend(chunk)
        current=os.stat(RECEIPT_NAME,dir_fd=directory,follow_symlinks=False) if directory is not None else path.lstat()
        if len(data)!=info.st_size or len(data)>LIMIT or not same(info,os.fstat(fd)) or not same(info,current) or _reparse(current):
            raise OSError('receipt changed during read')
        return json.loads(bytes(data).decode('utf-8'),object_pairs_hook=_no_duplicate_keys,parse_constant=_invalid_constant)
    finally:
        if fd is not None:os.close(fd)
        if directory is not None:os.close(directory)


def read_status(path, *, wall_ms=None, monotonic_ms=None):
    try:
        value=_read_current(path)
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
        return _unavailable('receipt_unavailable_or_invalid')
    return project_status(value,wall_ms=time.time_ns()//1_000_000 if wall_ms is None else wall_ms,
                          monotonic_ms=time.monotonic_ns()//1_000_000 if monotonic_ms is None else monotonic_ms)


def format_status(view):
    rows=['MISHKA HEALER  |  '+view['status'],
          'Mode: '+(view['mode'] or 'unknown')+'   reason: '+view['reason']]
    age=view['sample_age_s'];rows.append('Supervisor sample: '+('unknown' if age is None else f'{age:.1f}s ago')+'  |  read-only status')
    checks=view['checks']
    if checks is not None:
        rows.append('Task '+checks['task']+'  WSL '+checks['wsl']+'  owner '+checks['process']+'  API '+checks['api'])
        rows.append('HID '+checks['roles']['hid']+'  light '+checks['roles']['lighting']+'  audio '+checks['roles']['audio'])
        rows.append('Capture '+checks['roles']['capture']+'  playback '+checks['roles']['playback']+'  RFID '+checks['roles']['rfid'])
        rows.append('Safety lease: '+checks['safety'])
    item=view['incident']
    if item is not None:
        age=item['age_s'];rows.append('Incident '+str(item['ordinal'])+'  elapsed '+('unknown' if age is None else f'{age:.1f}s')+'  attempts '+str(item['attempts']))
    action=view['last_recorded_action']
    if action is not None:
        rows.append('Last recorded action: '+action['action']+'  role '+(action['role'] or 'none')+'  '+(action['outcome'] or 'not verified'))
    if view['last_transition'] is not None:
        event=view['last_transition'];rows.append('Last transition: '+event['phase']+' / '+event['reason']+'  retained '+str(view['recent_count']))
    rows.append('No operation is sent by this viewer. Ready is host-side observation, not acoustic or LED acceptance.')
    return '\n'.join(rows)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt',required=True,type=Path,help='the supervisor-selected private directory/healer-status.json')
    p.add_argument('--json',action='store_true',help='safe projected status only, not the raw receipt/journal')
    a=p.parse_args(argv);v=read_status(a.receipt);print(json.dumps(v,ensure_ascii=True) if a.json else format_status(v))
    return 0 if v['ready'] else 2


if __name__=='__main__':
    raise SystemExit(main())
