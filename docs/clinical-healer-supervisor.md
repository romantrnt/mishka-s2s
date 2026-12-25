# Clinical outer watchdog: executable observe + simulated recovery

This is an isolated source candidate, not an installed recovery service. The real
Clinical owner remains the existing Windows scheduled task
`MISHKA-Clinical-Boot`, on the enrolled WSL distribution/user/checkout. The
existing in-process `HostAttachRecovery` remains the only USB/IP dispatcher.
There is no second auto-attach loop, no kill/restart of the Clinical process,
no PnP command execution, no hub reset, no WSL start/reboot, and no installation
operation in these files.

## Actual data path

- Windows `watch-host` is a standard Python host process independent of the
  desk UI and Clinical API. Every 30 s it queries the existing Boot task
  XML/state using `schtasks /query` and the running distribution list using
  `wsl --list --running --quiet`. Commands are fixed, non-shell, individually
  bounded by 4 s. The exact enrolled raw XML SHA must match before task state
  is trusted; a second read detects replacement during the probe. The actual
  known Boot action is
  `-d Ubuntu-24.04 -u server -- /home/server/mishka-clinical/.venv/bin/python -B /home/server/mishka-clinical/deploy/clinical/boot.py run`;
  task S4U, one action, IgnoreNew are required. Reviewed older direct Python3
  boot shapes are allowed only with their own exact enrolled XML digest.
  Host monitoring never calls `wsl --exec` (which can boot a stopped guest).
- In the **already running** WSL installation, `watch-guest` launches a
  separate diagnostic child at a 20 s cadence, bounded to 12 s. It uses
  existing `boot.profile()` and `boot._story_owner_id()`, proving the
  canonical checkout, exact process start ticks, network namespace and listener
  before, between and after its two read-only requests to 127.0.0.1:18025:
  `/live` and `/stand/health`. It never calls `/ready`, which may update
  the lifecycle. Redirects/proxies are disabled, each request times out after
  2 s, and response size is bounded. The full Stand credential stays local to
  the WSL diagnostic process. No transcript, audio, clinical identifiers, API
  body, serial IDs or credentials are retained or printed. A narrow, read-only
  PID/boot exclusion/listener absence probe is diagnostic only, never restart
  authorization. A digest joins Linux boot ID and existing listener owner
  tuple; the public receipt never contains the digest or PID.
- The guest publisher can write an explicitly selected owner-private directory
  or publish fixed-schema NDJSON to stdout. `ingest-guest` consumes only an
  existing approved private local stdin pipe, validates bounded diagnostic
  frames, and writes the private latest receipt. **No transport is created**
  here. Deployment must arrange that existing owner-controlled channel, or an
  already approved private shared directory with valid ownership/ACLs; do not
  add a second USB owner or launch WSL just to probe it. Missing/stale/duplicate
  guest receipts are unknown and escalate; they cannot indefinitely advertise
  READY. The 45 s guest receipt maximum age is evaluated on the host's wall
  clock. Publisher origin and sequence fence duplicates; clock jumps never
  give recovery credit.
- Host publishes `healer-status.json` atomically, alongside the private
  journal. The desktop viewer reads this file; no new HTTP interface or
  recovery poller. Status expires after 90 s at the consumer, with host wall
  and monotonic clock age checks. The host supervisor epoch is a process
  incarnation token, not a purported Windows physical boot identifier.
  Recent history has at most 32 safe transition records; it may span epochs.
  Role values include independent capture/playback and RFID. A positive
  physical observation is not proof of light optics/audio audibility.
  The authenticated Clinical USB producer omits its managed-Max-specific
  `software_runtime_usable` and `identity` fields for guest-only mode.
  The observer accepts that precise compatibility contract only with current
  ready status (which includes runtime admission), physical/phone ready,
  exact matching guest-only config and all required USB/HID/light/duplex
  observations ready. Explicit false, null or malformed evidence never bypasses
  admission. The actual producer's guest-only configuration establishes RFID
  as not required (including a present reader without an identity provider);
  ambiguous/interface/endpoint faults remain visible. A managed identity
  profile (max_json) retains actual RFID failure/unknown; API readiness alone
  is neither identity readiness nor production acceptance. The legacy
  `--rfid-not-required` hint cannot override the authenticated configuration
  or make an actually unresolved required reader ready.

## Policy and safety

First failure opens a durable incident. Three fresh same-fault samples spanning
at least 30 s are required before an advisory recovery can be considered.
In observe mode no real lease or repair command can enter the runner.
The policy only allows these *types* of future action:

1. `pnp_restart_exact_role`: exact single role, exact enrolled PnP target,
   current owner and generation, existing dispatcher's exhausted role-specific
   path and no other recovery in flight. No generic VID/PID/device-id search
   authorizes a restart. No global/hub/force action.
2. `start_existing_boot`: existing enrolled Boot task Ready, WSL running,
   independent positive proof of no competing process/listener/lock AND
   independently held hardware-safety/ownership interlock. It is not a stop,
   restart or force operation. The current diagnostic absence check alone
   cannot give that proof. Hung core, absent unverified owner, unknown hook,
   uncertain urgent/visit, or unavailable external interlock are **blocked or
   escalated**, never blindly restarted.

