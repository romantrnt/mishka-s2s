# MISHKA recovery status (read-only)

Separate observer for the sole recovery-policy owner. This is not a second USB dispatcher, watchdog, command channel, startup task or an installation. The existing supervisor writes one atomic, bounded `healer-status.json` in its explicitly selected private host directory; the private incident journal remains owned by that supervisor and is never read by this tool.

On the same host/clock domain and as the authorized account, once the supervisor is actually running:

```sh
python3 scripts/healer_status.py --receipt <selected-private-dir>/healer-status.json
```

`--json` emits only the allowlisted projected status. Exit 0 means a **fresh verified host-side ready observation**; 2 means all other states. It never sends any request to the stand, reads a device, launches a process, rotates logs, acquires a maintenance lease, retries a role, or changes the receipt. Don't point it at old backups/journals or another machine's clock.

- **READY (verified observation)**: current owner/policy observation in observe mode, matching schema, both current wall and monotonic sample ages within 90 seconds, owned process, ready API, required role observations all ready. RFID must be `ready` or explicitly `not_required`. A protected active owner does not grant permission to repair. This is not acoustic, optical, firmware or clinical production acceptance.
- **RECOVERY / waiting or verifying**: supervisor policy is checking observations, not proof a device command succeeded. **RECOVERY PLAN / not executed** is a plan only. In this observe/simulate-only implementation every simulate state is labelled SIMULATED and is never READY.
- **REMOTE MAINTENANCE**: explicit current maintenance marker reported by the sole supervisor, not inferred from disconnection, protected owner, lack of lease or failure.
- **INACCESSIBLE**: no current trusted receipt, stale/invalid/oversize/link, mismatched host clock domain, or current access/ready checks unavailable. A cached archive and a successful attach/maintenance command cannot supply readiness. No instruction to staff to unplug or manipulate hardware follows from this status alone.

Current incident: ordinal, elapsed observation age, number of attempts and the last recorded **role / closed action / closed outcome only**. If the incident has closed, its latest recorded action can remain visible from the supervisor's bounded history, without asserting a real repair was sent. The writer owns real transition sequence and the bounded recent-32 history. One reader refresh cannot create, advance, retry or close an incident. Historical rows may belong to a prior supervisor epoch or pre-clock-rewind; the latest receipt's two clocks alone govern freshness. Epoch, raw time, paths, hardware identities, command arguments, process IDs, stdout, arbitrary exception strings, credentials and session/person content do not reach the operator output. On POSIX this reader requires an owned private directory and file; on Windows a private selected directory with appropriate ACLs is a supervisor installation prerequisite (viewer refuses reparse objects and does not change ACLs). No installation has been made by this source.

Engineering `usb_host_recovery.attention` is an independent passive projection of the existing host helper. It raises a role-only attention after the helper reports repeated genuine failures. “Host attached / guest missing” is **not** guest readiness, and optional RFID is marked optional. A stale archive must not reassert old attention as current hardware.
