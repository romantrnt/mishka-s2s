# Clinical USB healer prototype (observe + simulation only)

This isolated second-wave module does not change Clinical admission or create a
second USB watcher. The deployed five-second USB monitor remains the owner.
The safe existing attach/retry path still handles uniquely recognized, approved,
shared, detached roles. No live PnP restart, detach, bind, WSL restart, port/hub
power cycle, service restart or scheduled task is performed by this prototype.

## What is executable now

* `HostAttachRecovery.snapshot()` keeps its existing fields. Three consecutive
  completed, unchanged role failures add optional `attention` with an enumerated
  cause, count, age and whether the role is required. This is diagnostic only,
  never a reason to grant access or claim a hardware cause; `missing` can also mean
  a failed existing attach command. The actual existing retry delays stay intact.
  Returned roles lose their old attention. A result from an old selection epoch is
  ignored, and optional RFID does not block ordinary guest admission.
* The existing dispatcher exposes a private `plan_role_recovery` and
  `simulate_role_recovery` extension point. The current role/ID must still be
  selected, the selection epoch current, three identical already-attached/guest
  missing observations present, and no existing host query in flight.
  The live runtime does not call either method without a guardian.
* `python3 deploy/clinical/usb_healer.py` is a runnable dry observer. Without
  enrollment it reports blocked, no execution/no readiness. With a bounded
  fixture, it emits a sanitized dry-run decision and never identifies a person,
  device serial, original/stub instance or credential in its output.
  `--fixture <private fixture JSON> --simulate` takes only explicitly synthetic
  fixtures and the in-process `SyntheticWindowsExecutor`. This executor never
  calls a shell, subprocess or OS; it proves exact argv and command sequencing.
  No `--apply`, generic reset, real executor injection or elevation exists.
  Tests in `tests/test_usb_role_healer.py` show the complete fixture schema.

## Why the exact present USB/IP stub matters

During a normal USB/IP attachment Windows's original physical device instance can
be absent, replaced by an active stub. Restarting the absent original does not
demonstrate recovery. Generic stub VID/PID 80ee:cafe may represent multiple
distinct roles. Never restart by a hardware ID, class, wildcard, or hub.

On this deployment a read-only Windows PnP inspection verified three specific
roles on one hub, direct present children exactly matching all three unique
`usbipd state` StubInstanceId values; original and stub location and parent
match per role, originals not present. Their common port ancestry does NOT
authorize an entire hub reset. A future host guardian must positively attest
one unique present stub mapped to the exact enrolled original physical
instance/VID:PID, location path, parent hash, bus and current claim generation.
The planner accepts only that exact full present stub instance and builds
`C:\Windows\System32\pnputil.exe /restart-device <exact stub instance ID>`
as three argv values, not a string, with a 15-second execution bound.
No /deviceid, /force, /reboot, wildcard, absent original, or generic stub ID.
Unknown descriptors and ambiguous/foreign/stale owners stay blocked.

The existing system's USB/IP host state alone does NOT prove Clinical owns the
claim: WSL2 devices are available to all WSL2 distributions. One observed running
distribution or one TCP client group still does not establish process exclusivity.
The current default remains fail-closed.

## Required boundaries before real execution

1. A private, provisioned Windows host guardian must verify exact original role
   and dedicated physical port/parent path, approved unique device, current
   original-to-stub mapping, no foreign/sibling consumers, process-exclusive
   WSL/device ownership, and current generation. Restrict its IPC/service
   account to the sole Clinical recovery dispatcher; never derive authority from
   JSON Boolean flags, operator UI or a stale IP address. Normalize Windows
   exact-instance data privately and do not emit serials/claims.
2. Current Clinical owner must acquire the private maintenance lease, fence the
   actual old visit and fault, verify no active visit/urgent support ownership,
   independently verify the handset on hook within 2s, release old per-role
   native reader/stream/writer/fd resources, and establish same monotonic clock
   domain/epoch with the host. A stopped/safety_stop mode alone is NOT proof
   of a closed visit. If HID has failed, stale on-hook telemetry is not a
   fresh witness: no disruptive action until a trusted independent hook/safety
   interlock or exact new physical witness exists.
3. Three consistent host/guest missing snapshots at actual bounded retry
   intervals; guard the exact incident/role/device/claim/owner generation, 3s
   observation and 8s lease lifetimes, and re-read the *same* identity with a
   newer observation immediately before the action. Serialize in the sole
   host dispatcher; never race an existing attach or another unresolved role.
   A real executor must durably reserve the incident/nonce/attempt independently
   before command dispatch with an owner-only journal and safe recovery from
   a process crash. The prototype's in-memory synthetic ledger is not durable
   authority and does not implement a real executor.
4. An attempted command has no readiness meaning. With proof of a definite
   failure, at most two attempts per incident and 30/60s cooldown; unknown
   result, timeout or unresolved identity stays quarantined (no blind replay).
   No second role reset while another remains unresolved. Confirm actual newly
   enumerated exact original/stub, independent new verified Linux endpoint and
   owner generation, no old fd or stale callback, fresh actual on-hook, all
   required endpoints and fresh current-generation all-dark host write, then
   hand off to Clinical's existing admission checks. Guest readiness is never
   asserted by the helper, including successful simulated rebind. Host dark
   write is not firmware ack or optical evidence.
5. The supervisor/health projection may alert remote engineering on bounded
   unavailable/attention conditions, not ask clinic staff to power-cycle or
   launch a second controller. If an owner process actually exited, reuse the
   already-installed exclusive Boot path only under its own verified policy.
   A hung/unknown owner does not authorize force or another Boot.

Physical power loss, bad descriptor, cable/hub/controller faults are not
guaranteed recoverable via a PnP driver restart. To guarantee a fail-safe
installation independently of Windows, coordinate a dedicated, physically
locked, controllable role port/hub with hardware engineering, independent
actual hook witness and firmware fail-dark/watchdog/ack protocol. This is a
design requirement, not a claim about this hardware or a purchase instruction.
Unknown, unverified or nonrecoverable physical faults require remote engineering
intervention; never blindly power-cycle a common hub, force-reset an unrelated
instance or lose an urgent visit. No actual installation/enrollment, hardware
verification, live dispatch or Windows policy change is included.

References: Microsoft PnPUtil exact /restart-device instance syntax
https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax ;
targeted hub port API (administrator, not a substitute for proving the physical
port or safe power control)
https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/usbioctl/ni-usbioctl-ioctl_usb_hub_cycle_port ;
usbipd upstream Device state exposes original InstanceId and StubInstanceId,
https://github.com/dorssel/usbipd-win/blob/v5.3.0/Usbipd.Automation/Device.cs ;
WSL USB device sharing
https://github.com/dorssel/usbipd-win/blob/master/Usbipd/Wsl.cs .