`RecoveryLease` binds action/role, target digest, owner key, generation,
incident, nonce/current host epoch, positive verified physical on-hook with
fresh timestamp, active visit and urgent explicitly false, current maintenance
fence held, cleanup complete, fault generation revoked. It expires in at most
5 s. A second independently fresh exact preflight is required before reserving.
`signed_lease/authenticated_lease` provide HMAC-SHA256 wire verification;
`dispatcher_plan/dispatcher_reserve` are the future pure advisory seams. The
key must be held only by the **existing trusted dispatcher**, not in a public
receipt. Authenticated bytes do not themselves acquire the real runtime lock
or prove physical conditions. Those production issuer/fence/ACL integrations
do not exist in this isolated deliverable. This runner cannot execute actual
recovery even with a valid synthetic witness. Do not turn the simulation seam
into a real arbitrary command executor.

The separate role helper's actual `RoleHealer.plan` /
`HostAttachRecovery.plan_role_recovery` must attest the exact same enrolled
role and current dispatcher epoch, dedicated/isolated physical instance and
topology. USB/IP can have an absent original PnP instance and a present
per-device stub: only the exact separately enrolled and currently attested
full stub instance ID, original-to-stub claim and parent
location/fingerprint may qualify (never generic stub VID/PID). After a role action, exact guest rebind and new generation/dark proof
remain that dispatcher's authority. A candidate receipt or a successful OS
command never confers physical service readiness. Outer supervisor decisions
are advisory, not a parallel USB recovery owner.

Limits: **3 attempts per incident**, backoff 30/120/600 s, 120 s verification
window after simulated success, and at most **6 reservations per 24 h of
verified observed host-monotonic time** across recovered/flapping incidents.
Civil clock jumps, long gaps, process/reboot epoch changes give no cooldown
credit; a new epoch imposes a conservative 600 s floor on an open incident.
There must be two new healthy samples at least 2 s apart to close an incident.
That closure reflects current observed health, not causal proof that a command
fixed hardware. Pending/unconfirmed action after process loss is an explicit
reconciliation barrier, never replay. Uncertain execution escalates. Protected
owner and remote maintenance are distinct. A current canonical idle/down
display is not physical on-hook proof. A read-only process never infers
`active_visit=False` or `urgent=False` from an idle label.

`healer-journal.json` is bounded, mode-separated, one writer locked, fsync
then atomic replace (directory fsync on POSIX). Reservation is persisted before
the simulated executor and before the safe status projection. Unexpected
write/ledger/schema errors stop with a fixed message, never reset the budget.
Missing journal beside an old status is denied; explicit operator-controlled
reset of both files is not part of this source. In Windows, the storage
location must have reviewed owner-private native ACLs; POSIX checks UID,
private modes, regular no-link files and directory path. Do not enroll a
shared/temp/untrusted Windows path. No operational credential is in either
file. Remote maintenance is an explicit observation-only state, not inferred.

## Safe enrollment / activation (not performed)

1. Review exact installed Boot task target/principal/settings and pin the raw
   XML SHA256; if it differs or cannot be read, report mismatch. Verify actual
   owner against the intended Clinical checkout; do not target the older
   archived releases. Set aside owner-private locations for guest/host receipts
   and journal, not the existing application `.env` or observer profile.
2. In an **already running, independently supervised** WSL guest, after source
   integration with existing `boot.py`, use one diagnostic publisher:
   `python3 -B deploy/clinical/healer_supervisor.py watch-guest --receipt-dir <private-existing-dir>`
   or `watch-guest --stdout` on an existing private local owner-controlled pipe.
   The receiver on Windows uses
   `python -B healer_supervisor.py ingest-guest --receipt-dir <private-existing-dir>`.
   Existing channel/ACL and WSL service lifecycle must be provisioned and tested
   separately; this package neither assumes nor installs the channel.
3. On the Windows Clinical host, run the **read-only** observer:
   `python -B healer_supervisor.py watch-host --state-dir <private-existing-dir> --guest-dir <private-existing-dir> --task-xml-sha256 <64-lowercase-hex>`
   Add `--once` to validate one sample. A single sample is not READY. For
   deliberate maintenance add `--remote-maintenance`. A separate reviewed
   observe-only scheduler task may later run the exact same command with the
   established host account, IgnoreNew/no competing instance, no elevation or
   ExecutionPolicy change. The Boot task is unchanged; the proposed monitor
   never starts/stops it. No task install is implemented or authorized here.
4. Only after separately verified actual host-role enrollment, independently
   current physical on-hook/dark/visit/urgent and maintenance ownership fencing
   (including when core is unreachable), can the sole dispatcher issue short
   authenticated leases. Test duplicate/reboot/unknown/fault paths and actual
   exact rebind before contemplating any mutating executor. Until then this
   executable suite is an observer and simulation, **not an autonomous
   installed auto-repair**. In the current unknown hardware state a remote
   engineer/operator must handle escalation. No physical safety claim.

## Reproduce isolated proof

From the repository root with Python and pytest:
`python -B -m pytest -q -p no:cacheprovider tests/test_healer_supervisor.py`.
For the actual HTTP fixture, use a dedicated isolated network namespace (e.g.
bwrap --unshare-all) with only loopback, set MISHKA_HEALER_ISOLATED=1 and
MISHKA_HEALER_ORIGIN_NETNS to the originating namespace dev:inode, and run
`python -B tests/fixtures/healer_loopback_probe.py` with repository PYTHONPATH.
The fixture binds 127.0.0.1:18025 **only** after checking namespace differs
and no other network interface is visible. No real stand or external network.

For the executable demonstration, create a new *private* 0700 directory and
`python -B deploy/clinical/healer_supervisor.py simulate --state-dir <blank-private-dir>`.
This records a synthetic lighting failure, writes the pending action before
simulated success and verifies two subsequent synthetic healthy observations.
The sample is mode simulate and uses fixed test timestamps; it is not READY
at the current host clock, and a current viewer must mark it accordingly.
No audio playback, hardware commands, real mutation, or production profile.
