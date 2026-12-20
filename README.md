# Danish Listening Studio

A personal, AI-assisted Danish listening-practice application. Import Danish audio, generate a word-timestamped Danish transcript and a synchronized English translation, then practise with transcript-highlighted playback, sentence repetition and speed control — online or offline on iPhone.

> **Status: released (Milestone 5).** The local bilingual processor, the Cloudflare backend, the bilingual web player and the offline PWA (Milestones 1–4) are implemented and run locally with one command. The production release (Milestone 5) uses Terraform with remote state, a gated Deploy workflow with smoke tests and automatic rollback, and daily monitoring. DEV, TEST and PROD are deployed and verified (2026-12-04); DEV passed the physical iPhone acceptance test (iOS 27.2.1). Daily use: [adding and listening to recordings](docs/daily-use.md). See [Quick start](#quick-start) and [Current project status](#current-project-status).

## Quick start

```sh
npm ci
npm start        # then open http://127.0.0.1:8787
```

This builds the web app and starts the Worker with emulated D1 and R2, local-only development authentication and three synthetic bilingual lessons. No Cloudflare account is needed. Details, resetting and importing a privately processed real lesson: [local development runbook](docs/runbooks/local-development.md).

## Vision and objectives

**Vision:** turn any Danish audio the user legitimately owns into an interactive, bilingual listening lesson.

### Objectives

- Improve Danish listening comprehension through repeated, synchronized exposure to real speech.
- Keep audio, transcripts and learning data private to the user.
- Run AI processing locally to avoid per-minute cloud AI costs and keep audio off third-party AI services.
- Operate within Cloudflare free-tier limits wherever practical.
- Be maintainable as a professional-quality codebase: typed, tested, reproducible and managed as code.

## Functional requirements

| # | Requirement | Status |
| --- | --- | --- |
| FR1 | Import Danish audio files | Implemented (processor + authenticated API upload; not deployed) |
| FR2 | Generate Danish transcripts with word-level timestamps | Implemented (local processor) |
| FR3 | Generate English translations synchronized to Danish segments | Implemented (segment level, local OPUS-MT) |
| FR4 | Batch audio processing | Implemented (guarded, idempotent, resumable) |
| FR5 | Synchronized audio playback with transcript highlighting | Implemented (word and segment highlighting, click to seek) |
| FR6 | Sentence repetition and playback speed adjustment | Implemented |
| FR7 | Offline listening on iPhone | Implemented (explicit downloads, installable PWA); not yet verified on a device |
| FR8 | Learning progress synchronized across devices | Implemented (offline queue, newest client write wins) |

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, Progressive Web App (PWA) |
| Backend API | Cloudflare Workers, Hono |
| Database | Cloudflare D1 |
| Object storage | Private Cloudflare R2 buckets |
| Authentication | Cloudflare Zero Trust Access |
| Local AI processing | Python, Whisper, local Danish→English translation model |
| Audio processing | FFmpeg |
| Infrastructure as Code | Terraform |
| CI/CD | GitHub Actions |
| Testing | Pytest, Vitest, Playwright |

The Python processor uses uv (with `uv.lock`), Ruff and mypy. The translation model is OPUS-MT `opus-mt-tc-big-gmq-en` ([ADR 0007](docs/architecture/adr/0007-local-translation-and-guarded-batch.md)). TypeScript code uses npm workspaces with `package-lock.json`, Biome and Vitest (running in `workerd`).

## Architecture

```mermaid
flowchart LR
    user["Learner<br/>iPhone / desktop browser"]

    subgraph local["Local workstation"]
        proc["Audio processor<br/>Python + FFmpeg"]
        asr["Whisper<br/>Danish ASR"]
        mt["Local translation model<br/>Danish to English"]
        proc --> asr
        proc --> mt
    end

    subgraph cf["Cloudflare"]
        access["Zero Trust Access"]
        pwa["PWA static assets"]
        api["Workers API<br/>Hono"]
        d1[("D1<br/>metadata and progress")]
        r2[("R2 private bucket<br/>audio and transcripts")]
        api --> d1
        api --> r2
    end

    user --> access
    access --> pwa
    access --> api
    proc -->|"authenticated upload"| access
```

The full design is in [docs/architecture/overview.md](docs/architecture/overview.md). Key decisions are recorded as Architecture Decision Records:

- [ADR 0001 — Cloudflare serverless platform](docs/architecture/adr/0001-cloudflare-serverless.md)
- [ADR 0002 — Local AI processing](docs/architecture/adr/0002-local-ai-processing.md)
- [ADR 0003 — Monorepo](docs/architecture/adr/0003-monorepo.md)
- [ADR 0004 — Environment isolation](docs/architecture/adr/0004-environment-isolation.md)
- [ADR 0005 — Parallel validation jobs with a single CI Quality Gate](docs/architecture/adr/0005-ci-quality-gate.md)
- [ADR 0006 — Whisper model selection and bounded MLX cache](docs/architecture/adr/0006-whisper-model-selection-bounded-mlx-cache.md)
- [ADR 0007 — Local translation and guarded batch](docs/architecture/adr/0007-local-translation-and-guarded-batch.md)
- [ADR 0008 — Cloudflare backend and idempotent ingestion](docs/architecture/adr/0008-cloudflare-backend-and-ingestion.md)
- [ADR 0009 — Web player, offline storage and local development stack](docs/architecture/adr/0009-web-player-and-offline-pwa.md)

How the code is tested, and the CI quality gates for the Python processor, are described in [docs/architecture/testing-strategy.md](docs/architecture/testing-strategy.md). The local transcription command line tool is documented in the [audio processor CLI runbook](docs/runbooks/audio-processor-cli.md), and the model benchmark harness in the [Whisper benchmark runbook](docs/runbooks/whisper-benchmark.md). Benchmark results and the evidence for the production model choice are in the [Whisper benchmark evaluation](docs/architecture/whisper-benchmark-evaluation.md). The public transcript format is defined in [docs/architecture/transcript-data-contract.md](docs/architecture/transcript-data-contract.md), with its JSON Schema in [packages/shared/schemas/](packages/shared/schemas/).

Adding recordings and listening every day: [daily-use guide](docs/daily-use.md). Operating the environments: [production runbook](docs/runbooks/production.md). Deploying the backend and uploading lessons in detail: [Cloudflare deployment runbook](docs/runbooks/cloudflare-deployment.md) and [API README](apps/api/README.md).

CI and branch governance are documented in [docs/architecture/ci-governance.md](docs/architecture/ci-governance.md), with fixes for common failures in the [CI troubleshooting runbook](docs/runbooks/ci-troubleshooting.md).

## Repository structure

```text
.
├── apps/
│   ├── web/                 # React + Vite PWA: library, player, vocabulary, offline
│   └── api/                 # Cloudflare Workers + Hono API, D1 migrations
├── packages/
│   └── shared/              # Shared contracts: transcript JSON Schema, TypeScript validator, identity, API types
├── tools/
│   └── audio-processor/     # Local Python pipeline: FFmpeg, Whisper, translation, batch
├── infrastructure/
│   └── terraform/           # Cloudflare infrastructure as code: module + dev/test/prod roots
├── .github/
│   ├── scripts/             # CI helper scripts (repository validation)
│   └── workflows/           # GitHub Actions: repository and Python CI implemented; deployment planned
├── docs/
│   ├── architecture/        # Architecture overview, CI governance and ADRs
│   └── runbooks/            # Operational runbooks
├── data/                    # Local-only audio and transcripts — git-ignored
│   ├── audio/
│   └── transcripts/
├── CLAUDE.md                # Engineering instructions for AI-assisted development
├── CONTRIBUTING.md
├── SECURITY.md
└── README.md
```

## Development workflow (planned)

1. Work on one authorized task at a time on a feature branch from `main`.
2. Commit using Conventional Commits.
3. Open a pull request; automated quality gates (lint, type-check, tests, build, dependency scanning) must pass.
4. Review and merge into `main`.
5. Deploy to DEV automatically, promote to TEST, and promote to PROD only after manual approval.

Details: [CONTRIBUTING.md](CONTRIBUTING.md). Security policy: [SECURITY.md](SECURITY.md).

## Roadmap

Phases are sequential targets, not commitments to dates.

| Phase | Scope | Status |
| --- | --- | --- |
| 0. Foundation | Engineering instructions, repository layout, ignore policy, documentation, ADRs | In progress |
| 1. Tooling and CI | Package manager, lockfiles, linting, type-checking, test runners, CI quality gates | Implemented for Python, TypeScript and Terraform; web tooling planned |
| 2. Infrastructure | Terraform for D1, R2, Workers and Access per environment; state backend | Implemented (Milestones 2 and 5); DEV, TEST and PROD applied, no drift. Remote state in R2 ([ADR 0010](docs/architecture/adr/0010-production-release.md)) |
| 3. Audio processor | FFmpeg normalization, Whisper transcription with word timestamps, translation, batch mode | Implemented (Milestone 1): transcription (Whisper Medium), local translation (OPUS-MT), guarded idempotent batch mode. Real-model bilingual smoke test passed ([runbook, section 8](docs/runbooks/bilingual-batch.md#8-measured-behaviour-milestone-1-smoke-test-2026-12-03)) |
| 4. API | Hono API for library, media streaming, transcripts and progress; D1 schema and migrations | Implemented (Milestone 2): Access JWT verification, idempotent ingestion, Range streaming, progress, vocabulary; deployed to DEV, TEST and PROD |
| 5. Web player | Synchronized playback, highlighting, sentence repeat, speed control | Implemented (Milestone 3) |
| 6. Offline PWA | Service worker, offline audio and transcript caching on iPhone | Implemented (Milestone 4); physical iPhone acceptance passed on DEV, iOS 27.2.1 ([runbook](docs/runbooks/pwa-iphone.md#recorded-results)) |
| 7. Progress sync | Cross-device progress with conflict handling | Implemented (Milestone 4) |
| 8. Production release | Deployment workflow, environment protection, smoke tests, rollback, monitoring, cost safeguards, runbooks | Released (Milestone 5): DEV, TEST and PROD live and verified; [production runbook](docs/runbooks/production.md) |
| 9. Transcript corrections | Owner edits Danish words, sentences and English translations in the app; corrected Danish gets new English automatically; timestamps preserved, original restorable | Implemented ([ADR 0011](docs/architecture/adr/0011-transcript-corrections.md), [ADR 0012](docs/architecture/adr/0012-automatic-retranslation.md), [daily use](docs/daily-use.md#correct-a-transcript)) |
| 10. Official transcript check | Dansk i ørerne lessons verified against the official episode text; corrections published as revisions, timing and spoken wording kept | Implemented ([ADR 0013](docs/architecture/adr/0013-official-transcript-verification.md), [runbook](docs/runbooks/official-transcripts.md)) |

## Cost optimization strategy

The goal is to operate within Cloudflare's free tier, but **zero cost is not guaranteed** and Cloudflare does not guarantee uninterrupted availability on any plan.

- **Free-tier first:** Workers, D1, R2 and Zero Trust Access are used within their free allowances. Limits are published by Cloudflare and may change; check current pricing pages rather than relying on figures in this repository.
- **Quotas are account-level:** free-tier allowances are generally shared across every Worker, database and bucket in the Cloudflare account, so DEV, TEST and PROD consume the same quota.
- **Local AI:** transcription and translation run on the user's own machine, so there is no per-minute cloud AI cost.
- **Efficient media:** audio is compressed with FFmpeg before upload to reduce storage and transfer.
- **No billable resources without approval:** paid plans, paid features or resources outside the free tier are never provisioned without explicit approval.
- **Guardrails:** per-environment storage quota and upload size limits enforced by the Worker; `workers.dev`, preview URLs, r2.dev and D1 read replication disabled. Billing notifications must be enabled manually in the dashboard.

## Current project status

| Item | Status |
| --- | --- |
| Engineering instructions (`CLAUDE.md`) | Implemented |
| Monorepo directory layout and `.gitignore` | Implemented |
| Project documentation and ADRs | Implemented (this documentation set) |
| Application code (web, API, shared, processor) | Processor: audio preprocessing, transcription CLI (default model Whisper Medium, [ADR 0006](docs/architecture/adr/0006-whisper-model-selection-bounded-mlx-cache.md)) and benchmark harness implemented ([README](tools/audio-processor/README.md)). Local translation and guarded batch processing produce bilingual lessons ([ADR 0007](docs/architecture/adr/0007-local-translation-and-guarded-batch.md), [runbook](docs/runbooks/bilingual-batch.md)). Shared: transcript JSON Schema plus TypeScript validator and identity. API: Hono Worker ([README](apps/api/README.md)). Web: React PWA ([README](apps/web/README.md)) |
| Infrastructure (Terraform) | Validated (`fmt`, `validate`, mocked-provider tests), remote R2 state backend; DEV, TEST and PROD provisioned |
| CI validation workflow (actionlint, Markdown lint, Gitleaks, repository validation, Python Quality, TypeScript Quality, End-to-end, Terraform Validation, CI Quality Gate) | Implemented; see [CI governance](docs/architecture/ci-governance.md) |
| Branch governance (`main` ruleset, required `CI Quality Gate`, squash merge) | Implemented |
| Application build, test and deployment workflows | Python processor: lint, type-check, tests with coverage, build and wheel smoke test in CI. TypeScript: Biome, type-check, Vitest in `workerd`, Wrangler dry-run build. Terraform: fmt, validate, tests. Deployment: `Deploy` workflow (CI-gated, GitHub environments `dev`, `test`, `prod` with owner approval, smoke test, automatic rollback) and daily `Monitor` workflow; see the [production runbook](docs/runbooks/production.md) |
| Tests | Python processor: 941 tests, 100% line and branch coverage. Shared: 75. Web: 89 (Vitest, jsdom). API: 120 plus 5 configuration checks. Local, infrastructure, deployment and correction scripts: 67. End-to-end: 10 Playwright tests on desktop and mobile viewports against the local stack. All run in CI ([testing strategy](docs/architecture/testing-strategy.md)) |
| Deployments | PROD (`https://dls-api-prod.<subdomain>.workers.dev`, real lessons), TEST and DEV (synthetic lessons only), all at 64522d6; daily monitoring of all three |

The repository is hosted on GitHub. Since 2026-11-30, the `main` ruleset requires changes to arrive through pull requests that pass the CI Quality Gate.

## Licence and audio content

No licence has been chosen yet. Third-party models and their required attribution: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The application is intended for personal use with audio the user has the right to use. See [SECURITY.md](SECURITY.md#audio-copyright-and-personal-use).
