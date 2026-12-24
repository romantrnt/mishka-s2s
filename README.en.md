# MISHKA

[Русский](README.md) · [English](README.en.md) · [简体中文](README.zh-CN.md)

A children's phone with seven buttons, light controls, and Russian speech.
Children can talk, play, listen to recordings, and choose new stories. Adults
manage the installation through a separate web console. Content and scenarios
account for the child's age. These three documentation languages do not change
the phone's Russian language.

![Interactive MISHKA phone model](docs/images/phone-demo-desktop.png)

[Open the phone model](https://romantrnt.github.io/mishka-s2s/docs/phone/) ·
[Mobile view](docs/images/phone-demo-mobile.png) ·
[Model source](docs/phone/) ·
[Architecture](docs/architecture.md) ·
[Open the repository in GitDiagram](https://gitdiagram.com/romantrnt/mishka-s2s)

The model demonstrates the enclosure and controls without connecting to the
working installation. It does not test its microphone, RFID, or physical lights.

## What the phone does

- Conversation and a “Tell or ask” section, with voice navigation and a return to the menu.
- Five voice/light games with the handset lifted, plus a separate set of silent games on hook.
- Narrated story recordings from a verified catalog.
- Five authored plots per visit. Custom topics require separate release approval.
- “My day”: available information, date, and weather; missing facts stay unknown.
- Guest visits or personalization from the external Max client's ready-made JSON profile.

The [phone guide](docs/product-guide.md) explains buttons, pause, exit, and error
recovery. Buttons support ordinary navigation without a microphone; free
conversation and the word game require speech. The detailed phone guide is in Russian.

## View the model without voice models

The static demo reuses the Three.js enclosure. Lift the handset, press buttons,
change the lights, or adjust the view. Its UI is Russian; it has no audio, ASR,
or LLM connection. From the repository root:

```bash
python3 -m http.server 4173 --bind 127.0.0.1
```

Open the [local model](http://127.0.0.1:4173/docs/phone/).

## Current workstation
The working branch and installed checkout are `mishka-clinical`. The verified AG snapshot was promoted; the earlier Clinical rollback remains in commit history and the preserved backup. Running Clinical does not require the archival AG checkout. On the provisioned Windows stand, **MISHKA-Clinical-Boot** owns the server; the panel does not. [Verify the running version](docs/OPERATIONS.md#clinical-workstation). [Server Desk: voice, USB and GPU](docs/server-desk.md).

## Earlier mishka-clinical build

The historical [phase 2 candidate](docs/clinical-product-ru.md) built on `c4587ba`. It updates guest introductions, conversation topics, help priority, silent story controls and console status. The [listening kit](docs/clinical-voice-quality.md) uses the existing VoxCPM RU / C21 voice. The [Clinical matrix and instructions](docs/clinical-baseline-ru.md) and [eleven test groups](tests/clinical-baseline.txt) cover guest and card entry, speech, controls, lighting, activities and help with simulated hardware and services.

The earlier documented installation was `742507a` on 19 December 2026 at 03:39 Moscow time. Verify the current phone revision independently. Acceptance requires checking the running process, exercising the device and observing the operator console. Custom topic 6 in the authored story menu remains gated.

## Run

On `mishka-clinical` start with the [Clinical runbook](docs/clinical-baseline-ru.md). Check the provisioned site profile without starting a process. A single Windows task owns startup.

```bash
cd ~/mishka-clinical
.venv/bin/python deploy/clinical/boot.py plan
```

Requirements: Python 3.12, a local `.venv`, GPU-compatible `torch==2.8.0` /
`torchaudio==2.8.0`, [requirements.txt](requirements.txt), local models, and a
configured private `.env`. For a new checkout:

```bash
python3.12 -m venv .venv
# Install the torch/torchaudio pair suitable for your GPU first.
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
chmod 600 .env
```

Configure the operator token, model paths, and actual devices before starting.
The [template](.env.example) does not replace a working installation's profile.
The current voice route uses Shtorm VoxCPM2-RU with the C21 `continuation_only`
recipe, Whisper `large-v3-turbo`, and Ollama `qwen3:14b`; RVC is off. Input,
model-output, and contextual-action validation are mandatory. See
[OPERATIONS](docs/OPERATIONS.md) for provisioning, hardware, and recovery, and
[experimental-voice](docs/experimental-voice.md) for the voice setup.

The generic template uses port `8000` and profile `production_candidate`. Clinical requires a site profile and port `18025`. Preserve the installed `.env` and verify the actual listening address against the running process.

`/console` is the phone
interface; `/console/operator` is the operator console. Control requires
authentication. `/ready` reports software readiness, not receiver sound quality.
The launcher enforces one owner and does not change the ALSA mixer.

## Documentation and checks

[Phone guide (Russian)](docs/product-guide.md) · [Code architecture](docs/architecture.md) ·
[Voice navigation](docs/voice-navigation.md) ·
[Operator settings](docs/operator-runtime-settings.md) ·
[External JSON profile](docs/MAX_JSON_RUNTIME_RU.md) ·
[Recording catalog](docs/recorded-audio.md) · [Web phone](docs/remote-phone-ui.md)

Choose tests for the scenario being changed:

```bash
.venv/bin/python -m pytest -q tests/test_personal_story_terminal_fence.py
.venv/bin/python scripts/validate_audio_catalog.py
```

The local Mermaid source is [docs/architecture.mmd](docs/architecture.mmd).
GitDiagram is a separate external way to build an overview of this public
repository. Its link does not establish that the service has generated a current diagram.

Secrets, weights, UIDs, and visitor data stay out of Git. Raw visitor audio is
not recorded (`NO_VOICE_RECORDING=true`). The separately enabled private text
journal is described in [session-journal](docs/session-journal.md).

A native software scenario is different from a child holding the phone.
Child ASR, audibility, RFID, and physical lights require separate hardware
acceptance. The acoustic path may still recognize the phone's own speech;
`AEC.ready` confirms timeline synchronization, not removal of echo. MISHKA does
not diagnose or send messages to adults: its local help asks for a nearby adult.
