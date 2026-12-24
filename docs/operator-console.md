# Operator screen

## Which screen am I looking at?

The operator desk is at `/console/operator`; the phone and its controls are at `/console`. In the new desk, open **Настройки → Версия интерфейса** to choose **Исходная**. In the original desk, **Новый интерфейс** takes you back. Changing the appearance does not change roles, server settings or the session.

The diagnostic grid shows the last requested state of 18 channels, not a sensor measurement. “Выкл.” is an explicit zero; “Нет данных” means a valid state has not arrived, including after a disconnect. If all channels are unknown, check connectivity before interpreting the drawing. The token readout counts token events in the retained diagnostic window; it is not tokens per second or a lifetime total.

## When the light controller is slow or disconnects

The technical view distinguishes a pending standby frame, a write timeout and a transport failure when the verified light controller is still present. If a hardware stop also interrupts audio, check light power and the controller cable first. The automatic hardware monitor retries. Wait for readiness before starting a new call. If the handset is still up after the hardware recovers and there is no safety signal, put it down and wait for idle. A hardware retry never acknowledges adult assistance.

A hardware warning is amber. An active help request, safety signal or visit notice has priority over hardware instructions. The light count is a requested target. It is hidden when lighting is unavailable. Host queue completion cannot establish physical brightness. Sample, event and journal times use Saint Petersburg local time (MSK) even on a remote browser. The operator view exposes only the bounded lighting check, without a serial path or exception text.

Open `/console/operator` from the **Оператор** link in the phone panel. It uses the existing private stand authentication. HTML, assets and `/stand/operator` fail closed if no stand token is configured. The remote gateway keeps its existing strict cookie/origin rules; no token is placed in a URL or browser storage.

The page polls the read-only `/stand/operator` endpoint once per second while visible. It never connects to the phone WebSocket and cannot take microphone, playback or control ownership. Diagnostics remain available while the main runtime is warming or degraded.

The timeline contains accepted canonical events, state changes, component health and fixed component-level errors. It is not a tail of process log files, a transcript, raw UART or provider text. Only fixed enums and bounded numeric metadata enter the projection; names, RFID UID, profile/session IDs, paths, exception messages, conversation content and secrets are omitted. Existing optional conversation journaling remains disabled by default and is not enabled by this screen.

At most 240 observations live in process memory. Cursors stay monotonic across session resets; a process restart creates a fresh stream. The UI identifies an evicted cursor or restarted stream and refreshes the bounded history. There is no disk persistence or cross-process history. Reloading the page can recover retained observations, including a signal raised before the page opened.

Local Help has separate lanes:

- Home 5 opens a neutral, reversible conversation. A red provisional notice says «Ребёнок нажал помощь» (or «Открыт раздел помощи» for a voice opening). It is not an emergency or proof of delivery. Back, a clear refusal or ending the visit clears that opening; silent entry allows Back or lifting the handset. Buttons, an isolated “yes” and unverified chatter cannot confirm an adult request.
- A verified conversation produces a separate non-blocking notice. Specific complaints and possible distress retain their existing, more informative notices. Back does not erase these visit notices; ending the visit retires them.
- An explicit spoken request for help or an urgent safety determination keeps the existing local stop and nearby-adult guidance until hangup or authorized reset. Escalation from a provisional opening keeps its episode number; older, unrelated alerts keep their priority.

The operator endpoint reflects a committed transition immediately. The visible read-only console refreshes on the next poll; rapid open/close events still appear in the bounded timeline. A synchronous, in-memory observer runs after transition authorization and before audio cleanup awaits, so an urgent signal does not wait for old playback to drain. Leaving the safety state or resetting/ending the session ends the current signal; history explicitly states that adult assistance is unconfirmed. There is no delivery, acknowledgement or help-completed action. On a lost connection, the last signal is marked stale rather than resolved.

Checks: `python -m pytest -q tests/test_operator_console.py` and `node tests/operator_console_regression.js`. Related safety, stand-auth and session lifecycle tests remain applicable. Browser rendering and real garage deployment are separate evidence from local synthetic tests.

For pronunciation diagnostics, authenticated `GET /stand/operator/public-menu-audio?content_id=MENU_FIXED_STORY&age_band=3-5&page=0&format=metadata` describes already cached public story-menu audio. `format=wav` returns IEEE float32 WAV with the same cached PCM bits, before playback gain and fades. The six fixed `SECTION_*` cues are also supported; private speech and arbitrary text, paths or session selectors are rejected. Metadata includes the configured conditioning mode and recipe hash, without the private reference transcript. The endpoint neither synthesizes nor plays audio and does not change cache order. A cold or replaced entry returns 404; complete the normal menu playback before exporting it. Restart clears this RAM cache, so a subsequent capture is a new generation and cannot prove the exact PCM of an earlier incident. Source PCM and successful playback counters do not establish human hearing or pronunciation quality.
