# Clinical headless host recovery: orchestration contract

This standalone next-wave package adds a layered, fail-closed policy and a durable **simulation** runner. It is not a new installed watchdog, an attached hardware controller or an unattended repair claim. Existing core/role/boot ownership and the separate host observer remain unchanged. The production guardian, its authority key, qualified physical inhibition, authenticated command channel and independent pre-boot power path are not commissioned by this package.

## What the evidence means

`HostEvidence` keeps Windows reachability, USB/IP daemon, native PnP branch/role identity, WSL listing vs actual shell response, guest receipt, guest roles, core ownership, API response, watchdog heartbeat/task, power and visit/maintenance observations separate. A missing guest response is not a stopped process or a cleared visit. A running WSL listing is not a responsive shell. Native enumeration is not USB/IP attachment, fresh guest ownership, current on-hook, actual dark write or application readiness. Missing, stale, previous, ambiguous, failed authorization and positive/negative observations have distinct meanings; each source has its own age. The layered receipt contains only closed safe fields, not private proofs or command arguments. A command exit code is never proof of recovery.

## Recovery ownership and fencing

- Actual existing Boot task must remain the sole core startup owner. Its exact identity, limited noninteractive startup context, retry bound and configured ownership are independently observed. No local keyboard, desktop login or redundant Windows task is required by the policy. Boot retry observation is not permission to start or replace that task. Cold-boot/pre-login behavior must be qualified on the real deployment separately.
- `host_orchestration.py` classifies current evidence, latches known active/urgent care across sample gaps and boot changes, and emits narrowly scoped plans only after three consistent observations spanning at least 30 seconds. An independently enrolled guardian must provide a fresh HMAC-authenticated `HostRecoveryLease`, with exact enrolled target, owner, generation, durable fence, incident, nonce and observations. A pure quarantine assessment does not mint authority; a mismatched or absent independent guardian fails closed.
- All native roles absent plus an exact uniquely enrolled upstream Code43 branch may justify **native enumeration only** if output behavior is independently qualified and durable quarantine proves no old guest output access, attach/egress/admission closed, exclusive dispatcher, no foreign users, no shares or claims, and no unresolved prior known active/urgent visit. Only this narrow quarantine can tolerate unknown current hook/visit/urgency. No fake cleanup/dark/on-hook values are accepted. A known unresolved protected owner blocks every recovery plan. Do not equate an AutoBind rule or software boolean with an actual native quarantine barrier.
- WSL recovery is a different action. It requires the exact dedicated enrolled distro, positive exclusive native client/owner proof, old ownership released, cleanup, independent fence, fresh actual safe hook and dark, no active/urgent care. A mere timeout or listing is inadequate. No forced/global distro or USB hub reset, blind retry, attach, application restart or output release is implemented here.
- Plan, independently refreshed signed reserve, atomic durable reservation, then a third strictly newer independently refreshed final preflight. The final authorization is bound to the exact evidence and sequence, not merely a timestamp. An intervening observation, expired lease or same-stamp changed content fails closed. One native and one WSL reservation per incident at most; three reservations across an observed 24-hour window. Ambiguous results require reconciliation, not repetition. Durable private journal and status use the existing bounded atomic store and lock; observe and simulation state cannot mix.
- Following enumeration, at least two fresh distinct native observations verify the exact expected branch/roles still quarantined and unattached. These observations authorize neither guest attach nor a cleared fence. New verified guest ownership, actual endpoints, fresh physical on-hook and full dark handoff must be independently observed. Rebind is not admission. Subsequent exact current externally authorized open and healthy confirmations are separate. The policy never opens the fence itself.

## Native service and host restart

`host_service_restart_guard.py` reads numeric `QueryServiceStatusEx` for the one named WSL service with `SC_MANAGER_CONNECT` and `SERVICE_QUERY_STATUS` access only. No `ControlService`, stop, start or force implementation is present. StopPending progress requires a strictly increasing checkpoint. Wait hints are capped at 10 seconds, a zero hint has only a 5-second no-progress grace, and the absolute bound is 45 seconds. Unknown or regressed samples never extend the bound; uncertain command outcome persists even if a later service state is observed. A production caller must isolate native queries in bounded independent workers; timeout is not permission to repeat.

A separate host-restart budget requires explicit authenticated user approval plus independently verified guardian, exact host/current boot/fence, positive current physical safety and old-owner cleanup, no foreign consumers or protected unresolved care, and a qualified independent pre-boot power/recovery route. Ordinary SSH/desktop connectivity is not that proof. Reservation consumes the one restart budget for the durable incident before any hypothetical dispatch. New process, observer epoch or OS boot, a lost reply and reuse of the approval cannot replenish it. A new boot is only a historical milestone; a separate pair of fresh postboot owner/health proofs is required and expires. No native reboot issuer, executor or key enrollment is included.

## Executable acceptance (not installation)

These six source files integrate with the existing private `healer_supervisor.py` store. Run focused tests from the project root using the existing Python environment:

```sh
umask 077
PYTHONDONTWRITEBYTECODE=1 python -B -m pytest -q -p no:cacheprovider tests/test_host_orchestration.py tests/test_host_service_restart_guard.py
```

To inspect the reproducible synthetic demonstrations, create two new empty owner-private directories and run:

```sh
umask 077
mkdir -m 700 /tmp/clinical-orchestration-demo /tmp/clinical-restart-demo
python -B deploy/clinical/host_orchestration_runner.py simulate --state-dir /tmp/clinical-orchestration-demo
python -B deploy/clinical/host_service_restart_guard.py simulate --state-dir /tmp/clinical-restart-demo
```

The first demonstrates a simulated native reservation, final preflight and enumeration, with guest/WSL still unavailable, no attach or admission. The second demonstrates one reserved synthetic restart, uncertain command outcome, a different boot observation, no replenished budget and no verified postboot readiness. Both receipts are explicitly simulation. Native SCM access is tested with a mocked DLL, not a live service. Keep private operational incidents and their source receipts outside public source/tests. No command, task installation, USB mutation, WSL reboot, host reboot or native guardian issuance is performed by these simulations.

## Before any unattended production activation

Qualify an independent trusted guardian and anti-replay durable state; protect all native attach/output/admission routes including pre-login startup; enroll exact branch/distro/roles and prove hardware output behavior, old-owner revocation and prior protected resolution without guessing physical safety; prove safe staged HID observation, actual current full dark output and new owner handoff; establish watchdog liveness independently of app/WSL; separately qualify the exact scheduler and cold/reboot/pre-login recovery path and explicit restart authorization. Integration must use the existing single authorized dispatcher. Until that is proven, use observation, simulation and human-approved narrow reconciliation only.
