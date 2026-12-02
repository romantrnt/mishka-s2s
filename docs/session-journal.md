# Session journal

`SESSION_JOURNAL_MODE` is the only collection setting. It defaults to `off` in code and `.env.example`. The old `DIALOGUE_JOURNAL_ENABLED` environment variable is ignored, even when `true` or malformed. Its deprecated settings field remains for source compatibility; application collection must never consult it. Existing deployments are not enabled or modified by this change. `NO_VOICE_RECORDING=true` remains mandatory.

`MISHKA_LOG_LEVEL=info` selects the operational log level; it does not enable journal collection or expose response text in technical/child panels. The private journal is a separate authenticated operator view. Set `SESSION_JOURNAL_MODE=session` for active-visit RAM or `SESSION_JOURNAL_MODE=file` for RAM plus private JSONL only when collection is explicitly authorized. `off` returns no events and clears the operator journal display; ordinary technical logs and child WebSocket messages remain text-redacted independently of this setting.

| Mode | Active-visit RAM | Files |
| --- | --- | --- |
| `off` | No retained events, text or visit state | No journal filesystem operations or jobs |
| `session` | Detailed events for the active visit | No journal filesystem operations or storage jobs |
| `file` | The same detailed events | Private append-only JSONL, one file per visit |

`DIALOGUE_JOURNAL_DIR` remains the file-mode directory setting, defaulting to `runtime/private/session-journal`. Session mode does not even resolve or construct this path. Operational metadata logs are separate and do not contain this journal. No summary, transcript export, retention daemon or duplicate summary file is created.

## API and ownership

Construct `SessionJournal(root=Path(...), mode="off" | "session" | "file")`. There is no `enabled` constructor alias.

- `append_event(visit_id, event) -> bool` validates and appends one event synchronously. A fresh opaque visit UUID comes from the application, never a reusable session ID, RFID UID or profile reference.
- The first event must be `{"kind":"lifecycle","state":"started"}`. Other events cannot open an inactive visit. A duplicate start does not reset an active visit. After `finish`, late input/output/game/error events cannot reopen it. The caller must use a fresh UUID for a subsequent start and fence old asynchronous callbacks against their original visit owner.
- `snapshot(visit_id) -> {mode, events, error, unsaved}` returns defensive copies. `error` is `null` or `{code,message}` with a fixed Russian message. `unsaved` is true when file mode has RAM events not committed to disk. The backend does not expose a path, profile reference or storage key; the authenticated application may attach its active `visit_id` for panel replacement.
- `finish(visit_id) -> bool` removes the visit's events and text from RAM. An existing JSONL file remains. It returns false when retained file-mode events were not all saved. It does not create a summary or make a failed file complete. Session finish performs no disk operations. `close()` clears all active RAM and closes the file directory descriptor; no further appends are accepted.
- `append_turn(visit_id, role, text)` is only a legacy call-shape wrapper for an already active visit: `user` becomes input/text, `assistant` becomes output/dialogue. It has no separate enable flag.

The application owns the visit lifecycle, canonical admission and sensitive-output provenance. It reserves the visit owner and observation timestamp before external awaits, preserves FIFO event order and hides a closed visit from the operator immediately. Session-mode append/finish can run synchronously. File-mode append and ordered finish must use the existing journal worker off the event loop; the class itself creates no tasks or worker threads. A finish must drain previously reserved file writes before clearing backend RAM. Late callbacks must neither open nor append to a new visit that reuses the same application session ID.

## Event records

Every record has a backend-assigned, one-based `sequence` and `at`, an ISO8601 UTC timestamp. The caller may reserve `at` on observation (`...Z` or `...+00:00`, up to six fractional digits); the backend validates and retains it, so delayed disk writes do not replace observation time. Without it, append assigns current UTC. Callers cannot supply `sequence`. Sequence determines journal order if the system wall clock changes.

Only the following per-kind fields are accepted. Every kind also permits an optional bounded human `label`. Unknown fields and invalid types reject the entire event; arbitrary objects are never stringified.

| `kind` | Required fields | Optional fields |
| --- | --- | --- |
| `input` | `source`: `voice`, `text`, `button`, `handset` | `text`, `button_id` (1–7), `edge` (`pressed`, `released`, `hold`), `handset` (`up`, `down`), `recognized` (boolean), `confidence` (finite 0–1) |
| `decision` | `accepted` (boolean) | `action`, `reason`, `code`, `from_mode`, `to_mode` |
| `output` | `source`: `recorded`, `generated`, `authored`, `dialogue` | `text`, `response_id`, `state` (`planned`, `queued`, `dispatch_started`, `started`, `completed`, `cancelled`, `failed`) |
| `playback` | `state`: `queued`, `dispatch_started`, `started`, `completed`, `failed`, `cancelled` | `response_id`, `duration_ms` (nonnegative integer) |
| `game` | `phase`: `started`, `question`, `answer`, `result`, `hint`, `round`, `completed`, `cancelled`; `game_id` | `game_name`, `round` (nonnegative integer), `question`, `answer`, `hint`, `text`, `result` (`correct`, `incorrect`, `accepted`, `rejected`, `unknown`, `skipped`) |
| `lifecycle` | `state`: `started`, `ended`, `reset` | — |
| `error` | `code` | `stage`, `reaction` |

