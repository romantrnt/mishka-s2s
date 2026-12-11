<img align="right" width="96" height="96" src="docs/readme/mascot.png" alt="">

# MISHKA

**A voice phone for a children’s clinic.** Pick up the handset to talk, play a game or hear a story in Russian. Seven illuminated buttons give visitors another way to navigate.

[**Try the phone**](https://romantrnt.github.io/mishka-s2s/docs/expo/) · [**Open the operator console**](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) · [Expo source](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo)

<img src="docs/images/showcase/partners.png" width="325" alt="Наше Здоровье × ARCHIDIGITAL">

[Русский](README.ru.md) · [简体中文](README.zh-CN.md) · [MedTravelExpo 2026, booth 11B045](https://www.zdravo-expo.ru/common/img/uploaded/exhibitions/zdravookhraneniye/doc_2026/guide_rnz26.pdf#page=24)

The browser demos show the console interface. The handset and physical lights run on the installation.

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
