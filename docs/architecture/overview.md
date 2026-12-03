# Architecture Overview

> **Status: partly implemented.** The local processor and the backend (API, D1 schema, Terraform) are implemented and tested locally; nothing is deployed. The web app (player and offline PWA) runs locally. Where this document and an ADR differ, the ADR is authoritative. Decisions are recorded in [ADRs](#architecture-decision-records).

## 1. System context

Danish Listening Studio has a single user: the owner, who listens on an iPhone and on desktop browsers. Audio is processed on the owner's local workstation and the results are published to a private Cloudflare-hosted application.

```mermaid
flowchart TB
    learner["Learner<br/>iPhone PWA, desktop browser"]
    operator["Operator<br/>same person, local workstation"]
    sources["Audio sources<br/>files the user is entitled to use"]

    system["Danish Listening Studio"]

    cfaccess["Cloudflare Zero Trust Access<br/>identity provider login"]
    github["GitHub<br/>source, CI/CD"]

    sources -->|"audio files"| operator
    operator -->|"process and upload"| system
    learner -->|"listen, practise"| system
    system -->|"authentication"| cfaccess
    github -->|"deploy"| system
```

## 2. Component responsibilities

| Component | Location | Responsibilities | Does not |
| --- | --- | --- | --- |
| `tools/audio-processor` | Local workstation (Python) | Validate and normalize audio with FFmpeg; transcribe with Whisper (word timestamps); segment into sentences; translate segments locally; produce a versioned lesson manifest; batch processing; idempotent upload via the API | Access D1 or R2 directly; run in the cloud |
| `apps/api` | Cloudflare Workers (Hono) | Validate Access JWTs; lesson library CRUD; accept uploads; stream audio from R2 with HTTP range support; serve transcripts; store and merge progress; structured logging | Run AI models; trust unauthenticated traffic |
| `apps/web` | Cloudflare static hosting (PWA) | Library UI; audio player; transcript highlighting; sentence repeat; playback speed; offline downloads; queue progress updates while offline | Hold Cloudflare credentials; talk to D1/R2 directly |
| `packages/shared` | Library | TypeScript types and runtime-validated schemas for API contracts and the lesson manifest | Contain environment-specific configuration |
| D1 | Cloudflare | Lesson metadata, processing status, user progress | Store audio or large transcript bodies |
| R2 | Cloudflare (private) | Audio files, transcript and translation documents | Allow public access |
| Zero Trust Access | Cloudflare | Authenticate users and service tokens before traffic reaches the app | Replace authorization checks in the Worker |
| `infrastructure/terraform` | Repository | Declare D1, R2, Workers configuration, Access applications and policies per environment | Store state or secrets in the repository |

The exact hosting mechanism for the PWA static assets (Workers static assets or Cloudflare Pages) is not yet decided; both are within the approved Cloudflare platform.

## 3. Component diagram

```mermaid
flowchart LR
    subgraph local["Local workstation"]
        cli["Processor CLI<br/>batch runner"]
        ffmpeg["FFmpeg adapter"]
        whisper["Whisper adapter"]
        translate["Translation adapter"]
        manifest["Lesson manifest builder"]
        uploader["Idempotent uploader"]
        cli --> ffmpeg --> whisper --> manifest
        manifest --> translate --> manifest
        manifest --> uploader
    end

    subgraph edge["Cloudflare edge"]
        access["Zero Trust Access"]
        subgraph worker["Workers API - Hono"]
            auth["JWT verification middleware"]
            routes["Routes: lessons, media, transcripts, progress"]
            domain["Domain services"]
            repo["D1 repository"]
            store["R2 storage adapter"]
            auth --> routes --> domain
            domain --> repo
            domain --> store
        end
        static["PWA static assets"]
        d1[("D1")]
        r2[("R2 private")]
        repo --> d1
        store --> r2
    end

    subgraph client["Browser / iPhone"]
        ui["React UI"]
        player["Player and sync engine"]
        sw["Service worker<br/>offline cache"]
        queue["Offline progress queue"]
        ui --> player
        player --> sw
        ui --> queue
    end

    shared["packages/shared<br/>types and schemas"]

    uploader -->|"service token"| access
    client -->|"user session"| access
    access --> auth
    access --> static
    shared -.-> routes
    shared -.-> ui
```

## 4. Audio ingestion and AI processing data flow

```mermaid
sequenceDiagram
    autonumber
    participant Op as Operator
    participant P as Audio processor
    participant F as FFmpeg
    participant W as Whisper
    participant T as Translation model
    participant A as Workers API
    participant D as D1
    participant R as R2

    Op->>P: Run batch on data/audio
    loop each audio file
        P->>P: Compute content hash as lesson identity
        P->>A: Check whether lesson hash already processed
        A->>D: Look up lesson by hash
        D-->>A: Status
        A-->>P: Exists or new
        alt already complete
            P->>P: Skip file
        else new or incomplete
            P->>F: Probe, normalize, encode for streaming
            F-->>P: Normalized audio
            P->>W: Transcribe Danish with word timestamps
            W-->>P: Segments and words
            P->>P: Sentence segmentation
            P->>T: Translate each Danish sentence
            T-->>P: English sentences
            P->>P: Build and validate lesson manifest
            P->>P: Write outputs to data/transcripts
            P->>A: Upload audio and manifest with idempotency key
            A->>R: Store objects under opaque keys
            A->>D: Upsert lesson metadata, mark ready
            A-->>P: Accepted
        end
    end
    P-->>Op: Structured batch report
```

Key properties:

- **Idempotency:** the audio content hash identifies a lesson. Re-running a batch skips completed files, and an interrupted upload can be retried safely.
- **Local first:** outputs are written to `data/transcripts/` (git-ignored) before upload, so cloud data can be regenerated from local sources.
- **Failure isolation:** a failure on one file is recorded in the batch report and does not stop the batch.
- **Versioning:** the manifest records the pipeline version and model identifiers so outputs can be reprocessed when models change.

## 5. Bilingual transcript generation

1. **Transcription:** Whisper transcribes with the language fixed to Danish and word-level timestamps enabled.
2. **Sentence segmentation:** words are grouped into sentences using punctuation and pause boundaries. The sentence is the unit for translation, highlighting of the English line, and repetition.
3. **Translation:** each Danish transcript segment is translated by the local, pinned OPUS-MT model `Helsinki-NLP/opus-mt-tc-big-gmq-en` (CC-BY-4.0; [ADR 0007](adr/0007-local-translation-and-guarded-batch.md)). Segments are currently Whisper's segments; sentence segmentation is not implemented.
4. **Alignment:** English is aligned at **sentence level** and inherits the start and end times of its Danish sentence. Word-level alignment between languages is out of scope.
5. **Manifest:** a single versioned JSON document per lesson, validated against a schema in `packages/shared`, roughly:

```text
lesson
├── id, title, durationMs, audio reference
├── pipeline version, model identifiers
└── sentences[]
    ├── index, startMs, endMs
    ├── danish text
    ├── english text
    └── words[] — text, startMs, endMs, confidence
```

Whisper timestamps and translations are machine-generated and may be inaccurate; the UI should present them as aids, not authoritative text.

## 6. Audio streaming and transcript synchronization

- **Streaming:** the Worker streams audio from R2 and supports HTTP `Range` requests (`206 Partial Content`), which iOS Safari requires for media seeking.
- **Format:** a single compressed format broadly supported by iOS Safari and desktop browsers, chosen during processor implementation.
- **Synchronization:** the player reads the media element's current time and maps it to the active sentence and word using binary search over the manifest's sorted timestamps, updating highlighting on animation frames rather than per-word timers.
- **Sentence repetition:** repeat mode seeks to the sentence start and loops at the sentence end, with tolerance for timestamp imprecision.
- **Playback speed:** uses the media element's `playbackRate` with pitch preservation where the browser supports it. Synchronization is time-based, so it is unaffected by rate.

## 7. Authentication boundaries

```mermaid
flowchart LR
    internet["Internet"] --> access["Zero Trust Access<br/>Boundary 1: identity"]
    access -->|"Access JWT"| worker["Worker middleware<br/>Boundary 2: JWT verification"]
    worker -->|"environment bindings only"| data[("D1 and R2<br/>Boundary 3: binding scope")]
```

1. **Access:** only the owner's identity (and per-environment service tokens) can reach any hostname.
2. **Worker verification:** every request's Access JWT is verified for signature, audience and expiry. Requests that bypass Access are rejected.
3. **Bindings:** a Worker can reach only its own environment's D1 database and R2 bucket. R2 has no public access.

## 8. Environment isolation

DEV, TEST and PROD each have their own Worker, D1 database, R2 bucket, Access application, secrets and Terraform state. See [ADR 0004](adr/0004-environment-isolation.md).

All environments share one Cloudflare account, so **free-tier quotas are shared across environments**. DEV and TEST usage reduces the headroom available to PROD.

## 9. Observability strategy

- **Structured logs:** JSON logs with consistent fields (timestamp, level, environment, request ID, route, status, duration, error code). No secrets, tokens or transcript text.
- **Request correlation:** a request ID generated or propagated by the Worker is returned to the client and included in logs.
- **Worker logs:** use Cloudflare's built-in Workers logging and analytics within free-tier retention; no third-party observability service is planned.
- **Processor logs:** JSON logs and a per-batch report file written locally.
- **Client errors:** surfaced in the UI. Remote client error reporting is not planned initially.
- **Health:** a lightweight authenticated health endpoint per environment.

## 10. Cost management

- Design to stay within free-tier allowances for Workers, D1, R2 and Zero Trust Access. Cloudflare's published limits may change, and **zero cost is not guaranteed**.
- Quotas are generally account-level, so all environments count against the same allowances.
- Reduce R2 storage and operations by compressing audio and letting the PWA cache content.
- Keep D1 writes low by batching progress updates.
- No billable resources or paid features are provisioned without explicit approval.
- Review usage in the Cloudflare dashboard periodically. Availability depends on Cloudflare and is not guaranteed.

## 11. Offline PWA considerations

- **Explicit downloads:** the user chooses lessons to make available offline. The service worker stores the audio and manifest; the app shell is precached.
- **Range requests from cache:** iOS Safari issues range requests for media. The service worker must respond to them from cached full responses; this needs early validation on a real iPhone.
- **Storage limits and eviction:** iOS imposes storage quotas and may evict data from web apps that are not used for a while. The app should request persistent storage where supported, show download status, and tolerate re-downloading.
- **Offline progress:** progress events are queued locally and synchronized when online. Merging uses per-lesson last-update timestamps, with "furthest position" logic where appropriate; exact conflict rules will be defined in the progress-sync task.
- **Access session expiry:** when the Access session expires, API requests are redirected to the login page instead of returning data. The client must detect this, keep working offline, and prompt for re-authentication without losing queued progress.
- **Background playback:** background and lock-screen audio for home-screen web apps on iOS has historically been less reliable than in native apps. Behaviour must be validated on the target iOS version.

## 12. Known technical risks and limitations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Whisper accuracy on Danish varies with audio quality, accents and overlapping speech | Incorrect transcript or word timings | Model chosen by measured quality (Whisper Medium, [ADR 0006](adr/0006-whisper-model-selection-bounded-mlx-cache.md)); store confidence; allow reprocessing |
| Word timestamp drift | Highlighting slightly out of sync | Sentence-level fallback; tolerance in sync logic |
| Local translation quality | Awkward or wrong English | Sentence-level context; record model identifier; reprocess when better models are approved |
| Local hardware limits | Slow batches on CPU-only machines | Configurable model size; resumable, idempotent batches |
| Memory exhaustion on the processing Mac | Swap growth and memory pressure during long transcriptions; the 1024 MiB MLX cache limit does not cap total memory | `batch` runs each stage in a supervised child process with preflight, pressure, swap, disk and timeout limits ([ADR 0007](adr/0007-local-translation-and-guarded-batch.md)). Single-file commands are not guarded |
| iOS PWA storage eviction and quotas | Offline lessons disappear | Persistent storage request; visible download state; easy re-download |
| iOS media range handling in service workers | Offline playback or seeking fails | Early prototype on a real device; dedicated Playwright and manual tests |
| Access session expiry while offline | Sync fails or redirects | Detect auth redirects; queue updates; re-auth flow |
| Shared account-level free-tier quotas | DEV/TEST usage affects PROD | Keep non-PROD usage light; monitor usage |
| Cloudflare limit or pricing changes | Unexpected cost or throttling | Periodic review; billable changes require approval |
| Worker CPU and request-size limits | Large uploads or heavy processing fail | No AI in Workers; chunked or direct-to-R2 upload strategy decided during API design |
| Copyright of source audio | Legal exposure if shared | Private storage only; personal use; no redistribution |

## Architecture decision records

- [ADR 0001 — Cloudflare serverless platform](adr/0001-cloudflare-serverless.md)
- [ADR 0002 — Local AI processing](adr/0002-local-ai-processing.md)
- [ADR 0003 — Monorepo](adr/0003-monorepo.md)
- [ADR 0004 — Environment isolation](adr/0004-environment-isolation.md)
- [ADR 0005 — Parallel validation jobs with a single CI Quality Gate](adr/0005-ci-quality-gate.md)
- [ADR 0006 — Whisper model selection and bounded MLX cache](adr/0006-whisper-model-selection-bounded-mlx-cache.md)
- [ADR 0007 — Local translation model and guarded batch processing](adr/0007-local-translation-and-guarded-batch.md)
- [ADR 0008 — Cloudflare backend, Access verification and idempotent ingestion](adr/0008-cloudflare-backend-and-ingestion.md)
- [ADR 0009 — Web player, offline storage and local development stack](adr/0009-web-player-and-offline-pwa.md)

## Related documentation

- [CI architecture and repository governance](ci-governance.md): the implemented CI pipeline (five parallel validation jobs, including Python Quality for `tools/audio-processor`, and the required CI Quality Gate), branch ruleset, security controls, validated failure scenarios, performance and technical debt register.
- [Transcription engine](transcription-engine.md): the implemented local transcription engine, model handling, first real-inference measurements and review findings.
- [Whisper benchmark evaluation](whisper-benchmark-evaluation.md): model comparison, accuracy against human-reviewed references, long-audio and memory results, the production smoke test, and prioritized technical debt.
- [Transcript data contract](transcript-data-contract.md): the versioned public transcript JSON format shared by the processor, API and frontend.
- [Audio processor CLI runbook](../runbooks/audio-processor-cli.md): installing, running and troubleshooting `audio-processor transcribe` and `validate`.
- [Bilingual batch runbook](../runbooks/bilingual-batch.md): the translation model download, `translate`, `batch`, resource protection and quality warnings.
- [Testing strategy](testing-strategy.md): test inventory, markers, isolation guarantees, mutation testing and the CI quality gates for the Python processor.
- [CI troubleshooting runbook](../runbooks/ci-troubleshooting.md): diagnosing CI and governance failures, including Python Quality, and the safe FFmpeg upgrade procedure.
