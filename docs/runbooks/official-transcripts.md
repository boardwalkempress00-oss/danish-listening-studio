# Runbook: Official Transcript Check (Dansk i ørerne)

This runbook covers checking Dansk i ørerne lessons against the official episode text on danskioererne.dk and publishing the corrections as a transcript revision. The design is in [ADR 0013](../architecture/adr/0013-official-transcript-verification.md).

## Automatic: new episodes

```sh
scripts/add-lessons.sh --env prod --podcast "Dansk i ørerne" ~/Downloads/episode.mp3
```

1. After the upload, step 3 runs the check for that environment.
2. A browser window opens for the owner's Cloudflare Access sign-in if no session exists.
3. Lessons already checked are skipped.
4. If the episode text isn't online yet, the lesson is reported as `skipped` and checked on the next run.

Skip the check with `--no-official-check`.

## Manual run

```sh
node scripts/corrections/official-check.mjs --env prod --dry-run   # plan and validate, save nothing
node scripts/corrections/official-check.mjs --env prod             # publish
node scripts/corrections/official-check.mjs --env prod --episode 120
```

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
- the English review notes.

## Review

- **Discrepancies** are places where the audio and the article differ and the spoken words were kept. Listen to the sentence if one looks like a recognition error, then correct it in the app's editor.
- **English review notes** flag a name missing from the English or an odd length. Fix them in the editor. Hand-written English is kept.
- **Article typos:** to override a sentence, write `data/transcripts/corrections/<lessonId>/overrides.json`, for example `{"23": "Det var Fredrik Bajer, der fremsatte lovforslaget.", "45": null}`. Sentence numbers are 1-based. `null` keeps the sentence as spoken. An override of a sentence you corrected yourself in the app applies on top of your version and keeps its English. Then rerun that episode.
- **Translation errors:** write `data/transcripts/corrections/<lessonId>/english.json` with the reviewed English, for example `{"38": "The most popular New Year’s resolutions in Denmark are …"}`.

## Recovery

In the app, **Restore original transcript** brings back the AI transcript. The API equivalent is `GET /lessons/:id/transcript?version=original`. A restored lesson keeps its `published.json`. Delete that file to have the lesson checked again.

## Files and privacy

Everything lives in `data/transcripts/corrections/<lessonId>/`, which is Git-ignored and mode 600:

- `official.html` and `official.txt`;
- `corrections.json`;
- `final.json`;
- `published.json`;
- `overrides.json`;
- `english.json`.

Never commit, paste or upload these files. The official texts are the website's copyrighted material, kept only as a private reference. After a run, remove the owner session with:

```sh
rm ~/.cloudflared/dls-api-*-token ~/.cloudflared/danish-listening-studio.cloudflareaccess.com-org-token
```

Translation runs locally with OPUS-MT (`uv … audio-processor translate`). Workers AI is used only by the API, for sentences that are saved in rounds.