Voice input requires `recognized`; true requires text, false forbids invented text. Text input requires text; button input requires `button_id`; handset input requires `handset`. ASR text is an unverified hypothesis, not a fact about the child. Planned speech is not playback, and completed playback does not prove a person heard it.

Application game rounds are displayed from **1**. An answer/result belongs to the question's round before advancement; the next question uses the next round, and completion does not invent an extra round. Silent light tasks and timer hints describe actual engine targets/patterns and are labelled separately from spoken output.

The 102 approved catalogue PHRASE entries have exact manifest transcripts eligible only for a matching verified asset; native dispatch additionally checks the rendered WAV hash. The five long recorded stories have no approved exact transcript: their journal records contain the verified title and “точный текст записи недоступен”. Full verbatim coverage of those recordings remains unavailable.

Ordinary validated response text is visible verbatim in both `session` and `file`, whether the visit is guest or named. A name/profile alone does not hide a reply or typed initiative offer. Known approved ordinary name/age speech can be recorded when its rendering caller supplies the exact validated text; a missing transcript is never reconstructed from a profile or guessed.

Clinical protection follows the actual source: card-doctor and private-schedule rendering keeps explicit private provenance, labels and playback phases without its medical text. A current owned clinical output is also a conservative per-output guard; it ends with that owner and does not mark the whole named visit private. The ordinary model receives bounded name/age/interests/accessibility context, while clinical typed receipts and completed-delivery history contain only `private_values=withheld` and status labels. Doctor/appointment values from the card are not passed to its prompt/history. The journal does not classify doctor names with regexes or copy profile/card blobs. Explicitly opted-in ASR hypotheses remain verbatim.

Text fields preserve approved text verbatim, including whitespace. There is no regex redaction or inferred clinical summary. The trusted caller may omit output text and retain label/source/state for actual private/clinical provenance or an unknown transcript. The journal must never receive profile blobs, RFID UIDs, credentials, raw audio, raw model output or exception bodies. Identifier fields (`code`, `stage`, `reaction`, actions, modes, response/game IDs) accept only 1–128 ASCII letters/digits/`_.:-`; callers supply fixed application codes, never encoded private data or exception strings. Labels and game names are limited to 256 characters; other text fields to 16,000. Text over a limit is rejected, never silently truncated.

## Limits and file failures

RAM is bounded at 2,048 events and 1,000,000 supplied string characters per visit, with at most 32 concurrently active visits. Reaching a limit produces visible `overflow`; existing events stay intact. Finished visits free their slots, so there is no lifetime limit of 32 visits.

File mode reuses descriptor-based directory walking with `O_NOFOLLOW`, private `0700` directories, `0600` regular single-link files, random-runtime HMAC filenames and serialized append/fsync. Symlinks, FIFOs, hardlinks and nonprivate storage are rejected without changing their permissions. Before each append, the previously committed file device/inode/length must still match; replacing or truncating a private regular file is an explicit failure, never a successful partial transcript. A partial write is rolled back to the prior file length. If rollback fails, that visit stops disk writes; its RAM events remain available and visibly unsaved.

A file error does not remove the observed event from RAM or crash the product. `append_event` returns false, and snapshot reports `file_unavailable` with “Файл журнала недоступен. Несохранённые события остаются только в памяти.” and `unsaved=true`. A subsequent append can retry the entire unsaved tail after a recoverable failure, preserving order without duplicates. Healthy file-mode JSONL records are exactly the records returned to the UI; a failed write explicitly marks their temporary divergence. Finish clears RAM even when a file remains incomplete.

Other fixed status codes are `overflow`, `invalid_event`, `invalid_visit` and `closed`. Error statuses contain no underlying exception, transcript, filename or credential. A blocked filesystem operation has no independent backend deadline; offloading and shutdown/drain policy belong to the application.

## Local verification

`tests/test_session_journal.py` covers all three modes, full event/file equivalence, verbatim text, observed timestamps, end/late-event isolation, more than 32 sequential visits, concurrent ordering, visible limits, strict/private schemas, symlink/FIFO/hardlink/permissions failures, partial-write rollback/recovery and poisoned storage. `tests/test_session_journal_config.py` checks the single mode control and fail-safe legacy behavior. These synthetic tests do not establish deployment enablement, operator authentication, actual speech/device completion or human hearing; application and operator integration require their own checks. Deployment enablement must be checked separately. Roman explicitly authorized file-mode collection on the garage stand on 2026-12-02: `SESSION_JOURNAL_MODE=file`, `MISHKA_LOG_LEVEL=info`, `NO_VOICE_RECORDING=true`. `file` is not a valid operational log level. The operator journal shows the active visit; completed visits remain in private JSONL, with no archive browser in the current panel.
