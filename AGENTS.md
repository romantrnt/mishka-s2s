# MISHKA engineering rules

## Scope and Git

- Continue the task's existing branch. Preserve unrelated edits; do not create extra feature branches unless explicitly requested.
- Deployment and publication to `main` require a direct user request. Never force-push, rewrite history, or delete existing branches/tags.
- Read [operations](docs/OPERATIONS.md) before changing launch or deployment. For this branch use the [Clinical runbook](docs/clinical-baseline-ru.md) and the one scheduled Clinical owner. The WSL account owns `~/mishka-clinical`. Legacy Mishka and Expo launch commands target different installations.
- Do not stop or change a stand during an active visit. Never stop, recreate or delete RunPod pod `fihihgl91rnwu4` as part of this project.
- Preserve verified restore copies and external dependencies. Do not launch `/home/server/mishka-stable`; restore it to the original path in a guarded idle window. Never polish the stable copy.

## Runtime and data

- Preserve the explicitly configured voice, model/adapter/reference/recipe identities, dedicated environments and license files. The protected `vox555` route is a rollback anchor; do not overwrite it or enable automatic voice fallback. Keep RVC off, Whisper `large-v3-turbo`, `qwen3:14b` and mandatory input/output validation unless the user explicitly changes that scope.
- Do not change calibrated audio, USB IDs, firmware, pinout, active `.env`, validation or host policy merely to obtain a production/readiness label. Work against the connected old phone enclosure.
- Max is an external contract: never edit its code/database. Never invent clinic, doctor, room, appointment, city or weather facts when data is absent.
- Secrets, real profiles, RFID UID, visitor transcripts/audio, private journals and downloaded weights stay outside Git and shared reports. Keep `NO_VOICE_RECORDING=true`. Operational INFO logs and an explicitly authorized private session journal are separate; see [session journal](docs/session-journal.md).
- A validated RFID during a guest visit may update authorized name/age without resetting the activity. Failed/pending scans retain the guest visit; replaced cards must not leak prior identity or async facts.

## Phone behavior

- Preserve all four entry combinations: handset up/down × authorized/guest. Menus, games, stories, day, return and end remain usable by buttons without microphone access.
- Handset down has no ordinary speech/capture. Root remains lit/selectable. Recorded/authored stories, talk/ask and day retain the selection and invite pickup with the existing `ringtone.wav`, the sole down-handset audio exception. Chooser digits fade gently; back 7 stays steady and cancels the invitation. Browser audio controls cannot bypass handset requirements.
- Down-handset games remain silent light games: 1 free lights, 2 catch light, 3 repeat pattern, 4 find pair, 5 press together, 7 back. Up-handset keeps its five existing activities.
- Root controls retain 2 recorded stories, 3 authored stories, 4 tell-or-ask and 5 help; preserve PHRASE_008 and corresponding controls. Day retains schedule/date/weather slots 1/2/3 and back 7, with honest missing-data replies.
- Button 7 short press performs its contextual action, including quiz answer 7. Hold shows progress and exits automatically at the final fill using controller timing; release cannot undo or repeat a committed exit. Silent held-6 entry uses the same commitment boundary.
- Name onboarding uses ambient breathing without a help key. A fresh button skips the name; its remaining held/release edges cannot select age.
- Recorded stories use verified assets, never LLM substitutes. Active playback survives the idle timer; paused stories expire after 120 seconds.
- Lighting remains binary for logical channels 0..17, with independent fill/digit/emblem roles; off-state is dim/gray. Wire state 2 is opt-in `LIGHTING_DIGIT_MODE=fill_color`; default legacy remains 0/1. Preserve [digit contract](docs/digit-contract.md).
- Voice navigation is contextual: ordinary conversation, quotations and negations are not commands. Activities opened from a conversation return there with bounded authorized context. Entry/return speech names the section briefly. Delayed speech/audio cannot survive a later navigation, hangup or owner change.

## Verification

- Use the existing architecture and the smallest coherent change. One writer owns overlapping files; review actual diffs and failure/cancellation boundaries independently for substantial changes.
- Run affected Python/Node checks and inspect the rendered UI. Distinguish synthetic/controller/native evidence from physical buttons, RFID, microphone, receiver audibility and optical acceptance. READY alone is not physical or production acceptance.
