# Runbook: Official Transcript Check (Dansk i ørerne)

This runbook covers checking Dansk i ørerne lessons against the official episode text on danskioererne.dk, in two cases:

- new episodes, checked on this Mac before they are published;
- lessons already in the library, corrected through a transcript revision.

The design is in [ADR 0013](../architecture/adr/0013-official-transcript-verification.md).

## New episodes: verified before publication

```sh
scripts/add-lessons.sh --env prod --podcast "Dansk i ørerne" ~/Downloads/episode.mp3
```

1. **Processing:** Whisper and OPUS-MT run on this Mac, as for every recording.
2. **Check:** `scripts/corrections/prepare.mjs` fetches the episode's official text, corrects the Danish (timestamps kept), translates the corrected Danish with OPUS-MT, and validates the result. The episode number comes from the file name, such as `#120 …`.
3. **Upload:** the lesson goes up with its AI transcript as the restorable original and the verified transcript as the version you see. It all happens in one upload, before the lesson appears in the library.

No browser sign-in and no Workers AI are needed. Each lesson ends up in one of these states:

| State | Meaning | What to do |
| --- | --- | --- |
| `verified`, then `uploaded` | Published with the corrected transcript. | Nothing. |
| `pending` (check), then `pending verification` (upload) | Kept on this Mac. The reason is shown: the episode page isn't online yet, there's no episode number in the file name, or the text doesn't match the recording. | Run the same command again later. To publish anyway, add `--publish-unverified`. |
| `skipped` | Already verified, or already in the library. Lessons corrected earlier are never touched. | Nothing. |

The private per-lesson report is `data/transcripts/corrections/<lessonId>/local-check.json`. It lists:

- the counts;
- the differences kept as spoken;
- the English review notes.

Reviewed `overrides.json` and `english.json` (see [Review](#review)) apply here too. Write them, then rerun `node scripts/corrections/prepare.mjs --force <file>` before uploading.

`--no-official-check` skips the check entirely, and the AI transcript is published.

## Lessons already in the library

Correcting a published lesson changes what the app shows, so it uses the owner's sign-in (a browser window opens) and the transcript revision API:

```sh
node scripts/corrections/official-check.mjs --env prod --dry-run   # plan and validate, save nothing
node scripts/corrections/official-check.mjs --env prod             # publish
node scripts/corrections/official-check.mjs --env prod --episode 120
```

All Dansk i ørerne lessons in PROD were corrected on 2026-12-20 and are marked with `published.json`. Use this path only for a lesson that was published unverified.

The tool takes these options:

| Option | Effect |
| --- | --- |
| `--episode N` | Limits the run to episode N. Repeatable. |
| `--skip-episode N` | Leaves episode N out. Repeatable. |
| `--force` | Rechecks lessons that already have `published.json`. Use it only after you review that lesson's English, because the tool regenerates it. |
| `--report FILE` | Writes the report to FILE instead of the default location. |

For each lesson, the tool prints one line with its status:

| Status | Meaning |
| --- | --- |
| `published` | Saved and verified byte for byte. The AI original is unchanged. |
| `verified` | Nothing needed correcting. |
| `dry-run` | Planned and valid. Nothing was saved. |
| `skipped` | Already corrected, or no page, the text is unavailable, or the text doesn't match the recording (below 60 % word match). |
| `failed` | Validation, saving or verification failed. Nothing more happens for that lesson, and a rerun is safe. |

The full report is `data/transcripts/corrections/report-<env>-<date>.json` (private). For each lesson it lists:

- the corrected sentence counts;
- the English regenerated and changed;
- the words whose timing was kept or estimated;
- the discrepancies kept as spoken;
- the manual corrections kept;
- the English review notes;
- the sentences the API may translate between save rounds.

## Review

- **Discrepancies** are places where the audio and the article differ and the spoken words were kept. Listen to the sentence if one looks like a recognition error, then correct it in the app's editor or with an override.
- **English review notes** flag a name missing from the English or an odd length. Fix them in the editor or with `english.json`. Hand-written English is kept.
- **Overrides:** to override a sentence, write `data/transcripts/corrections/<lessonId>/overrides.json`, for example `{"23": "Det var Fredrik Bajer, der fremsatte lovforslaget.", "45": null}`.
  - Sentence numbers are 1-based.
  - `null` keeps the sentence as spoken.
  - An override of a sentence you corrected yourself in the app applies on top of your version and keeps its English.
- **Translation errors:** write `data/transcripts/corrections/<lessonId>/english.json` with the reviewed English, for example `{"38": "The most popular New Year’s resolutions in Denmark are …"}`.

## Recovery

In the app, **Restore original transcript** brings back the AI transcript. The API equivalent is `GET /lessons/:id/transcript?version=original`. A restored lesson keeps its `published.json`. Delete that file to have the lesson checked again.

## Files and privacy

Next to each processed lesson, in `data/transcripts/lessons/<lessonId>/<profile>/`:

- `transcript.verified.json`, the corrected transcript;
- `verification.json`, the status and reason (no text).

In `data/transcripts/corrections/<lessonId>/`:

- `official.html` and `official.txt`;
- `local-check.json`, `corrections.json` and `final.json`;
- `published.json`;
- `overrides.json` and `english.json`.

All of these are Git-ignored and mode 600. Never commit, paste or upload them, except through the upload itself. The official texts are the website's copyrighted material, kept only as a private reference.

After an owner run (lessons already in the library), remove the owner session with:

```sh
rm ~/.cloudflared/dls-api-*-token ~/.cloudflared/danish-listening-studio.cloudflareaccess.com-org-token
```

Translation runs locally with OPUS-MT. Workers AI is used only by the app's editor, and by the owner path for sentences saved in rounds.
