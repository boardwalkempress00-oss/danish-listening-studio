# ADR 0012: Automatic English for Corrected Danish (Workers AI)

- **Status:** Accepted (owner decision, 2026-12-07)
- **Date:** 2026-12-07

## Context

[ADR 0011](0011-transcript-corrections.md) lets the owner correct Danish sentences in the web app. The English of a corrected sentence then describes Danish that is no longer there. The owner requires new English to be generated automatically when they save, on iPhone Safari and desktop, even when the Mac that runs the processing pipeline ([ADR 0007](0007-local-translation-and-guarded-batch.md)) is switched off. A failed translation must never leave outdated English silently saved. The solution must be free and must not use paid services.

The local pipeline is unavailable when the Mac is off, so translation must run either in the browser or in Cloudflare. The owner chose Cloudflare Workers AI after comparing the options below. This is an explicit, owner-approved exception to "transcripts are processed locally" ([ADR 0002](0002-local-ai-processing.md)). It is limited to the Danish text of sentences the owner corrects.

## Decision

1. **Which sentences are translated** (`planRetranslation` in `@dls/shared`, used by the API and the editor):
   - A sentence is translated when its Danish differs from the version the edit started from **and** its English is still that version's English.
   - A correction that does not change the meaning is not new Danish, and the English is kept (`meaningOf`, added with [ADR 0013](0013-official-transcript-verification.md)). Such corrections are commas, quotes, dashes, hyphens, spacing, and the capital that starts a sentence. A question or exclamation mark, a capital inside the sentence, or punctuation between digits does count as new Danish.
   - English the owner typed is kept as written.
   - If the Danish is back to the uploaded original, the original (OPUS-MT) English is reused and nothing is translated.
   - If no speech is left (music or noise markers only), the English is removed.
   - Unchanged sentences are never sent and never changed.
2. **Where it runs.** The Worker's `PUT /lessons/:id/transcript/edit` translates the planned sentences before anything is stored, using Workers AI `@cf/meta/m2m100-1.2b` (`source_lang: da`, `target_lang: en`) through the `AI` binding.
   - Corrected Danish and new English are stored together as one version, with the same If-Match concurrency, quota and idempotency rules as before.
   - The response returns the saved transcript, so the app shows exactly what was stored.
   - The editor marks affected sentences ("English will be translated on Save") and strikes through the stale English.
3. **Failure saves nothing.** Any of the following fails the whole save with `503 translation_unavailable`, and nothing is written to R2 or D1:
   - a model error;
   - empty, overlong or control-character output;
   - a missing binding;
   - a final document that fails the transcript contract.

   The editor keeps the draft and explains that the owner can retry or write the English themselves.
4. **Free allowance.** Every translation reserves its Danish characters in D1 (`translation_usage`, one row per UTC day, migration 0005) with an atomic conditional upsert. The daily limits are `MAX_TRANSLATION_CHARACTERS_PER_DAY`: prod 100,000 and dev/test 20,000 each. Beyond the limit, saves that need translation are refused with `429 translation_limit_exceeded`.
   - At m2m100's 31,050 Neurons per million tokens, the worst case of all three environments together is about 2,900 Neurons a day.
   - That is under a third of the account's free 10,000 Neurons a day (a unit test enforces this).
   - At most 25 sentences are translated per save, to stay within the Workers subrequest limit.
5. **Real-model check.** `GET /translation/check` (owner and monitor) translates the fixed, invented sentence "Jeg drikker kaffe hver morgen." `scripts/deploy/live-check.mjs` requires an English answer containing "coffee" and "morning" in every release check, so DEV and TEST prove that the deployed model works. The scheduled monitor does not call it.
6. **Local development** has no Workers AI. `scripts/local/start.mjs` passes `DEV_FAKE_TRANSLATION`, which produces "[EN] …" stand-in English. Like `DEV_AUTH_EMAIL`, the configuration refuses to serve if it is set outside the local environment.
7. **Privacy and logging.**
   - Only the corrected sentences' Danish text goes to Workers AI; Cloudflare lists the model with zero data retention.
   - Logs record sentence and character counts and the duration, never text.
   - The model needs no API token: the deploy token and Access setup are unchanged, and no Terraform resource is involved.

## Alternatives considered

| Option | Why not chosen |
| --- | --- |
| In-browser OPUS-MT (`opus-mt-da-en`, ONNX, about 110 MiB, via transformers.js) | Fully private, but a 110 MiB first download on the phone, an estimated 300–500 MB memory while translating, a new dependency and a weaker model than the pipeline's. The owner preferred the hosted option. |
| Queue retranslation for the Mac pipeline | Does not work while the Mac is off, which the owner requires. |
| Browser built-in translation APIs | Not available in iPhone Safari. |
| Manual English only (block Save until each changed sentence's English is edited or confirmed) | Does not meet the requirement for automatic English. |
| Paid translation APIs | Paid, and external processing the owner did not approve. |

## Positive consequences

- Correcting Danish is enough: the English follows automatically, from any device, with the Mac off.
- Outdated English is never stored silently: either both languages are saved together, or nothing is.
- No new infrastructure, dependency, token or paid feature. The cost is bounded by a hard daily limit well inside the free allowance.

## Negative consequences and trade-offs

- The corrected sentences' Danish text leaves the owner's devices for Cloudflare's AI service; this is an approved exception to local-only processing.
- m2m100 output differs in style and quality from the pipeline's OPUS-MT big model, so corrected sentences can read differently from their neighbours.
- A save that needs translation takes about a second longer, and fails when Workers AI is unavailable or the daily limit is reached.
- Reserved characters are not refunded when a translation fails.

## Mitigation strategies

- The owner can always write or fix the English by hand; hand-written English is never overwritten.
- Changing the Danish back to the AI original reuses the original English.
- The release check fails if the deployed model stops producing usable English.

## Conditions for revisiting

- Translation quality of corrected sentences is not good enough in practice.
- Cloudflare changes Workers AI pricing, the free allowance, data retention or the model catalogue.
- On-device translation becomes small and fast enough on iPhone to remove the external call.
