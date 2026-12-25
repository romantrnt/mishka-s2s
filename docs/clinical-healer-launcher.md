# Independent Clinical observer: proposed 24/7 Windows and WSL launch

This is **source-only**: neither a registered Windows task nor an installed WSL
service. It launches only the sealed observe-only supervisor. It has no Boot
start/stop/restart, USB, PnP, WSL-start, elevation, credential, or task
installation code. The existing `MISHKA-Clinical-Boot`, `MISHKA-Server-Desk`
and sole in-process USB/IP recovery dispatcher remain untouched.

## Host enroll, generate, validate

Windows must have an independently reviewed direct native Python executable
(`python.exe` or `pythonw.exe`), not a Store alias/WindowsApps redirection.
Its executable digest is pinned; this does not attest every installed runtime
DLL. Native Python availability under the intended S4U token is **not yet
verified**. Do not silently substitute a Store shim, install Python, or change
the execution policy.

The exact current native user's profile is obtained from the Windows token and
native known user profile path, not environment identity aliases. The expected
owner-private local hierarchy is:

- `<actual native profile>\.mishka-clinical-healer\source`: the exact
  `healer_windows_launch.py` and three sealed policy/probe/supervisor files.
- `state`: private bounded journal, `healer-status.json`, one launcher lock,
  and `healer-launch-state.json` (current process lifecycle + last 8 transitions).
- `guest`: latest diagnostic receipt, received from the guest by an already
  approved owner-controlled local channel.
- `plan`: generated exact task XML and pinned deployment manifest.

The new dedicated root, source, state, guest and plan directories must
already exist and pass the strict native ACL check: actual current owner SID,
no allow ACE outside owner/SYSTEM/Administrators, owner Modify rights, no
reparse point. The **existing** native profile and non-root ancestors are
different: a trusted SYSTEM, Administrators or current-SID owner is valid,
but applicable raw DACL common ACEs (direct or inherited) cannot grant an
outsider any mutation, deletion, ACL/ownership or unknown/generic rights;
only specific read/list, read-permissions, traverse/execute and Synchronize.
Inherit-only rules do not apply to the existing anchor, and actual children
have separate strict ACL checks. The fixed-drive root additionally admits
the OS-translated TrustedInstaller SID and a specific outsider add-directory
right (create a sibling, not replace the known existing profile). It still
rejects outsider create-file, delete/delete-child, ACL/ownership and generic
control. Null/unknown DACL, unsupported ACE type/flags or reparse fail closed.
No existing ACL is changed. Local drive paths must be canonical absolute and
native `GetDriveTypeW == DRIVE_FIXED`.
UNC, mapped/network/removable drives, alternate streams, relative paths,
environment substitutions, path traversal and reparse points fail closed.
Neither a WSL UNC path (`\\wsl$\...`, `\\wsl.localhost\...`) nor a drive alias
to a network share is authorized. Native `certutil -hashfile` read-back must
match Python's bytes for manifest and source; no Store virtualized copy
silently accepted. Runtime must be current enrolled SID, unelevated native
token, same pinned direct interpreter and launcher, exact source hashes.
The manifest is pinned by its hash in the task Arguments, verified before
executing the sealed source bytes. No external Python path or arbitrary
command is accepted.

Use the reviewed actual *Boot task raw XML SHA256* from the operator's prior
read-only owner/task attestation. The planner also checks current Boot task
shape and raw digest using the sealed probe (exact Clinical checkout/action,
user, distribution, one S4U task and IgnoreNew) and positively queries whether
the separate observer task name is absent or exactly its own generated
definition. A foreign, unknown or normalized-but-not-proven existing task is
never overwritten. Do not enroll a digest just because a task with the same
display name exists.

From the already approved native environment, source-only plan:
```
python -I -B "<profile>\.mishka-clinical-healer\source\healer_windows_launch.py" plan --root "<profile>\.mishka-clinical-healer" --boot-sha256 <64-lowercase-hex>
```
Optional `--remote-maintenance` is an explicit observation-only marker fixed
in the manifest. The command creates only exact new private plan files,
reports their digests, and makes no task changes. Existing mismatched plan
files are left unchanged. To amend an already enrolled plan, review the
existing task/action and perform an explicit controlled re-enrollment; no
replace/force mechanism is present here.

