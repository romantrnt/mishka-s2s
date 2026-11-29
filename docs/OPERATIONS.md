# MISHKA operations

## One checkout and launcher

Use `/home/server/mishka` in WSL Ubuntu-24.04 as user `server`:

```bash
cd ~/mishka
./start.sh
```

The checkout must match its published GitHub working branch with no tracked
local changes. Current development uses only `mishka-after-25-11`; publishing
new work to `main` requires Roman's separate instruction. Keep the
private `.env` (mode 600), `.venv`, models, runtime data and local integration
files in this checkout. Do not launch an old sibling release or use its
`PYTHONPATH`, recordings, model manifest or credentials.

`start.sh` reads the same strict dotenv parser as `scripts/run_stand.py` before
exec, preserving explicit process overrides. It adds this environment's CUDA
libraries and the WSLg Pulse endpoint when available. It never runs `amixer`,
changes capture volume, or forces a microphone multiplier. `MISHKA_MIC_GAIN`
comes from the calibrated profile. An owner lock and port probe reject a second
instance before models or devices open. Run in a terminal that remains open,
or use the Windows scheduled task `MISHKA-Stand` that holds the WSL invocation;
do not rely on an SSH session's detached child surviving session teardown.

The garage profile sets `TORCHINDUCTOR_COMPILE_THREADS=1` before Python starts.
This bounds PyTorch's compilation workers while preserving Vox `optimize=True`
and the selected model. The default CPU-sized compilation pool remained alive
after cold warmup and consumed the configured RAM reserve on this host. Keep
the RAM/VRAM admission thresholds; benchmark headroom before increasing compiler
parallelism. Cold compilation can take longer than a cached restart.
The garage allows 300 seconds for the voice manifest's `startup_timeout_s` and
360 seconds for `MISHKA_WARMUP_E2E_STAGE_TIMEOUT_S`, including the following
inference. The former 180-second stage expired during serial cold compilation.
These are startup budgets; normal inference deadlines and safety checks stay
unchanged. Readiness remains unavailable until the real warmup completes.

The garage uses port 18024 with `MISHKA_ALLOW_NONCANONICAL_PORT=1` explicitly
set. The public template defaults to port 8000. Browser entry:
`http://localhost:18024/console`; diagnostics: `/console/operator`.

## Provisioning

Use Python 3.12. Install the host-matched torch/torchaudio 2.8 pair first
(current garage CUDA build: cu128), then `requirements.txt` in `.venv`.
`pymorphy3` and its Russian dictionary must be installed in that environment,
not loaded through a test directory. `requirements-json-demo.txt` is a separate
lightweight synthetic integration test environment, not a production launcher.

Copy `.env.example` to `.env`, chmod 600, and fill operator token, actual
hardware paths, model manifest and external-service settings. Never source it
as a shell script. An explicitly declared missing, malformed or insecure secret
file fails before application startup.

- Primary voice: VoxCPM2 `vox555`, RVC off, with a private verified manifest at
  `models/vox555/MODEL_MANIFEST.json`. Its model, adapter, source, reference and
  dedicated environment live below `models/vox555`. Preserve exact inventories
  and license files; see [experimental-voice.md](experimental-voice.md).
- ASR: Whisper `large-v3-turbo`, local cached weights. LLM: system Ollama with
  `qwen3:14b`. System services and their stores are separate from old app copies.
- Max: existing external client contract. Local integration bundle/state live
  under `vendor/max-client`; they stay private and untracked. Copying the supplied
  test fixture does not make its doctors, schedule or bindings real. Do not edit
  Max code/database to make a test pass; report expired/missing test bindings.
- Audio catalog: `content/audio/voice_manifest.json`, public names in `assets/names`,
  story manifests in `content/stories`. Preserve source recordings when they are
  the sole originals. Use `scripts/validate_audio_catalog.py` for catalog checks.

## Old enclosure and USB

