# Recorded story media

The recorded-story menu reads [fixed_manifest.json](../content/stories/fixed_manifest.json).
Each selected file must match its full SHA256 before playback. The catalogue has
five entries; the historical ID `fixed_neznayka_v1` deliberately identifies the
current recording **«Телефон»**. Keep the ID stable when changing its title or media.

The December 4 audit of source `a348c21` found 11 WAV files, totalling
140,648,892 bytes. The local paths, sizes and file hashes match the complete
stopped server snapshot, including ignored paths. There are no additional
recorded-story files in that snapshot. There are no byte-identical or
PCM-identical duplicates among these 11 files.

The December 12 repository cleanup keeps only the five manifest-selected files
in the working tree (76,937,940 bytes). The other six recordings are historical
sources or replaced selections, not additional menu choices. Their 63,710,952
bytes remain in Git history at `b6fc16e70d122231bb0278e98f2fa232f6d7dfef`.
Both `mishka` and `mishka-expo` contained the same 11 files and manifest before
this cleanup.

## Current files and purpose

All files below were audited under `assets/stories/` and contain mono PCM16 at 24 kHz.
Only the five **Active slot** files remain in this checkout; **Historical** files
can be recovered from the pinned commit without changing branches:

```sh
git show 'b6fc16e70d122231bb0278e98f2fa232f6d7dfef:assets/stories/05_Телефон.wav' > /tmp/05_Телефон.wav
```
Durations come from the complete frame count. Hashes below are 12-character
prefixes for comparison; playback uses the full hashes in the manifest.
“Source” means the imported file retained in Git, without a claim about its
original production session or an approved exact transcript.

| File | Purpose | Seconds | File SHA256 | PCM SHA256 |
|---|---|---:|---|---|
| `01_Айболит_prepared.wav` | Active slot 1 | 522.716 | `0672e6d8f3bd` | `7f79a146949e` |
| `01_Про Бегемота, который боялся прививок.wav` | Historical source | 191.150 | `c790663aa7ce` | `d407216e9e48` |
| `01_Про Бегемота, который боялся прививок_prepared.wav` | Historical prior recording | 191.252 | `d1fc38389c88` | `5daaba425051` |
| `02_Как бельчонок страх преодолел.wav` | Historical source | 474.940 | `f3506fc89de5` | `7914125a9ecf` |
| `02_Как бельчонок страх преодолел_prepared.wav` | Active slot 2 | 492.582 | `860bb459cf87` | `0b0e0187b7a7` |
| `03_У лукоморья дуб зелёный.wav` | Historical source | 91.750 | `a421f00b7799` | `f71df9d80891` |
| `03_У лукоморья дуб зелёный_prepared.wav` | Active slot 3 | 105.069 | `e72dc31fb557` | `1278274d445e` |
| `04_Кролик Мягкие Лапки и Звезда.wav` | Historical source | 199.950 | `949744bec2d4` | `7c22c1595807` |
| `04_Кролик Мягкие Лапки и Звезда_prepared.wav` | Active slot 4 | 243.531 | `e17655afcb0a` | `599f63d03636` |
| `05_Телефон.wav` | Historical source | 178.260 | `43b99136f636` | `1c625992ff0c` |
| `05_Телефон_prepared.wav` | Active slot 5 | 238.964 | `e5906e4b10c0` | `2f3a55a7e944` |

The two «Про Бегемота…» files are not alternative encodings of «Айболит».
They have a different title, duration and PCM. Their shared `01_` prefix is
historical slot numbering, not proof that the recordings are interchangeable.
The source/prepared pairs also have different PCM and lengths; a suffix alone
does not establish that one file can replace another.

## Earlier versions

Commit `7a5d22a` imported the five source/prepared pairs. Commit `40827cc`
restored the present «Айболит». Commit `a0d8b17` replaced the prepared files for
slots 2–5 with the recordings described in that commit as `skazki_og`.
The earlier prepared versions remain recoverable with
`git show a0d8b17^:assets/stories/<filename>`:

| Earlier prepared file | Seconds | File SHA256 | PCM SHA256 |
|---|---:|---|---|
| `02_Как бельчонок страх преодолел_prepared.wav` | 474.922 | `6022f216c22b` | `2e4742c71455` |
| `03_У лукоморья дуб зелёный_prepared.wav` | 92.012 | `02d93e5e82c4` | `93eb2d4dab96` |
| `04_Кролик Мягкие Лапки и Звезда_prepared.wav` | 199.892 | `4c35bf456850` | `f05b1588ba55` |
| `05_Телефон_prepared.wav` | 177.832 | `239c1c3d0308` | `96f111c1158e` |

Commit `d4bf136` also referenced five operator originals under
`assets/stories/original/`. Those bytes are absent from this checkout, its Git
media history and the audited stopped server snapshot. Their historical
manifest hashes are provenance records, not evidence that the files are
shipped or recoverable from Git. The «Телефон» menu-validation compatibility
hashes intentionally recognize the historical prepared/original versions as
well as the current verified file; they do not select a playback path.

## Verification boundary

Every current and historical prepared WAV above was fully decoded, with the
decoded PCM matching the WAV frame bytes. The five current manifest hashes,
measured durations, all five age-band catalogues and each selected playback
path were checked through the canonical runtime. Existing application tests
cover retained selection on pickup, short-arrow exit and stale callbacks.

The six historical files are not selected by the manifest, application, tests,
browser console or static Expo pages. Runtime selection resolves and hashes the
manifest path; it does not discover stories by directory scan or filename prefix.
There is no story-folder bundler that requires the historical files. A source
archive of this cleanup branch therefore contains five recordings. Run
`python scripts/audit_recorded_stories.py` to check for unlisted files, missing
recordings, changed hashes and invalid WAV frames before packaging.

No active audio or playback reference was changed. Voice prompts, generated-voice
references, ringtone and welcome ring are outside this cleanup. Different PCM
does not identify the speaker, arrangement or exact story text: listening,
transcript and physical speaker acceptance are separate checks. The recorded
stories still have no approved exact transcript; see [session-journal.md](session-journal.md).
