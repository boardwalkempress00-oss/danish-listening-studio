# ADR 0013: Official Transcript Verification for Dansk i ørerne

- **Status:** Accepted (owner decision, 2026-12-20)
- **Date:** 2026-12-20 (amended 2026-12-20: verification before publication)

## Context

Most lessons are episodes of the podcast "Dansk i ørerne". Its website, danskioererne.dk, publishes each episode's text on the episode page. Whisper ([ADR 0006](0006-whisper-model-selection-bounded-mlx-cache.md)) gives accurate timing but misspells names, mishears words and punctuates loosely. On 2026-12-20, #116 was corrected by hand against its official text: 48 of 93 sentences changed, with no change to the audio, the timing or the lesson. The owner asked for the same standard across the library, and for every future episode to be checked before it is used.

The official text is a reference, not the recording:

- The speaker sometimes paraphrases, adds or skips words.
- The text expands nothing: it writes "fx" where the speaker says "for eksempel".
- The text has occasional typos of its own.

The corrections must keep:

- the audio, the lesson ID, listening progress and saved words;
- the AI original, for recovery;
- the owner's own earlier corrections.

The site allows crawling (robots.txt has an empty Disallow) and shows the texts publicly. The texts are copyrighted, so they may serve only as a private reference.

## Decision

1. **Whisper for audio, the official text for language.** Whisper's words and timestamps stay the basis. `scripts/corrections/plan.mjs` aligns the recognized words with the official words, then decides each difference:
   - It accepts spelling, names, punctuation, capitals and recognition errors when the two versions sound alike. Abbreviations are compared in their spoken form ("fx" counts as "for eksempel").
   - It keeps the spoken words where the speaker said something else, and flags the difference.
   - Where a sentence is paraphrased, uncertain changes are reverted.
   - It never moves words between sentences.
   - Below 60 % word match, the text is treated as not describing the recording, and nothing is changed.
2. **The app's own rules apply the text.** `withDanishText` (ADR 0011) applies the corrected text, so unchanged words keep their timestamps and sentence times never change. `editProblems` and the transcript contract validate the result before anything is saved.
3. **English from the pipeline's model.** English comes from the pinned local OPUS-MT model ([ADR 0007](0007-local-translation-and-guarded-batch.md)), offline, translated from the corrected Danish. Known name errors are fixed, and sentences whose English lacks a name or has an odd length are listed for review.
4. **New episodes are verified before publication, locally.** `scripts/add-lessons.sh --podcast "Dansk i ørerne"` runs `scripts/corrections/prepare.mjs` after processing and before uploading.
   - It corrects the Danish and translates the whole corrected transcript with OPUS-MT. It writes `transcript.verified.json` and a `verification.json` record (status and reason, no text) next to the processed lesson.
   - `audio-processor upload --require-verification` uploads the AI transcript as the original, then the verified one with `PUT /lessons/:id/transcript/verified`, then completes the lesson. The lesson is listed only from completion, so it is never seen uncorrected.
   - The endpoint accepts the uploader service token, because it applies only to a lesson that is still pending. A published lesson gets 409, so the owner's corrections and earlier episodes can't be changed by an upload. It checks the same rules as an owner correction (`editProblems`, the contract, complete English) and never machine-translates.
   - Result: one upload, no browser sign-in, no Workers AI, and the AI original restorable in the app.
   - If the official text isn't online yet, doesn't match the recording, or there is no episode number, the lesson stays on this Mac as `pending_verification`. Running the command again later checks it again. `--publish-unverified` publishes it as it is, if the owner chooses.
5. **Existing lessons: publication through the revision API.** For lessons already in the library, `scripts/corrections/official-check.mjs` publishes with the owner's Cloudflare Access session (`cloudflared access login`, browser): `PUT /lessons/:id/transcript/edit`, with If-Match.
   - The AI original stays retrievable and restorable.
   - Sentences the owner already corrected by hand are kept as they are.
   - Corrected sentences whose local English equals the old English would be translated by the server (ADR 0012). They are first saved in rounds of at most 25, then the final save sets the reviewed English.
   - Afterwards, the served version must match the intended document byte for byte, and the original must be unchanged.
