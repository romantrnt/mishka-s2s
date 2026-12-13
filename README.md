[**English**](README.md) | [Русский](README.ru.md) | [简体中文](README.zh-CN.md)

<img align="right" width="96" height="96" src="docs/readme/mascot.png" alt="">

# MISHKA

[![Python: 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/romantrnt/mishka-s2s/blob/mishka/requirements.txt) [![Expo: Phone](https://img.shields.io/badge/Expo-Phone-1D7565?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/) [![Expo: Operator](https://img.shields.io/badge/Expo-Operator-644C98?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html)

**A voice phone for a children’s clinic.** Pick up the handset to talk, play a game or hear a story in Russian. Seven illuminated buttons give visitors another way to navigate.

[**Try the phone**](https://romantrnt.github.io/mishka-s2s/docs/expo/) · [**Open the operator console**](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) · [Expo source](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo)

<img src="docs/images/showcase/partners.png" width="325" alt="Наше Здоровье × ARCHIDIGITAL">

[MedTravelExpo 2026, booth 11B045](https://www.zdravo-expo.ru/common/img/uploaded/exhibitions/zdravookhraneniye/doc_2026/guide_rnz26.pdf#page=24)

The browser demos show the console interface. The handset and physical lights run on the installation.

The physical prototype was shown at MedTravelExpo 2026. These README languages describe the documentation; the phone speaks Russian.

## On the handset

**Lift → listen → speak or press a key.** The phone introduces itself in Russian. Voice and the seven illuminated keys offer two ways into the same activities.

| Try this | What the phone does |
| --- | --- |
| Ask a question | Answers in the handset. In a guided activity, a clear request can take you to another mode. |
| Play a game | Starts the interaction, accepts a spoken or button answer, and uses the lights to show the active controls. |
| Ask for a story | Plays a recorded story or accepts a subject for a generated one. |
| Visit as a guest | Runs without a profile; a recognized profile can adapt the greeting and activities. |

The operator follows the session separately. Phone settings live in the phone console. [Controls and scenarios](docs/product-guide.md) · [Operator console](docs/operator-console.md) · [Session journal](docs/session-journal.md)

## Under the hood

```text
microphone → Whisper → session router → dialogue or scenario
                                               ↓
earpiece   ← playback ← recorded prompt or synthesized reply

handset switch + keypad → session router → lighting controller
phone + operator console ← HTTP / WebSocket → runtime
```

The Python runtime owns state and hardware actions. Whisper provides a transcript; the session decides what it means here. The documented voice stack uses Whisper large-v3-turbo, Ollama and Shtorm VoxCPM2-RU. Recorded prompts and synthesized replies share the session playback path.

[Architecture](docs/architecture.md) · [Voice pipeline](docs/experimental-voice.md) · [Device contract](docs/remote-device-contract.md)

## Run the stand

On a prepared host, run `./start.sh`. A new installation needs Python 3.12, compatible PyTorch and GPU drivers, local models and a configured `.env`. Follow the [setup and recovery guide](docs/OPERATIONS.md) and the [environment template](.env.example).

The console routes are `/console` and `/console/operator`. Use `/ready` for software status and check sound, handset, lights and RFID on the unit itself.

[`mishka`](https://github.com/romantrnt/mishka-s2s/tree/mishka) is the main branch and the Pages source. [`mishka-expo`](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo) is the recovered exhibition source.

## Console previews

<table>
<tr>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><img width="480" src="docs/images/showcase/phone.webp" alt="Phone console"></a></td>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><img width="480" src="docs/images/showcase/operator.webp" alt="Operator console"></a></td>
</tr>
<tr>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><strong>Phone console</strong></a></td>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><strong>Operator console</strong></a></td>
</tr>
</table>
