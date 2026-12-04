# Architecture

[README RU](../README.md) · [English](../README.en.md) · [简体中文](../README.zh-CN.md)

MISHKA is a Python application. Each phone installation has an authoritative
session and bounded owners for asynchronous input, generation, speech, and lighting. Physical
hardware and the browser simulator share the product contract. The standalone
[Three.js model](phone/) is a visual demonstration, not a second application backend.

[System map](#system-map) · [Audio and ownership](#audio-and-ownership) ·
[Deployment and recovery](#deployment-and-recovery-boundary)

## System map

```mermaid
flowchart TB
    Phone["Physical phone<br/>handset + buttons / USB HID"]
    Web["Web phone + operator console<br/>HTTP / WebSocket"]
    Entry["start.sh / run_stand.py<br/>configuration + auth + admission"]
    Stand["HardwareIntegrationStand<br/>transport + input / output ownership"]
    Capture["Capture / VAD / Whisper<br/>native route includes AEC"]
    App["ScenarioApplication<br/>events + effects + async lifecycle"]
    Policy["CanonicalRuntime + LangGraph<br/>state + transition authorization"]
    Max["External Max client<br/>reader / UID / TLS / card lookup"]
    Profile["Validated JSON profile<br/>bounded visit context"]
    Dialogue["BoundedConversationEngine<br/>Qwen + input / output / action validation"]
    Story["Story preparation<br/>full-text checks + duration bounds"]
    Catalog["Verified content<br/>recordings + authored plots + games"]
    TTS["Pinned local TTS route<br/>RVC off"]
    Playback["Owned PCM / asset playback<br/>native or browser"]
    LED["18-channel lighting<br/>serial output"]
    Private["Private runtime state<br/>settings / optional text journal"]
    Phone --> Stand
    Web <--> Entry
    Entry --> Stand
    Stand --> Capture
    Capture --> App
    Stand <--> App
    App <--> Policy
    Max --> Profile
    Profile --> App
    App --> Dialogue
    App --> Story
    App --> Catalog
    Dialogue --> TTS
    Story --> TTS
    Catalog -- "recordings" --> Playback
    Catalog -- "authored plots" --> Story
    TTS --> Playback
    Playback --> Stand
    Playback -. "post-gain native PCM reference" .-> Capture
    App --> LED
    App <--> Private
```

[Mermaid source](architecture.mmd) ·
[Build/open an overview in GitDiagram](https://gitdiagram.com/romantrnt/mishka-s2s)

This local diagram is maintained against the source paths below. The GitDiagram
link targets this public repository; it does not certify that an external
service has generated or synchronized its own diagram. Private profiles,
configuration, model weights, and runtime journals are outside that source view.

## Source boundaries

| Responsibility | Source |
| --- | --- |
| Strict configuration, one process, port/device admission | [start.sh](../start.sh), [runtime_env.py](../app/foundation/runtime_env.py), [run_stand.py](../scripts/run_stand.py) |
| HTTP/browser authentication and session gateway | [remote_access.py](../app/foundation/remote_access.py) |
| Hardware/browser wiring, native PCM, output ownership | [stand.py](../app/foundation/stand.py), [s2s.py](../app/foundation/s2s.py) |
| Events, effects, and asynchronous lifecycle | [application.py](../app/foundation/application.py) |
| Deterministic product state and transition authorization | [canonical_contract.py](../app/foundation/canonical_contract.py), [canonical_graph.py](../app/scenarios/canonical_graph.py) |
| Speech, bounded conversation, and provider adapters | [s2s.py](../app/foundation/s2s.py), [validation.py](../app/foundation/validation.py) |
| Complete generated-story validation and playback preparation | [personal_story.py](../app/foundation/personal_story.py), [demo_story_audio.py](../app/foundation/demo_story_audio.py), [story_creative_context.py](../app/foundation/story_creative_context.py) |
| Catalogs, menus, games, and lighting | [canonical_services.py](../app/foundation/canonical_services.py), [scene_menus.py](../app/foundation/scene_menus.py), [game_engine.py](../app/foundation/game_engine.py), [lighting.py](../app/foundation/lighting.py) |
| External profile contract and visit context | [max_client_runtime.py](../app/foundation/max_client_runtime.py), [max_json.py](../app/foundation/max_json.py), [visit_profile.py](../app/foundation/visit_profile.py) |
| Native acoustic echo processing | [native_echo.py](../app/foundation/native_echo.py) |

`CanonicalRuntime` returns declarative effects. `ScenarioApplication` applies
accepted effects and uses the LangGraph authorizer for transition policy. The
LLM cannot directly change hardware state or invent a menu slot. Hardware I/O,
provider calls, and persistence stay outside the transition graph.

## Audio and ownership

Native capture is processed by the echo frontend before admission, then VAD and
Whisper produce an utterance. Mandatory input safety precedes a conversational
or activity action. Ordinary dialogue has bounded context, response size, queues,
and deadlines. Model output and contextual actions pass validation before speech.

Individual stories have a separate whole-story path: a chronological structured
plot is normalized to the canonical contract, checked for content/age/volume,
and validated as a whole before TTS. Synthesis measures actual PCM and performs
a duration preflight. Playback can stream after that preflight; the final block
and successful completion still require the actual total duration to fit.
A later synthesis failure aborts the stream, and an already-published draft is
not rewritten. All work remains within its current owner.

Recorded stories read verified assets. Prepared authored catalog plots use their
own local renderer and do not require a new plot from the LLM. See
[recorded-audio](recorded-audio.md) for recording sources and references.

Playback leases, session/profile generations, hardware generations, and capture
tokens prevent stale completion or recognition from affecting a new owner.
Cancellation and handset changes revoke earlier work. A legitimate admitted
utterance can retain its exact continuation after an ordinary playback abort;
a capture fault revokes that continuation.

The native render reference uses the PCM actually written after gain/fades.
`AEC.ready` establishes usable timing, not acoustic convergence. When it is
unavailable, owned story output uses a half-duplex fallback through its output
tail. Residual self-speech recognition has also been observed with a healthy
timeline; this is an unresolved physical acoustic limit. A conditioned synthetic
DSP test or successful native playback does not establish quiet child speech,
double-talk, receiver audibility, or held-phone acceptance.

## Identity, storage, and external services

MISHKA consumes a ready-made JSON card from the external Max client. Reader/UID
handling, TLS, and card lookup remain owned by that client. Guest visits work
without a card. Adopted context is scoped to the current visit and expires or
is revoked; missing facts stay unknown. A doctor's name without appointment
time is not treated as a dated schedule. See [MAX_JSON_RUNTIME_RU](MAX_JSON_RUNTIME_RU.md).

The configured route uses local Whisper `large-v3-turbo`, Ollama `qwen3:14b`,
and the pinned Shtorm VoxCPM2-RU C21 `continuation_only` voice. RVC is off.
Model, adapter, reference, manifest, and voice-worker environment are installation
inputs, not files that a Git checkout can recreate. Optional weather access uses
configured coordinates/credentials; unavailable information is reported honestly.

Settings, optional private text journals, and model caches stay outside Git.
Raw visitor audio is not recorded. Journal collection, story archiving, and
operator settings are separate stores with separate controls:

- `SESSION_JOURNAL_MODE` defaults to `off`; explicitly enabled private text
  journals are described in [session-journal](session-journal.md).
- `STORY_ARCHIVE_MODE` defaults to `off`. With explicit local `file` mode,
  de-identified created stories and safe creative inputs are written in the
  background to `STORY_ARCHIVE_DIR/stories.jsonl` (default:
  `runtime/private/story-archive`). It is not served over HTTP or automatically
  deleted. A write failure does not stop the story. This archive is separate
  from the session journal.
- Operator values are stored separately from `.env` and applied by their current
  owner; see [operator-runtime-settings](operator-runtime-settings.md).

The local help path does not send an adult notification or record a delivery acknowledgement.

Weather uses the configured Yandex credentials and coordinates. If a response
lacks a city, a named-city question can resolve those same coordinates through
Nominatim; an ordinary weather question does not wait for that lookup. The city
cache is `runtime/cache/weather-city.json` (24 hours on success, five minutes on
failure), with a two-second request bound and at most one lookup per second.
`MISHKA_WEATHER_GEOCODER_URL` accepts a compatible HTTPS reverse-JSONv2 endpoint
or an empty value to disable lookup. Missing city data never justifies returning
local weather for a different named city. See [WEATHER_CONFIGURATION](WEATHER_CONFIGURATION.md).
Geodata: [OpenStreetMap contributors](https://www.openstreetmap.org/copyright);
[public Nominatim policy](https://operations.osmfoundation.org/policies/nominatim/).

## Deployment and recovery boundary

The working installation runs at `/home/server/mishka` (WSL Ubuntu-24.04,
user `server`) through `./start.sh` / the configured `MISHKA-Stand` task.
Only one instance may own ports and devices.

`/home/server/mishka-stable` is the separately verified, immutable recovery copy
of `a348c21`. It is not a second runnable installation. Restore to the original
`/home/server/mishka` path with the current owner stopped; absolute paths and
virtual environments must retain that canonical location. Preserve the existing
working tree reversibly before any restore, then verify source, private pins,
normal-task startup, READY, and relevant scenarios. Detailed procedure:
[OPERATIONS](OPERATIONS.md).

The copy contains the application tree and its local runtime dependencies. It
is not an operating-system backup: system Python/CUDA, Ollama and its model store,
and retained external voice/training/Max dependencies remain separate. Restoring
source does not restore all host services or prove acoustic acceptance.

## Development checks

Use [AGENTS.md](../AGENTS.md) for ownership and project invariants. Choose regression
coverage by the changed entry point: controller events, native PCM, providers,
browser behavior, or physical hardware. Examples:

```bash
.venv/bin/python -m pytest -q tests/test_personal_story_terminal_fence.py
.venv/bin/python -m pytest -q tests/test_native_echo_frontend.py
.venv/bin/python scripts/validate_audio_catalog.py
```

A test fixture, browser simulator, native output callback, physical button,
acoustic microphone path, and human listening are different acceptance layers.
`/ready` and `/stand/health` report software/component state; neither replaces
those scenario checks. Never put visitor audio, transcripts, UIDs, or credentials
in test evidence or repository screenshots.
