# ADR 0008: Cloudflare Backend, Access Verification and Idempotent Ingestion

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

Milestone 2 delivers the private backend for a single-user application on Cloudflare's free tier, as set out in [ADR 0001](0001-cloudflare-serverless.md) and [ADR 0004](0004-environment-isolation.md). The local processor produces verified bilingual lessons ([ADR 0007](0007-local-translation-and-guarded-batch.md)), and these must reach private storage without duplicates, partial lessons or untranslated transcripts. iOS Safari requires HTTP Range support for audio seeking.

## Decision

1. **One Worker API per environment** (`apps/api`, Hono on Workers). It is the only component that reads D1 or R2. Routes are under `/api/v1`.
2. **Authentication: two layers.**
   - Cloudflare Access protects the hostname: an owner email policy, and a `non_identity` policy for the uploader's service token.
   - The Worker independently verifies every request's `Cf-Access-Jwt-Assertion`: RS256 signature against the team's JWKS, issuer, audience (the Access application AUD) and expiry. Identity headers are never trusted on their own.
   - **Roles:** `owner` (an allowed email) can use everything. `uploader` (an allowed service-token client ID) can only check health and ingest lessons.
   - An incomplete configuration fails closed with HTTP 500.
3. **Defences:**
   - **Against cross-site requests:** state-changing requests need an `X-DLS-Client` header, which forces a CORS preflight; the API allows no CORS.
   - **Deletion:** requires `X-Confirm-Delete` set to the lesson ID.
   - **Storage keys:** R2 keys are built only from validated 32-hex lesson IDs, so path traversal cannot reach other objects.
   - **Response headers:** JSON responses are `no-store`, with `nosniff` and `DENY` framing.
4. **Ingestion is a four-step, idempotent protocol:**
   1. **Register:** the lesson ID and transcript ID must match the audio's SHA-256; storage is checked against the quota.
   2. **Upload audio:** R2's `put` verifies the SHA-256.
   3. **Upload transcript:** the transcript is hashed and validated against contract v1, it must belong to the lesson, and every speech segment must have an English translation.
   4. **Complete:** the Worker re-checks both R2 objects' size and SHA-256, then marks the lesson `ready`.

   Only `ready` lessons are listed or streamed. Each step can be repeated safely. A pending lesson can be re-registered with a new transcript; a ready lesson cannot.
5. **Data:**
   - **D1** (migrations in `apps/api/migrations`) holds lessons, progress and vocabulary.
   - **Progress and vocabulary** writes are ordered by the client's timestamp, so offline writes never overwrite newer state. Vocabulary entries use client-generated UUIDs.
   - **Deletion** marks the lesson `deleting`, removes the R2 objects, then removes its D1 rows, keeping vocabulary unlinked. Repeating the request finishes an interrupted deletion.
6. **Streaming:** single byte ranges are served with `206`, and unsatisfiable ranges with `416`. ETags use the content hash, and `If-Range` and `If-None-Match` are supported. Audio is cached as `private, immutable`, because it is content-addressed.
7. **Contract sharing:** `packages/shared` holds the transcript validator, lesson identity and API types in TypeScript. Differential tests keep the validator consistent with the canonical JSON Schema (Ajv) and the identity with the Python processor.
8. **Uploader:** `audio-processor upload` is written in Python with the standard library only:
   - It authenticates with the Access service token from environment variables.
   - It never follows redirects, so a rejected token cannot pass as an HTML login page.
   - It retries network errors, 429 and 5xx with bounded backoff.
   - It uploads only lessons that `batch` completed for the selected profile and that still match their manifest.
9. **Infrastructure:**
   - **Terraform** (`infrastructure/terraform`) declares, per environment: the private R2 bucket (r2.dev disabled), the D1 database, the Access application, its policies and the uploader service token. Each environment has a separate root module and state.
   - **Wrangler** deploys the Worker code and applies D1 migrations, because it bundles the code and tracks migrations.
10. **Cost control:**
    - The Workers Free plan has no overage, and R2 and D1 are used within their free allowances.
    - The Worker enforces a per-environment storage quota (`MAX_STORAGE_BYTES`: 250 MiB for DEV and TEST, 2 GiB for PROD since [ADR 0010](0010-production-release.md)) and per-upload limits (95 MiB of audio, 5 MiB of transcript).
    - `workers.dev` and preview URLs are disabled.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Trust `Cf-Access-Authenticated-User-Email` | Spoofable if the Worker is reached without Access; the JWT is verified instead |
| Presigned R2 URLs for direct upload | Needs R2 API credentials on the workstation and a second trust path; Worker uploads stay under 100 MB on the free plan |
| One `POST` with audio and transcript together | Not resumable; a failed transcript would force re-sending the audio |
| Ajv in the Worker | Its code generation needs `new Function`, which Workers forbid; a hand-written validator is tested differentially against Ajv instead |
| Terraform for the Worker script | Bundling and D1 migrations are Wrangler's job; splitting deployment from resources keeps each tool to its strength |
| Durable Objects for progress | Unnecessary for one user; ordering by client timestamp in D1 is enough |

## Positive consequences

- A forged or missing token, a path-traversal attempt, a tampered upload, an untranslated transcript or a partial upload cannot produce a visible lesson.
- Every ingestion step is retryable, and the uploader resumes after failures without re-sending audio.
- The whole backend runs and is tested locally in `workerd`, with emulated D1 and R2, without a Cloudflare account.

## Negative consequences and trade-offs

- Audio is uploaded through the Worker, so files over the Workers request limit (100 MB on the free plan; 95 MiB configured) cannot be uploaded. WAV files of long lessons need compressing first.
- The Access application, the Worker route and the hostname must be configured to match. A mismatch shows up only after deployment.
- Placeholder values in `wrangler.jsonc` must be replaced with Terraform outputs before deployment.
- The Python uploader is tested against a fake of the protocol, not the real Worker. The contract is duplicated in the two test suites.

## Mitigation strategies

- Registration rejects oversized audio before any bytes are sent. A transcoding step can be added if large files become common.
- The deployment runbook gives the exact order: Terraform, Wrangler configuration, migrations, deploy, health check.
- The fake API mirrors the server's documented rules, and both suites test the same protocol steps.

## Conditions for revisiting

- Lessons regularly exceed the upload limit: use presigned multipart R2 uploads.
- More than one user is needed: per-user lessons and authorization instead of the global library.
- Free-tier limits are reached, or Cloudflare changes them.
