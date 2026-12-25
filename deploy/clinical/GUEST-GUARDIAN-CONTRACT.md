# Clinical guest maintenance fence (opt-in)

This is the **guest half** of a future independently enrolled Windows guardian. It
does not install, execute or authorize PnP/USB/IP operations, terminate WSL, or
assert firmware/optical darkness. Existing A behavior is unchanged if no guardian
configuration is present. Do not enable this deployment until the native
exclusive attachment dispatcher, durable incident reservation/ACL, prior
active/urgent record, and actual independent output containment have been
commissioned and reviewed. A missing/unresponsive guest is not a fresh hook or
a clear incident.

## Configuration and trust boundary

The protected Clinical profile uses `MISHKA_GUARDIAN_REQUIRED=1`,
`MISHKA_GUARDIAN_PERMIT_FILE` (absolute read-only guest-visible signed receipt),
`MISHKA_GUARDIAN_KEY_FILE` (absolute guest-private regular file, 32 raw random key
bytes, no group/world access), and `MISHKA_GUARDIAN_BRANCH_SHA256` (enrolled branch
fingerprint). Partial or invalid explicit configuration fails closed. Never
log/publish the key or raw host/device identifiers. Host key provisioning and
host-side ACL/exclusive dispatcher are separate commissioning requirements.

In required mode all existing guest boot and hotplug `usbipd attach` calls are
denied, even best effort. The single native dispatcher must own all permissible
attaches, including before login and after reboot; no parallel boot task may
bypass it. Native reenumeration of a qualified failed *dedicated upstream
branch* is a separate host-only quarantine action, not authorized by these
guest receipts; all required old claims/egress must remain independently fenced.
No unknown active/urgent state authorizes new guest admission.

## Signed host permit, not a reset lease

JSON envelope exactly `{"payload":{...},"mac":"<64 lowercase hex>"}`. HMAC-SHA256
uses the shared private key and the ASCII bytes of the payload sorted by key,
compact separators (Python `json.dumps(p, sort_keys=True, separators=(",",":"),
ensure_ascii=True)`). Payload exact fields:

- `v`: integer 1
- `host_epoch`, `incident_id`: bounded opaque host tokens
- `generation`, `seq`: positive monotonic integers (generation changes when
  fencing/releasing a new owner; sequence strictly increases within one host epoch)
- `branch_fingerprint`: exact enrolled 64-hex digest
- `guest_nonce`: exact fresh 32-hex core process challenge obtained through the
  authenticated local `guardian` health projection
- `issued_unix_ms`, `expires_unix_ms`: wall-clock bounds, 0 < TTL <= 5000ms
- `phase`: `closed`, `rebind-dark`, `open`

The native owner writes atomically to the trusted receipt channel and refreshes
before expiry. Guest reads on one read-only worker; audio/serial guards use
cached state only. The first accepted host epoch must observe signed **closed**,
then a higher generation **rebind-dark**, then **open** for that same rebind
generation, only after actual verified new ownership. Stale/invalid/missing/
expired/clock-discontinuous receipts permanently revoke that owner; renewals
cannot resurrect it. A new signed closed observation and strictly newer
rebind generation are required. Guest nonce prevents replay on a new process.
The guest never creates or approves a native host lease.

## Recovery choreography and observations

1. Native host quarantine stays closed while WSL/guest is unknown. A successful
   PnP enumeration is not USB/IP attachment, a guest FD, or readiness.
2. After guest reachable and verified old local owners retired, native
   dispatcher may stage **HID only** for a rebind-dark generation. Guest
   independently checks approved unique HID and absent approved audio/light
   guest endpoints and no local native owner. The observation-only worker
   opens one verified read-only evdev FD, checks current role/descriptor and
   EVIOCGKEY twice 120ms apart, then closes it. No reader thread/events, no
   speech or lighting. The actual candidate is Space held and no other
   supported keys. A missing, stale, wrong, unknown or still-open/uncertain
   FD is never a successful hook. Bounded wait retains the one worker on a
   stalled syscall; all later native opens remain blocked until release proven.
3. Authenticated guest health includes `guardian.hid_probe_status`
   (`onhook` / `not_onhook` / `unknown`), `hid_probe_age_ms` (<=2000 for a
   current sample) and `hid_probe_owner_released`. The latter alone is not
   an on-hook or all-role cleanup proof. Poll within freshness, use actual
   exact topology/host lease, and require independent prior incident state.
   The probe gives no attachment or admission authority. Guest rechecks
   on-hook later from the new ordinary verified reader, not the probe FD.
4. Only the native guardian permits the subsequent normal role attachments.
   During rebind-dark, actual lighting writer permits zero commands only;
   old fixed-generation owners cannot emit new targets, including after
   receipt renewal or native fault. The initial full18 dark frame must
   complete the native host queue drain. Old desired zeros and write receipts
   are NOT firmware acknowledgments. Audio playback and ordinary semantic
   admission remain fenced. Guest checks actual new endpoints, native dark
   targets, real fresh hook, no current active visit, and no active notices/
   urgent alert before a signed open becomes effective. Durable PRIOR
   active/urgent state across host/guest crashes is the native guardian's
   independent responsibility, never inferred from an empty new process.
5. The normal Clinical path alone makes admissions ready. No synthetic lift
   or automatic urgent acknowledgment. Expiry/fault revokes the exact owner;
   no stale reopening. One already in-flight OS write can only be blocked
   by the independent host/physical egress fence, not a guest timer while
   WSL is unreachable. The device may remain physically lit after no host
   writes; do not infer fail-dark without actual hardware qualification.

## Tests

Synthetic authenticated-receipt tests, actual local PTY UART in both legacy and
fill_color modes, and actual read-only FD with synthetic EVIOCGKEY demonstrate
the guest barriers. They are **not** tests of a real Windows actuator, a remote
physical port power switch, or acoustic/optical output. Existing disabled-mode
A behavior remains separately regression tested.
