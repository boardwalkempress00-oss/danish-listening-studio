# ADR 0001: Use Cloudflare serverless services for hosting, API, data and authentication

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

The application needs a hosted PWA, an authenticated API, a relational store for metadata and progress, private object storage for audio and transcripts, and authentication — for a single user, at minimal cost. The operator wants infrastructure managed as code and no servers to patch. Implementation has not started; this ADR sets direction only.

## Decision

Use the Cloudflare developer platform:

- **Cloudflare Workers with Hono** for the API.
- **Cloudflare static hosting** (Workers static assets or Pages; to be decided) for the PWA.
- **Cloudflare D1** for lesson metadata, processing status and progress.
- **Private Cloudflare R2 buckets** for audio and transcript documents.
- **Cloudflare Zero Trust Access** for authentication, with JWT verification in the Worker.
- **Terraform** to manage these resources wherever the Cloudflare provider supports them.

Free-tier allowances are the design target. Paid plans or features require explicit approval.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| AWS (Lambda, API Gateway, DynamoDB/RDS, S3, Cognito) | More services and IAM complexity for a single-user app; cost controls harder to reason about; data transfer costs |
| Self-hosted VPS or home server | Ongoing patching and availability responsibility; exposing a home network; no managed edge authentication |
| Firebase / Supabase | Viable, but would split the stack across vendors and add separate authentication models; free tiers have their own limits |
| Fully local app with no cloud | Cannot synchronize progress across devices or serve the iPhone remotely |

## Positive consequences

- No servers to manage; the edge runtime is close to the user.
- One vendor for compute, data, storage and authentication simplifies Terraform and least-privilege tokens.
- R2 has no egress charges for data served, which suits audio streaming.
- Zero Trust Access provides authentication without building a login system.
- Free-tier allowances are expected to fit a single-user workload.

## Negative consequences and trade-offs

- **Vendor lock-in:** Workers runtime APIs, D1 and Access are Cloudflare-specific.
- **Runtime limits:** Workers have CPU time, memory and request-size limits; heavy processing cannot run there.
- **Shared quotas:** free-tier allowances apply at account level and are shared by all environments.
- **D1 constraints:** SQLite semantics, database size limits and limited concurrency compared with server databases.
- **Terraform coverage:** some settings may not be supported by the Terraform provider, and Worker code deployment typically uses Wrangler alongside Terraform.
- **No guarantee:** neither zero cost nor uninterrupted availability is guaranteed.

## Mitigation strategies

- Keep domain logic framework-independent and put D1, R2 and Access behind adapters (clean architecture), limiting lock-in to the adapter layer.
- Keep AI and media processing local ([ADR 0002](0002-local-ai-processing.md)).
- Use standard SQL and versioned migrations; avoid D1-only features where practical.
- Document any resource that must be managed outside Terraform and why.
- Monitor usage against free-tier allowances; get approval before any billable change.

## Conditions for revisiting

- Free-tier limits or pricing change so that expected usage becomes billable.
- D1 size, performance or consistency limits block a required feature.
- Workers limits prevent required API behaviour (for example, upload sizes).
- Cloudflare Access cannot support the offline PWA authentication flow acceptably.
- The application gains additional users with different authentication needs.
