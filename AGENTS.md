# MISHKA — Engineering Rules (Antigravity)

- **Branch & Git safety**: Continue the existing branch `ag/mishka-polish-20261201`, as Roman explicitly requested in the 2026-12-02 Antigravity handoff. The earlier `mishka-after-25-11` rule is historical. Reuse it for workers and later fixes; do not create additional feature branches. Publish to `main` only when Roman explicitly asks for that publication. Never force-push, rewrite history, or delete branches or existing tags. Never commit secrets, tokens, SSH keys, or real child data/audio.
- **Runpod & Live Stand safety**: Never stop, recreate, or delete Runpod pod `fihihgl91rnwu4`. Do not deploy, restart the app, or run tests against the live stand while Roman is testing unless explicitly signaled.
- **Max isolation**: Never modify external Max code or Max database. Treat Max profile JSON as an external contract.
- **Voice & ASR stack**: Preserve the current explicitly configured route and voice conversion OFF. The 2026-12-02 task permits the isolated Shtorm RU candidate alongside the protected `vox555` auditory anchor/rollback; verify actual model/adapter/reference hashes and exposure, rather than equating step150/600/255/555. A/B metadata or WER does not establish listening approval. Never overwrite the protected old routes or add automatic Silero/RVC fallback. The older Silero rule in recovery material is historical. Preserve Whisper `large-v3-turbo`, `qwen3:14b` and mandatory input/output validation.
- **Truthfulness & boundaries**: Never invent weather, city, temperature, doctor, room, or appointment time when keys/coordinates/fields are absent. Separate local mock, CPU app, Runpod pipeline, native browser, physical board, and human audio evidence.
- **Product UX invariants**:
  - Support all 4 entry combinations: handset UP/DOWN × authorized/guest.
  - Ordinary actions (menu, games, stories, "Мой день", return, end, new session) must work via buttons even without microphone access; live voice is primary for free dialogue and word game.
  - Handset DOWN has no ordinary speech/capture. Root stays fully lit and selectable. Recorded/authored story, talk/ask and day selections invite pickup with the exact existing ringtone.wav (the only down-handset audio exception), then launch the retained selection on lift. Chooser digits fade gently; back7 stays steady and cancels the invitation. Game chooser DOWN uses silent light games: 1 free_lights, 2 catch_light, 3 repeat_pattern, 4 find_pair, 5 press_together, 7 back. Handset UP keeps the original five activity assignments. Browser audio controls cannot bypass handset requirements.
  - Main7 has stable schedule/date/weather slots1/2/3 and back7, even when configuration or facts are missing; answer absence honestly and never advertise doctor names as an actual dated schedule.
  - Validated RFID during an active guest visit overrides declared name/age without resetting the current activity. Failed/pending scans retain the guest visit; previous private identity and async facts must never leak across card replacement.
  - Name onboarding uses ambient breathing, with no separate help key. Any fresh button skips the name; its held/release edges never select age. Age selection keeps its existing behavior.
- Recorded stories must play from verified assets, never improvised by LLM. Active playing story is not cut by idle timer; paused story ends after 120s idle.
  - Button 7: short press performs contextual action (answer 7 in quiz, etc.); hold shows clear light progress and exits automatically when the last fill lights, using the current controller timing. Release after commitment cannot cancel or repeat the exit. Silent entry with held 6 commits at the same final-fill boundary.
  - 18-LED board logical state stays binary (`element_id,state,transition_ms`, IDs 0..17). Fill, digit, and emblem are independent; off-state is dim/gray. Serial digit wire state 2 is opt-in via LIGHTING_DIGIT_MODE=fill_color only; default legacy remains 0/1. See docs/digit-contract.md; physical firmware/color acceptance is separate.
- **Coordination**: One writer per overlapping file set. Independent QA/reviewer inspects actual diffs and edge-case scenarios, not author summaries.

## Canonical deployment
- Current source checkout: `/home/khugardin/Documents/AG/Mishka-Voice-Parity`; development branch `ag/mishka-polish-20261201`. The completed consolidation was published to `main`; that does not authorize publishing later development there.
- The only working server checkout is `/home/server/mishka` (WSL Ubuntu-24.04, user `server`). Launch with `./start.sh`; keep its `.venv`, models, data and private `.env` self-contained. Preserve one reversible external snapshot before switching; remove only proven obsolete project copies after acceptance. Never remove the sole copy of data or touch unrelated directories.
- Root controls: 2 recorded stories, 3 local authored new stories, 4 tell-or-ask, 5 help. Keep recorded PHRASE_008, menu text, controls and timing aligned.
- `start.sh` loads the same strict dotenv as the Python entrypoint before imports, respects explicit process overrides, checks single ownership/port, and never changes ALSA capture or gain.
- Work against the connected old phone enclosure until Roman says otherwise. Do not assume a different board, firmware or pinout from historical profiles.
- Local author-name library and synthetic integration profiles are allowed; visitor names/audio/UID/transcripts/secrets stay outside Git, logs and shared notes.
- Operational INFO logs and the opt-in private session journal are separate. Keep `NO_VOICE_RECORDING=true` and journal disabled. Mandatory output safety/initiative validation must not be disabled as an optional quality check.

## Current voice-navigation work
- With the handset up, support contextual voice navigation, activity selection, pause/resume/exit alongside buttons. Ordinary conversation, quotes and negated requests must not become navigation commands.
- Activities called from conversation return to that same conversation with bounded session memory and authorized available facts. Missing clinic, weather or schedule information stays missing.
- Entry/return speech identifies the current section briefly; stale transition speech must not queue after a later navigation or hangup.
- Pending decisions about button 7 and menu-number lighting are outside this task. Preserve their current behavior; do not treat historical implementations as permission to resolve those decisions.