Work with the old enclosure until Roman says otherwise. Identify connected
hardware with `usbipd list` in Windows, attach the actual devices into WSL, then
check `/dev/serial/by-id` and `/dev/input/by-id`. Bus IDs may change after reboot.
Do not reuse a historical CP2102/Micro profile when those devices are absent,
or assume the current board has different firmware/pinout. Set the actual
lighting/HID paths in the local profile. RFID and sound devices require their
own attachment; a connected Arduino does not establish audio/RFID readiness.

For a repeatable WSL launch, set `MISHKA_USB_IDS` to a comma-separated list of
the enclosure's actual VID:PID identifiers. `start.sh` uses `usbipd.exe state`
and attaches each uniquely matched, connected, already shared device to the
current `WSL_DISTRO_NAME`; already attached devices are skipped. The owner/port
guards run first. The Windows executable must be available through WSL interop
(garage: usbipd-win 5.3.0). Missing, ambiguous, unshared devices or failed commands
stop startup with a bounded error. Provision sharing once in Windows if needed;
the launcher never binds, detaches or modifies other USB devices. Outside WSL,
or with an empty list, this step does nothing. Recheck the actual IDs when the
enclosure changes; do not copy an unrelated hardware profile.

`LIGHTING_DIGIT_MODE=fill_color` is an explicit hardware profile choice. Its
emblems 4/17 follow fills 3/1 on the wire; legacy and compensation channels 5/16
retain their contracts. Web lighting does not prove firmware/color behavior.

## Readiness and scenarios

- `/live` checks process liveness.
- `/ready` HTTP 200 means initialized software admission; 503 means unavailable.
  Cold model warmup may take several minutes. `production_ready` is a separate
  release gate and may remain false with usable software.
- `/stand/health`, `/stand/diagnostics`, `/stand/trace` expose bounded diagnostics.
  Operator management requires a token; missing/invalid tokens are rejected.
  Query-string tokens are not accepted.
- Check guest/identified × handset up/down, start/end/new visit, menu, games,
  recorded/authored stories, conversation, cancellation and return. Host audio
  completion, a simulated HID edge and browser playback are different evidence
  from physically pressing the phone and hearing the receiver.
- Technical logs are INFO/standard. Keep `NO_VOICE_RECORDING=true` and
  `DIALOGUE_JOURNAL_ENABLED=false`; do not retain child audio, transcripts or UID.
  Output safety and contextual action validation share a mandatory gate. An
  unavailable selected voice fails closed; there is no automatic voice fallback.

## Update and rollback

Before switching, stop the owned process gracefully and save one private,
reversible snapshot outside the active checkout, including its effective
configuration, required local assets/environments and current Git SHA. Verify
that copy before deleting older releases. Never stop RunPod or remove remote
branches as part of application cleanup. Preserve unrelated directories and
sole data copies.

Fetch `origin`, switch the clean canonical checkout to `mishka-after-25-11`
(track `origin/mishka-after-25-11` on first use), and update it with
`git merge --ff-only origin/mishka-after-25-11`. Restore
its local profile, then launch **that checkout** with `./start.sh`. Recheck
source hashes, readiness, connected devices and meaningful scenarios. After
acceptance, remove proven obsolete sibling app copies and temporary test
wrappers. Current snapshot location and the actual running SHA belong in the
external handoff, not hardcoded historical instructions in source.

To roll back: stop `MISHKA-Stand`/its owned process, restore the saved checkout
and private runtime files to `/home/server/mishka`, then run `./start.sh` there.
The snapshot's restoration note records any old launch-profile workaround;
never force-reset GitHub history. Do not start a second owner alongside the
current process.

## Local safety response

MISHKA has no caregiver messaging, request outbox, delivery acknowledgement or
adult-resolution endpoint. It never claims a request was sent or that someone
is coming. Urgent/help signals stop local interaction, cancel prior audio and
capture, stop animations and apply SAFE_STOP. Recorded guidance «Позови взрослого
рядом» starts only after cleanup succeeds. Hangup clears local personal context
and lights; it does not establish that a real-world problem was resolved.
