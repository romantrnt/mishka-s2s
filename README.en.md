[**English**](README.md) · [Русский](README.ru.md) · [简体中文](README.zh-CN.md)

<div align="center">


# MISHKA

<img src="docs/images/showcase/partners.png" width="490" alt="Наше Здоровье × ARCHIDIGITAL">

**A voice phone for a children’s clinic.**

[![Expo: Phone](https://img.shields.io/badge/Expo-Phone-007D79?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/) [![Expo: Operator](https://img.shields.io/badge/Expo-Operator-365B82?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) [![Python: 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/romantrnt/mishka-s2s/blob/mishka/requirements.txt)

</div>

Pick up the handset or start with the keypad. MISHKA introduces itself in Russian, then offers a conversation, a story or a game. The seven illuminated keys give children another way to navigate. A separate screen shows the operator what is happening on the phone.

The browser previews show the Expo interface without a backend. The physical prototype appeared at [MedTravelExpo 2026, booth 11B045](https://www.zdravo-expo.ru/common/img/uploaded/exhibitions/zdravookhraneniye/doc_2026/guide_rnz26.pdf#page=24).

These README languages describe the documentation; the phone speaks Russian.

## On the handset

| | What happens |
| --- | --- |
| **Talk** | Ask a question, switch activities by voice, or use the keypad to navigate. |
| **Play** | Answer through the handset or press a key. The lights show which controls are active and respond to play. |
| **Listen** | Play recorded stories or request one on a topic of your choice. |
| **Start a visit** | Use guest mode, or adapt the greeting and activities when a profile is available. |
| **Operate** | Follow the active session and device status. Phone settings stay in the phone console. |

[Controls and scenarios](docs/product-guide.md) · [Operator console](docs/operator-console.md) · [Session journal](docs/session-journal.md)

## Under the hood

`Handset microphone → Whisper → scenario + dialogue model → Russian speech synthesis → earpiece`

- The Python application owns the session. It decides if a recognized request is valid in the current scenario; the language model does not drive the hardware.
- The documented local voice setup uses Whisper large-v3-turbo, Ollama and Shtorm VoxCPM2-RU. Recorded prompts and generated replies have separate sources but run through the same session.
- The device layer reads the handset switch and keypad, and sends lighting commands. HTTP and WebSocket connect the two consoles to the runtime.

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