The generated `MISHKA-Clinical-Healer-Observe.xml` is Task Scheduler v1.2,
one exact direct Python action with `-I -B` and pinned manifest hash. Startup
trigger and same-owner logon trigger each delay 20s; principal is the
enrolled owner SID, S4U / LeastPrivilege; IgnoreNew; no elevation, external
network dependency, idle restriction, wake request or forced stop. No finite
run-time cap (`PT0S` in Settings and independently in **both** triggers);
bounded restart-on-failure 3 attempts with 1 min interval. The
[Microsoft Task Scheduler XSD](https://learn.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-schema)
defines a 72-hour default for the trigger base type as well as a separate task
setting. The generator specifies zero in the base trigger sequence, before
the trigger-specific UserId/Delay. The [Settings execution time limit](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-executiontimelimit-settingstype-element)
documents zero as unlimited; the explicit trigger values prevent omitted
defaults. This is source/schema validation, not proof of actual unattended
startup or observation across sign-in, reboot or a 72-hour run.
No endless periodic crash-launch trigger. The actual Windows Scheduler import
and native principal/permission receipt need separate operator review before
manual registration. BootTrigger registration may require the operator's
existing administrative task-registration rights; that does not grant the
watcher an elevated token. This package never registers/runs/ends/deletes tasks
or requests elevation.

An approved operator can test the exact generated action in its intended
same-owner limited context, adding `--once` for one read-only sample. A single
sample is not READY. The ordinary task action loops continuously. The
launcher does **not** precondition running on Boot's current availability:
the independent watchdog must continue observing if Boot/core is down,
mismatched or unavailable and if the WSL guest publisher is absent. It never
launches a stopped distribution to check it. Reboots/crashes and corrupt or
missing private journals retain the existing supervisor's reconciliation
barriers. A duplicate launcher is denied before touching the current receipt.
A corrupt launcher lifecycle receipt is not silently discarded. Failure to
write a trustworthy receipt leaves the old safe status to expire; no repair
authority or fake readiness is granted.

The launch lifecycle receipt only indicates the launcher entered the observe
loop or exited/blocked; **it is not a service health heartbeat**. The desktop
consumer uses the actual supervisor status age and checks (90 s TTL) to show
health. Source contains no raw payload log; journal/status use the existing
32-record ring, and process-launch history retains only 8 fixed-enum
transitions. No raw stdout, IDs, transcripts, audio or credentials are kept.
Stop/disable any eventually registered observer separately, never the existing
Clinical Boot task.

## Guest publisher is an independent already-running WSL service

`deploy/clinical/healer-guest-observe.service.example` and
`healer_guest_observe_contract.json` are a proposed **uninstalled** unit and
its exact source/ownership contract. This is separate from application/core
and Boot subprocess ownership; it may report unavailable API when core
fails. It is not a service that starts WSL. Review actual WSL systemd support,
server user/group, source SHA, and existing private guest directory on the
enrolled distro. Guest-only RFID optionality is derived from the exact
authenticated operational config, not an absent field or a launcher flag. Unit starts only within the already running distro's
`multi-user.target`, checks Microsoft WSL kernel, runs as `server` with
NoNewPrivileges and strict private output. Source is the existing Clinical
checkout with the exact three module SHAs. 20s publisher cadence, 12s bounded
diagnostic child; 3 restart attempts per 10 min. No payload journal.
The unit is a template, not proof of actual mount/ACL/sandbox compatibility.
It does not perform device recovery or start the Boot owner.

The local WSL receipt directory in the unit is
`/home/server/.mishka-clinical-healer/guest`. A separately approved existing
private local transfer must deliver its diagnostic receipt to the native
Windows owner's `guest` directory. Alternatively the sealed guest publisher
supports `watch-guest --stdout` to an existing owner-controlled pipe and the
Windows `ingest-guest` receiver. There is **no transport provisioning** here
and no read of `\\wsl$\` from the host. A missing/stale/duplicate publisher or
channel is truthfully reported unknown then escalated; the native host
watcher keeps running. Verify both processes under their actual own tokens;
no actual unit/task registration, native ACL, WSL transfer or hardware was
tested by this source-only gate.

## Evidence and future real recovery

The sealed supervisor has no actual recovery executor and no production
maintenance lease issuer. Its HMAC/advisory/preflight/reservation seams are
not an external physical interlock. Nothing in this launcher enables USB
restart or a cold Boot start. Actual independently held current physical
on-hook/dark and protected visit/urgent/owner/lock proof from the sole existing
dispatcher must exist before considering real action. No automatic reboot,
kill, global reset or unknown-owner action. Current scope is executable
observe-only monitoring, **not installed autonomous hardware recovery**.

Tests run with umask 077: exact Python XML parser + fake scheduler read-only
export/import, actual source/manifest and private local file/digest validation,
foreign/elevated/mapped-drive/ACL/unknown Boot rejection, duplicate lock,
bounded receipts, actual sealed observer under absent Boot/guest, crash/reopen
staleness, corrupted journal preserved. The synthetic example XML/manifest are
**not** the host's actual values and must never be installed. Reproduce:
`python -B -m pytest -q -p no:cacheprovider tests/test_healer_windows_launch.py tests/test_healer_supervisor.py`.