6. **Once only.** A private `published.json` per lesson records a finished check. Later runs skip such lessons, and the local check before upload skips them as well, unless `--force` is passed. A failed or interrupted run can be repeated safely.
7. **Reviewed overrides.** An article typo or a recognition error that no rule can decide, such as a misspelt name, gets a private per-lesson `overrides.json` that maps a sentence number to text, or to `null` to keep the sentence as spoken. On a sentence the owner corrected, an override applies on top of the owner's version and keeps its English. Reviewed English for translation errors goes in `english.json`.
8. **Retranslation rule.** Corrections that do not change the meaning no longer count as new Danish for automatic retranslation in the editor (`meaningOf` in `@dls/shared`). Those are commas, quotes, dashes, hyphens, spacing and the capital that starts a sentence, so such corrections keep their English and use no Workers AI allowance. Question and exclamation marks, capitals inside a sentence ("venstre" or the party "Venstre") and punctuation between digits ("2,5", "4-6") still trigger a new translation.
9. **Privacy and access.**
   - Verified transcripts stay in the Git-ignored `data/transcripts/` until uploaded to the private library.
   - Pages are fetched one at a time, with a pause, from danskioererne.dk only, and cached.
   - Official texts, plans, working transcripts and reports stay under `data/transcripts/corrections/` (Git-ignored, mode 600).
   - They are never committed, logged, sent to an AI service or published outside the owner's private library.
   - The tool prints only counts.
   - Tests use invented sentences.

## Alternatives considered

| Option | Why not chosen |
| --- | --- |
| Replace the transcript with the official text and re-align it | Loses the spoken wording where the speaker paraphrases, and re-alignment would move timestamps that are already correct. |
| Retranscribe with a larger Whisper model or an initial prompt | Slower, still misspells names, and it would replace verified timing. Prohibited by the owner ("no unnecessary retranscription"). |
| Upload only the corrected transcript | The AI original would be lost, and with it recovery in the app (ADR 0011). The verified-transcript step keeps both. |
| Correct after publication with the owner's session (the first design) | Needs a browser sign-in for every new episode, saves twice and uses Workers AI between the saves, and shows the uncorrected transcript until the check runs. It remains only for lessons already in the library. |
| An LLM to merge both texts | Sends private transcripts to an external AI service, or needs a large local model download. Its decisions are harder to verify. |
| Manual correction of every episode | Accurate but slow: about an hour per episode. The planner reproduces 43 of the 50 sentence decisions of the manual #116 correction, and the remaining 7 differ only in defensible punctuation. |

## Positive consequences

- Names, spelling and punctuation match the official text, while timing, audio, progress and saved words are untouched.
- The spoken wording is kept wherever it differs, so the transcript still matches what is heard.
- Every step is repeatable and verifiable, and the AI original remains one tap away.

## Negative consequences and trade-offs

- Corrections are heuristic. Rare wrong decisions are possible, and some true recognition errors stay where the rules are unsure. Those are flagged, not fixed.
- A new episode whose official text isn't online yet waits on this Mac until a later run, unless the owner publishes it unverified.
- The uploader token may now store a corrected version of a pending lesson. It could already upload any transcript for a pending lesson, so it gains no new access.
- Correcting a lesson already in the library still uses Workers AI between rounds for sentences whose wording changed while their local English stayed the same.
- The check depends on the site's page layout. If the layout changes, extraction refuses and the episode is skipped.

## Mitigation strategies

- The report lists every discrepancy, every kept manual correction and every English review note. Overrides fix article typos.
- Extraction requires the article container and a minimum length, so a changed layout skips episodes instead of producing a wrong reference.
- `published.json` and kept manual corrections mean a correction is never overwritten by a later run.

## Conditions for revisiting

- danskioererne.dk changes its terms, its robots.txt or its page structure.
- Reviews show systematic wrong decisions.
- A free, local model can merge both texts reliably.
