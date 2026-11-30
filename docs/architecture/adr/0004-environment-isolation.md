# ADR 0004: Isolate DEV, TEST and PROD environments

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Changes need to be integrated and verified against real Cloudflare services before they reach the owner's personal production data. Production contains private audio, transcripts and progress that must not be corrupted by testing. The project wants to use free-tier services, and Cloudflare free-tier allowances generally apply per account, not per environment.

## Decision

Maintain three environments — **DEV**, **TEST** and **PROD** — in a single Cloudflare account, each with its own:

- Worker (API) and static frontend deployment.
- D1 database.
- Private R2 bucket.
- Cloudflare Access application, policy and service tokens.
- Worker secrets and GitHub Actions environment secrets.
- Terraform state.
- Hostname.

Promotion: DEV deploys automatically after merge to `main` and passing quality gates. TEST receives the same verified build. PROD receives that build only after **manual approval**. Database migrations are applied per environment, in order. PROD data is never copied to DEV or TEST.

The Terraform layout (separate root modules per environment, or a shared module with per-environment configuration) and the state backend will be decided when infrastructure work begins.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Single environment | Testing would risk production data; no safe place to validate migrations |
| DEV and PROD only | No stable pre-production stage for end-to-end testing against deployed services |
| Separate Cloudflare account per environment | Stronger isolation and separate quotas, but more accounts, tokens and Access configuration to manage; revisit if shared quotas become a problem |
| Local emulation only for non-PROD | Local emulation may not match the deployed platform, especially for Access and R2 behaviour |

## Positive consequences

- Production data is protected from development and testing.
- Migrations and infrastructure changes are rehearsed before PROD.
- A per-environment Access policy and tokens limit the impact of a leaked non-PROD credential.
- Promotion of a single build reduces "works in TEST, fails in PROD" differences.

## Negative consequences and trade-offs

- **Shared quotas:** all three environments consume the same account-level free-tier allowances.
- **Account-level blast radius:** an account-wide misconfiguration or compromised account-scoped token affects every environment.
- Three times the resources to define, configure and keep in sync.
- More secrets to manage and rotate.

## Mitigation strategies

- Keep DEV and TEST usage light (small fixtures, short audio) and monitor account usage.
- Scope API tokens to specific resources and environments; avoid account-wide tokens in CI.
- Define all environments from the same Terraform modules to prevent drift.
- Use GitHub environment protection rules so PROD secrets and deployments require approval.
- Name resources with an explicit environment suffix to avoid cross-environment mistakes.

## Conditions for revisiting

- Shared free-tier quotas are exhausted or create a billing risk.
- A security review concludes that account-level separation is required.
- The overhead of three environments is shown to outweigh their benefit for a single-user project.
