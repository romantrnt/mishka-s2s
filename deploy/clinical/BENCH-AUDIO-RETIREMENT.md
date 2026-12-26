# Clinical USB audio owner retirement — bench-only independent recovery observation

The physical Clinical PortAudio capture/playback path now checks actual
native close status with sounddevice 0.5.6's strict error flag. A drain
error is playback failure, not a natural completion. A failed
Pa_CloseStream may discard the wrapper pointer: a sticky immutable
direction/incident receipt therefore blocks all native opens, PortAudio
reinitialization/USB attach selection and local admission in that core.
The already failed handle is never closed a second time. A pending
native I/O or close worker is not terminal; cancellation is not a
successful close receipt. A successful strict close permits ordinary
existing rebind; no additional USB reset is introduced.

Authenticated explicit-token, read-only GET /stand/audio-recovery-guard
(schema1, no viewer/cookie authority). The native owner may consider
separately approved, exact graceful *process* retirement only when:
- phase=terminal_close_unverified, stable incident_id 32 lowercase hex,
  failed_directions nonempty subset of capture/playback/probe,
  terminal_close_uncertain=true, audio_released=false;
- exact current owner/source/boot, actual retained close worker terminal,
  audio_io_in_flight=false, audio_cleanup_pending=false,
  local_work_pending=false, pending_writes=0, in_flight=false;
- known=true, known_unprotected=true, canonical_handset=down,
  canonical_mode=idle or safety_stop, active_visit/urgent/alerts/manual/speech=false,
  bench_admission_closed=true, firmware_acknowledged=false;
- actual native independent durable budget and same-owner source, lease,
  protection and terminal evidence rechecked. The opaque incident and
  current capture/hid/lighting/session generations bind receipt only.

Every other phase/state is read-only denial. A failed shutdown is not a
terminal process receipt; observe actual exit before exactly one normal
existing Boot. No force, no USB operation, no standby acoustic proof,
no independent physical hook/output assurance, no clinical unattended
recovery certification.

Fresh successful audio bind also requires one native output stream
open and strict close at the exact current ALSA alias/index, mono
float32/24 kHz. No stream start, PCM generation or write occurs.
This is the same probe path for the ALSA plug format-check exception
and ordinary metadata success; it is not periodic and is not proof of
audible output. The receipt is invalidated on a new bind, observed
incarnation mismatch, audio loss or shutdown. Capture requires its
actual current frame heartbeat independently. The whole physical
endpoint readiness and audio output status require the actual receipt;
a terminal-restart rearm must use this fresh-owner readiness.

### Terminal audio retirement: one graceful process exit

Only the existing exact physical Bench launcher arms this controller. The existing hardware monitor samples the authenticated guard internally twice, at least 2 seconds apart; no other HID or lighting fault/attach may coexist. Each terminal sample additionally requires a current living exact HID reader reporting Space held/no other key and the existing actual bounded two-sample verified FD hook observation. Canonical down and passive USB presence are not physical hook proof; denied native observations cannot trigger a restart. No visit, urgent/speech/manual work, outstanding local owner, lighting writes or admission is permitted. Durable create-only owner-private runtime chain before setting Uvicorn `should_exit`; no signal, forced stop, direct scheduled-task action or restart while the original owner lives. Actual cleanup completes or independently raises a failure. One intentional terminal child exit75 goes to the same existing Boot's local parent. **Actual** application return15 remained Ready/zero instances after a bounded 80-second scheduler observation despite configured 3×1-minute retries, so scheduling alone is not claimed. Only explicit exact physical Bench startup installs a local subreaper parent, preserves the existing `stand.lock` across one exact child replacement, forwards ordinary TERM/INT without restart, and requires exact actual OS-terminal child, matching owner-bound durable intent, no live old descendant and free configured port. No generic crash restart or extra scheduler. New child publishes its actual PID and repeats original current physical startup/latch verification. Intentional teardown errors still exit75 (failure), not ready; unreserved errors never authorize replacement. A spent intent persists across all guest/host restarts; only a genuinely new current owner with 30 seconds healthy verified same generation may close it, with at least 10 minutes between deliberate requests. An uncertain native callback or corrupt journal cannot authorize another request. Ordinary non-bench and normal successful exits retain existing behavior. Native stream open/close is not acoustic output proof; HID silence is not a restart trigger.

### Raw HID mode commissioning limit

The separate opt-in Lenovo raw owner (`MISHKA_CLINICAL_HID_RAW_REQUIRED=1`,
off by default) intentionally cannot use the legacy evdev terminal-audio
restart proof. Initial raw GET_INPUT_REPORT and an old last interrupt
report do not provide two fresh independent onhook observations. A standard
boot keyboard can legally NAK indefinitely at idle=0, including while held
onhook; passive report silence is neither failure nor proof of a new level.
Consequently a true terminal native audio close error remains latched and
the automatic process-exit reservation is **explicitly denied** in raw
mode. Ordinary positively released audio rebind and the default evdev
path are unchanged. This means raw-mode commissioning is not complete
hands-free terminal-audio recovery even if actual first-lift IRQ qualifies.

A future, separate qualification needs an independent retirement-only hook
contract: either actual fresh continuous raw reports on the exact enrolled
interface (not a reissued cached snapshot), or an explicitly qualified
bounded protocol of exactly two fresh standard control-IN reports per
terminal incident, distinct from the existing one-shot startup GET.
Neither is implemented here. It must use only the already verified live
previously IRQ-qualified raw owner/FD/current USB and reader generation,
require clean physical Space-only level with all digits clear, no
intervening report/queue/owner/fault or protected/active/session change,
keep the existing two-sample timing and consume-once durable restart
budget, verify native completion before the current guard/reservation, and
deny stale/blocked/uncertain samples without a retry or extra owner. Any
inflight native worker/FD must remain retained until proven terminal. The
protocol may not fabricate EV_KEY events or refresh a cached report's
timestamp, add periodic GET_REPORT/SET_IDLE, alter permissions/drivers, or
weaken visit/urgent admission. Do not enable that protocol or claim
hands-free raw terminal recovery without actual device qualification and
a separately approved rollback.
