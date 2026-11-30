# ADR 0003: Use a single monorepo

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

The system consists of a React PWA, a Workers API, shared TypeScript contracts, a Python audio processor, Terraform infrastructure, CI/CD workflows and documentation. These parts share data contracts (the lesson manifest and API types) and change together. The project has one maintainer.

## Decision

Keep all components in one repository with this layout:

```text
apps/web/                   React + Vite PWA
apps/api/                   Workers + Hono API
packages/shared/            Shared TypeScript types and schemas
tools/audio-processor/      Python pipeline
infrastructure/terraform/   Terraform
.github/workflows/          CI/CD
docs/                       Architecture, ADRs, runbooks
```

- TypeScript packages are managed as a workspace with one root lockfile. The package manager is not yet selected.
- The Python processor has its own pinned dependencies and lockfile. The tool is not yet selected.
- CI runs only the jobs affected by a change where practical (path filters).

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Separate repositories per component | Contract changes would need coordinated multi-repo pull requests and versioned package releases; too much overhead for one maintainer |
| Monorepo with a dedicated build orchestrator | Adds an unapproved dependency and complexity not yet justified; can be added later if build times require it |
| Single application package without workspace separation | Blurs boundaries between frontend, API and shared code; harder to enforce clean architecture |

## Positive consequences

- Atomic changes across contract, API and UI in one pull request.
- One place for documentation, ADRs, CI and infrastructure.
- Shared types prevent drift between the API and the web client.
- Simpler review and history for a single maintainer.

## Negative consequences and trade-offs

- Mixed TypeScript and Python tooling in one repository.
- CI must avoid running everything on every change, or it will be slow.
- Repository permissions are all-or-nothing; there is no per-component access control.
- Risk of unintended coupling between components.

## Mitigation strategies

- Enforce dependency direction: `apps/*` may depend on `packages/shared`; `packages/shared` depends on no app; the processor communicates only through the API contract.
- Use CI path filters to run only relevant jobs.
- Keep each component's tooling configuration inside its own directory where possible.
- Generate or validate the Python side of the lesson manifest against the same schema used by `packages/shared`, so the contract stays consistent across languages.

## Conditions for revisiting

- Additional maintainers need separate access control.
- CI time becomes a bottleneck despite path filters.
- A component (for example, the processor) becomes independently useful and needs its own release cycle.
