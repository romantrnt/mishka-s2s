# RVC runtime

The current garage profile selects Shtorm RU with the C21 `continuation_only`
recipe and RVC OFF. Vox555 remains the protected rollback route; see
[experimental-voice.md](experimental-voice.md). The optional RVC v2 route uses:

- `models/rvc/mishka-rvc.pth`
- `models/rvc/mishka-rvc.index`

The worker is persistent and isolated from the ASGI process. It uses the
project's main `.venv` and the runtime assets under `vendor/rvc/rvc/models`.
There is no nested RVC environment or training checkout in the service tree.

RVC is an optional voice-quality stage. Startup, worker failure, conversion
timeout, or an unreadable model returns the unchanged upstream PCM and logs a
warning/event. The user-facing call remains available in passthrough mode.

Optional route configuration is documented in `.env.example`; these paths do not
enable it while `MISHKA_VOICE_CONVERSION=off`:

```text
RVC_PROJECT_ROOT=vendor/rvc
RVC_PYTHON=.venv/bin/python
RVC_MODEL_PATH=models/rvc/mishka-rvc.pth
RVC_INDEX_PATH=models/rvc/mishka-rvc.index
RVC_FALLBACK_MODE=passthrough
```

The worker is started lazily on the first audio chunk and is reused for the
life of the process. Temporary WAV files are bounded to `runtime/cache/rvc-tmp`
and are removed after every request.
