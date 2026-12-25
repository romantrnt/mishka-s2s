# Dedicated garage bench: attached but unresponsive lighting USB role

Separate from an absent upstream Code43 branch. The guest never executes a
native detach/reset. On the bench profile only, three distinct initial full18
host-write TimeoutErrors on the same verified current lighting incarnation
(with completed bounded terminal dark attempt and no pending/in-flight write)
retire the actual local writer/descriptor. No extra close-time dark attempt is
queued after a genuinely completed fault-terminal attempt. Unreserved local
hold is 30s, exponentially bounded to 300s on repeated same-incarnation failure;
a truly new incarnation or successful new initial full18 drain clears that
local failure sequence. No unrelated HID/audio role is detached.

Authenticated explicit API token (not operator-view/cookie) endpoints:

- `GET /stand/lighting-recovery-guard` schema1. Only
  `phase=retired_wait_host_detach`, `failed_fresh_dark_count>=3`, exact current
  guest incarnation present/same, known unprotected, `lighting_released=true`,
  `pending_writes=0`, `in_flight=false`, `bench_admission_closed=true`,
  `attach_in_flight=false` and sufficient unreserved time allow the independent
  native guardian to consider reservation. The native guardian still requires
  exact current host enrolled role+claims+foreign preservation, actual owner
  and durable action budget. `firmware_acknowledged=false` always.
- `POST .../reserve` exact JSON `{schema:1,incident_id,incarnation_sha256,
  failure_generation,reservation_id}`. `held_reserved` is a durable local
  gate, not permission to perform a device operation. This holds both local
  lighting fd opens and ordinary lighting USB/IP attach indefinitely, including
  across guest process/reboot. Native independently persists its own reservation
  and checks the same current owner/protection immediately before a single
  narrow exact role operation. Never retry an uncertain native operation.
- `POST .../complete` same exact identity + `outcome:"detached_verified"`, only
  after the independent native operation succeeded and exact detached readback
  was verified. `waiting_reattach` still blocks until actual guest role absence
  is independently observed. Then existing normal attach and new owner initial
  dark/current physical hook/admission checks resume. Denied/uncertain/no reply
  leaves the durable reservation closed, not automatically cleared by time.

The private durable guest marker is `runtime/lighting-role-host-reservation.json`,
create-exclusive, mode0600, fsync/readback and exact profile role identity, with
atomic verified completion. Corrupt/mismatched marker fails closed, including
before boot-time attach. Do not remove it or restore an older executor/source
on an unresolved native attempt. Authenticated API acceptance and host writes do
not prove actual physical darkness, audio silence or USB power interruption;
this is not independently qualified unattended clinical hardware recovery.
