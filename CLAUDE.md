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
- Use feature branches and pull requests; never work directly on `main`.
- **Do not commit, push, merge or deploy automatically.** Do these only when the user explicitly asks.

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

## Working agreement

- Work on **one explicitly authorized task at a time**. Do not expand scope.
- **Ask for approval before destructive operations** (deleting files, data, buckets, databases, branches; rewriting history; `terraform destroy`/replacement).
- Do not create Cloudflare resources, GitHub repositories or other external resources unless the task explicitly authorizes it.
- After each task, report:
  1. Changed files
  2. Verification results (commands run and outcomes)
  3. Assumptions made
  4. Unresolved issues or follow-ups
