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
