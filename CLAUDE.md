# CLAUDE.md — Danish Listening Studio

Persistent engineering instructions for this repository. Follow them on every task unless the user explicitly overrides one for that task.

## Project summary

Danish Listening Studio is a personal AI-powered Danish listening-practice app. Users import Danish audio, get word-timestamped Danish transcripts and synchronized English translations, and practise with synchronized playback, both online and offline.

## Architecture

| Layer | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, installable PWA |
| Backend API | Cloudflare Workers + Hono |
| Database | Cloudflare D1 |
| Object storage | Private Cloudflare R2 buckets |
| Authentication | Cloudflare Zero Trust Access |
| Local AI processing | Python, Whisper (Danish ASR), local Danish→English translation model |
| Audio processing | FFmpeg |
| Infrastructure as Code | Terraform |
| CI/CD | GitHub Actions |
| Testing | Pytest (Python), Vitest (TypeScript unit/integration), Playwright (end-to-end) |

Boundaries:

- Transcription and translation run **locally** in the Python pipeline, not in Workers. The pipeline uploads results to the backend; it does not write to D1 or R2 directly unless a task explicitly defines that design.
- The Worker API is the only component that reads or writes D1 and serves R2 objects to clients.
- The frontend talks only to the Worker API. It never holds Cloudflare credentials.

## Functional requirements

1. Import Danish audio files.
2. Generate Danish transcripts with word-level timestamps.
3. Generate English translations synchronized to the Danish transcript segments.
4. Process audio in batches.
5. Play audio with synchronized transcript highlighting.
6. Repeat individual sentences and adjust playback speed.
7. Support offline listening on iPhone (PWA caching of audio, transcripts and translations).
8. Synchronize learning progress across devices.

## Engineering rules

### Code design

- Follow clean architecture: keep domain logic independent of frameworks, I/O, Cloudflare bindings and model runtimes. Isolate adapters (D1, R2, Whisper, FFmpeg, translation model) behind interfaces.
- Keep separation of concerns between UI, API, domain, persistence and processing pipeline.
- TypeScript: `strict` mode enabled; no `any` without a justifying comment.
- Python: type hints on all functions and public attributes; code must pass a static type checker.
- Implement structured (JSON) logging with consistent fields; never log secrets, tokens or full transcript content.
- Handle errors explicitly; return typed errors from the API with consistent response shapes.
- Make imports, processing jobs, uploads and progress sync idempotent (safe to retry without duplicates or corruption).
- Write appropriate tests for every change: unit tests for logic, integration tests for adapters and API routes, Playwright tests for critical user flows.

### Dependencies

- Pin exact dependency versions.
- Commit and maintain lockfiles (e.g. `package-lock.json`/`pnpm-lock.yaml`, Python lockfile).
- Do not add a dependency without stating why it is needed.

### Git workflow

- Use conventional commits (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`, `ci:`, `build:`).
- Use feature branches and pull requests; never commit directly to `main`.
- Routine Git and GitHub operations are authorized without asking: create feature branches, commit, push, open pull requests, monitor CI, fix CI failures, and **squash-merge** a pull request once every required check passes and a review of the complete diff finds no blocking issue. Then verify post-merge CI on `main`, synchronize local `main` and delete the merged feature branch (local and remote).
- Never bypass branch protection, force-push `main`, rewrite published history, disable or weaken quality gates, security scanning or tests to obtain a passing result.
- **Deployment to production requires explicit user authorization.**

### Environments and deployment

- Maintain separate DEV, TEST and PROD environments with separate Cloudflare resources, bindings and configuration.
- Deployment must pass automated quality gates first: lint, type-check, unit/integration tests, end-to-end tests and build.
- Manage infrastructure with Terraform wherever the provider supports it. Document any resource that must be managed manually and why.

### Security and data

- Never commit credentials, secrets, API tokens, `.env` files, downloaded audio or generated transcripts/translations. Keep these patterns in `.gitignore`.
- Keep R2 buckets private. Serve audio only through authenticated Worker routes or short-lived signed URLs.
- Protect all app and API routes with Cloudflare Zero Trust Access.
- Apply least privilege to API tokens, Worker bindings, CI credentials and service accounts.
- Store secrets in Cloudflare secrets / GitHub Actions secrets, never in code or Terraform state committed to the repo.

### Cost

- Prioritize Cloudflare free-tier usage.
- **Never provision billable resources or enable paid features without explicit user approval.**

### Dansk i ørerne transcripts

- New Dansk i ørerne recordings are verified against their official episode text on danskioererne.dk **locally, before publication**. `scripts/add-lessons.sh --podcast "Dansk i ørerne"` runs `scripts/corrections/prepare.mjs` between processing and upload, then uploads with `--require-verification` ([ADR 0013](docs/architecture/adr/0013-official-transcript-verification.md), [runbook](docs/runbooks/official-transcripts.md)).
- Whisper provides speech recognition and timing; the official text is the linguistic reference for spelling, names, punctuation and recognition errors. Keep the spoken wording where the speaker differs from the text. Flag uncertain differences instead of inventing corrections. Never move words between sentences or change sentence times.
- Translate English from the corrected Danish with the local OPUS-MT model. Routine processing and upload need no browser sign-in and no Workers AI: the verified transcript goes up in the same upload (`PUT /lessons/:id/transcript/verified`, pending lessons only), and the AI transcript stays the restorable original.
- If the official text is unavailable or doesn't match, keep the lesson local as pending verification. Publish it unverified only when the owner asks (`--publish-unverified`).
- Lessons already in the library are corrected only through the owner revision API (`official-check.mjs`). Keep the owner's manual corrections, and never recheck a lesson with `published.json` unless asked.
- Official texts are copyrighted. Fetch them politely, from the site only. Keep them and all working transcripts in the Git-ignored `data/transcripts/`. Never commit or log them, or send them to external AI services. Tests use invented sentences.

## Working agreement

The objective is a complete, reliable, usable application, delivered quickly. Work proceeds in functional **milestones** (see the README roadmap).

- Implement each authorized milestone **end to end and autonomously**: plan briefly, implement, test, fix, document what matters, and complete the Git and CI lifecycle. Continue to the next task within the milestone without waiting for approval.
- Make reasonable, reversible engineering decisions yourself and record important ones (ADRs for architecture, runbooks for operations, known limitations). Do not write learning exercises or lengthy per-step reports.
- Run the commands you need yourself; do not ask the user to run commands you can run.
- Prefer simple, maintainable solutions; reuse existing components; avoid unnecessary services, abstractions and frameworks.
- Keep quality gates intact. Use small representative real-audio samples for integration checks; avoid full benchmark suites unless a decision needs them.
- **Stop and ask only at these boundaries:**
  - credentials or account access that cannot be obtained safely;
  - creating billable cloud resources or changing billing settings;
  - publicly exposing private audio or transcripts;
  - destructive operations on user data (audio, transcripts, buckets, databases), history rewrites, `terraform destroy` or replacement;
  - major irreversible architecture changes;
  - model downloads that have not been authorized (report model, licence, size, revision, source and expected memory in one consolidated request, and continue independent work meanwhile);
  - production deployment;
  - genuine blockers that cannot be resolved autonomously.
- Never upload private recordings or transcripts to external AI services.
- Do not claim an unresolved issue is fixed.
- Report at milestone completion only: status, delivered functionality, important decisions, test and CI results, PR and merge status, blockers and risks, required user actions, next milestone.
