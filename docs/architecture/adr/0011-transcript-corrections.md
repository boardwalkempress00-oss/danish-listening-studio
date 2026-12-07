# ADR 0011: Owner Corrections of Transcripts

- **Status:** Accepted; extended by [ADR 0012](0012-automatic-retranslation.md) (automatic English for corrected Danish)
- **Date:** 2026-12-07

## Context

Speech recognition misspells names and mishears words, and machine translation follows those mistakes. The owner wants to correct the Danish words and sentences and the English translations in the web app, on iPhone and desktop, without reprocessing audio. Corrections must not break synchronized highlighting, tap-to-seek or sentence repeat. They must survive upload retries and must be reversible.

## Decision

1. **Separate version; the uploaded transcript is never modified.**
   - The AI transcript stays at `lessons/<id>/transcript.json` with its registered SHA-256.
   - A correction is stored as a new private R2 object, `lessons/<id>/transcript.edited.<sha256>.json`.
   - D1 records which version is served in three nullable columns on `lessons` (migration 0004): `edited_sha256`, `edited_size` and `edited_at`.
   - Because the registered transcript hash is unchanged, upload retries still find the lesson identical and skip it, so they cannot overwrite corrections. "Restore original" sets the columns back to NULL and deletes the corrected object.
2. **Optimistic concurrency with the transcript's ETag.**
   - `PUT` and `DELETE /lessons/:id/transcript/edit` require `If-Match: "<sha256>"` of the version the edit started from. A missing header gets 428; a stale one gets 412.
   - The new object is written first, under its own name. One conditional D1 `UPDATE … WHERE COALESCE(edited_sha256, transcript_sha256) = ?` then switches to it. The object of a save that loses the race, and the replaced one, are deleted afterwards.
   - No lock, no lost update, and never a moment without a servable version.
3. **Editing rules, shared by the editor and the API** (`packages/shared/src/edit.ts`):
   - Sentence count, IDs and start and end times are fixed. Only Danish text, words and translations change.
   - An edited sentence's text equals its words joined by spaces, and a word contains no spaces.
   - Every speech sentence keeps a non-empty English translation.
   - The whole document must also pass the canonical contract (`validateTranscript`).
4. **Re-timing words (`alignWords`)** compares the new words with the saved ones (a minimal edit script):
   - Unchanged words keep their timestamps and confidence exactly.
   - A word-for-word correction keeps the time of the word it replaces.
   - Split, merged or re-spaced words, and replacements with a different number of words, are timed by character position across the time of the words they replace. Pauses between those words stay pauses.
   - Words added between unchanged words take the pause they were typed into, or a point in time if there is none.
   - New timing therefore never leaves the time of the words it replaces, creates no new overlaps, and stays inside the sentence. Fuzz tests check the result against the canonical validator.
   - Re-timed words get `probability: null`; the editor shows them with a dotted underline as "estimated timing".
5. **Owner only.** Both routes call `allow(owner)`. The uploader and monitor tokens get 403, and Access and the `X-DLS-Client` CSRF header apply as for every write. The live release check verifies this in every environment.
6. **Quota and deletion.**
   - Storage accounting adds `edited_size`, and a correction that would exceed `MAX_STORAGE_BYTES` gets 507.
   - Deleting a lesson removes every object under `lessons/<id>/`, including corrections orphaned by an interrupted save.
7. **Offline copies follow the served version.**
   - A download records the transcript version it holds (from the ETag).
   - When the library or the lesson loads online and the server names another version, the device downloads and validates the new one before replacing the old. On failure it keeps the old, playable copy.
   - Downloads from before this change count as the uploaded version.

## Alternatives considered

- **Overwrite `transcript.json` in place.** Simplest, but loses the AI original and breaks the uploader's checksum skip, so a retried upload would either fail or replace the correction. Rejected.
- **Store corrections as a patch in D1.** Keeps R2 untouched, but every transcript read would merge patches in the Worker and the offline client would need the same merge logic. Rejected for complexity.
- **Free re-segmentation (move, add or delete sentences).** Rejected: sentence IDs anchor vocabulary context, progress and repeat; changing them needs reprocessing.
- **Keep a full edit history.** Not needed for one owner; it would multiply storage. Rejected.

## Positive consequences

- The AI transcript stays byte-identical and always recoverable (`?version=original`, Restore).
- Upload and batch retries cannot overwrite a correction: the uploader compares the original's checksum.
- Lesson IDs, audio, progress and vocabulary are untouched; clients see a new transcript SHA and refresh downloads.
- Concurrent edits from two devices are detected (If-Match, 412) instead of silently lost.

## Negative consequences and trade-offs

- Each corrected lesson stores a second transcript, typically 50–1,800 KiB, counted against the quota.
- Only the latest correction and the original are kept. There is no history of intermediate corrections.
- Sentence boundaries cannot be moved, and sentences cannot be added or removed. Changing them needs reprocessing. This keeps repeat and seeking stable.
- `GET /lessons/:id/transcript?version=original` serves the AI transcript, for comparison and recovery.
- **CPU cost.** A save parses and validates the corrected document and parses the original. The original is trusted: it passed the contract at ingestion and is never modified. Sentences are compared field by field. For the largest real transcript (1 MB compact JSON, about 1,000 sentences) this takes about 7 ms locally, comparable to its ingestion upload, within the Workers free plan.
- **Rollback.** Migration 0004 only adds nullable columns. A Worker rolled back to a version without editing ignores them and serves the uploaded transcripts until the newer version is deployed again; no data is lost.

## Mitigation strategies

- Corrections count towards the existing 2 GiB quota; a save that would exceed it is refused with 507 before anything is written.
- Word timing for changed words is derived only from the old words' times (1:1, interpolation inside the old span or the pause between neighbours), never invented outside the sentence; estimated words are marked with `probability: null` and shown dotted in the editor.
- An interrupted save can leave an orphan object; it is excluded from the served version and removed with the lesson (prefix delete).
- The editor keeps unsaved corrections locally on network errors and warns before leaving.

## Conditions for revisiting

- More than one person edits the same library, or edit history is requested.
- Sentence boundaries prove wrong often enough that boundary editing is worth a re-alignment step.
- Correction storage approaches a meaningful share of the quota.
- Save CPU time approaches the Workers free-plan limit for the largest transcripts.
