# Contributing to Danish Listening Studio

This document defines how changes are made. It complements [CLAUDE.md](CLAUDE.md), which contains the same rules in a form aimed at AI-assisted development. If the two ever conflict, raise it and fix the documents; do not silently pick one.

> Repository CI validation and `main` branch governance are implemented; see [CI architecture and repository governance](docs/architecture/ci-governance.md). Application build, test and deployment automation and environments are **planned** and do not exist yet. Those rules apply from the moment the corresponding tooling is introduced.

## GitHub Flow

1. `main` is always releasable and protected by the `Protect main` ruleset: pull request required, no direct or force pushes, no deletion, required `CI Quality Gate` check with the branch up to date, and squash merge only.
2. Create a short-lived feature branch from the latest `main`.
3. Make small, focused commits.
4. Open a pull request early; keep it scoped to one task.
5. Merge only after quality gates pass and review is complete.
6. Delete the branch after merging.

One explicitly authorized task is worked on at a time.

## Branch naming

Format: `<type>/<short-kebab-description>`

`<type>` matches the Conventional Commit types below.

| Example | Use |
| --- | --- |
| `feat/transcript-highlighting` | New functionality |
| `fix/playback-seek-drift` | Bug fix |
| `docs/architecture-overview` | Documentation only |
| `chore/pin-dependencies` | Maintenance |
| `ci/quality-gates` | CI/CD changes |
| `build/terraform-r2-buckets` | Terraform / infrastructure (commit scope `infra`) |

Rules: lowercase, hyphen-separated, no personal names, no ticket-less vague names such as `fix/stuff`.

## Conventional Commits

Format:

```text
<type>(<optional scope>): <imperative summary>

<optional body: what and why>

<optional footer: BREAKING CHANGE: ..., Refs: ...>
```

Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.

Suggested scopes: `web`, `api`, `shared`, `processor`, `infra`, `ci`, `docs`.

Examples:

```text
feat(processor): add word-level timestamps to Whisper output
fix(api): return 416 for unsatisfiable range requests
ci: add type-check job to pull request workflow
```

Breaking changes use `!` after the type/scope or a `BREAKING CHANGE:` footer.

## Pull request requirements

Every pull request must:

- Address one task and reference it in the description.
- Describe what changed, why, and how it was verified.
- List assumptions and unresolved issues.
- Include or update tests for changed behaviour.
- Update documentation and ADRs when behaviour or architecture changes.
- Contain no secrets, credentials, audio files, transcripts or local databases.
- Pass all automated quality gates.
- Include Terraform plan output (sanitized) for infrastructure changes.
- Call out any change that could create billable resources; such changes require explicit approval.

## Code review expectations

Reviewers check:

- **Correctness:** behaviour matches the requirement; edge cases and errors handled.
- **Architecture:** clean-architecture boundaries respected; domain logic free of framework and I/O concerns.
- **Types:** strict TypeScript, complete Python type hints, no unjustified `any`.
- **Security:** least privilege, no secrets, private storage preserved, authentication not bypassed.
- **Reliability:** idempotent operations, structured logging, meaningful error handling.
- **Tests:** appropriate level and coverage of the change.
- **Cost:** no unapproved billable resources; free-tier impact considered.

Authors respond to every comment. A pull request is merged only when all review threads are resolved.

## Automated quality gates (planned)

**Currently enforced:** every pull request to `main` runs actionlint, markdownlint-cli2, Gitleaks (full history) and repository structure validation in parallel. The single required check, `CI Quality Gate`, passes only if all of them succeed. See [CI architecture and repository governance](docs/architecture/ci-governance.md), [ADR 0005](docs/architecture/adr/0005-ci-quality-gate.md) and the [CI troubleshooting runbook](docs/runbooks/ci-troubleshooting.md). Pull requests are squash-merged with the pull request title as the commit subject, so **pull request titles must follow Conventional Commits**.

The following checks are planned to run in GitHub Actions on every pull request and before every deployment. A failing gate blocks merge and deployment.

| Gate | Scope |
| --- | --- |
| Formatting and linting | TypeScript and Python |
| Type-checking | `tsc` in strict mode; Python static type checker (tool to be selected) |
| Unit and integration tests | Vitest, Pytest |
| End-to-end tests | Playwright (critical user flows) |
| Build | Web and API builds succeed |
| Dependency vulnerability scan | Lockfile-based scanning (tooling to be selected) |
| Secret scanning | Gitleaks in CI (implemented) plus GitHub secret scanning and push protection (enabled) |
| Terraform checks | `terraform fmt -check`, `terraform validate`, plan review |

## Dependency management

- Pin exact versions; no floating ranges.
- Commit lockfiles for every package ecosystem, including `.terraform.lock.hcl`.
- Do not add a dependency without stating why it is needed in the pull request. New technologies outside the documented stack require explicit approval.
- Prefer well-maintained dependencies with permissive licences.
- Update dependencies in dedicated pull requests so failures are easy to attribute.
- Never commit `node_modules/`, virtual environments or build output.

## Testing requirements

| Level | Tool | Expectation |
| --- | --- | --- |
| Unit | Vitest, Pytest | All domain logic and pure functions |
| Integration | Vitest, Pytest | API routes, D1/R2 adapters, FFmpeg/Whisper/translation adapters |
| End-to-end | Playwright | Critical flows: sign-in boundary, playback with highlighting, sentence repeat, offline playback, progress sync |

- Tests must be deterministic and must not depend on network access or real Cloudflare resources unless explicitly marked as environment tests.
- AI model tests use small, legally usable fixtures or mocked model outputs; real copyrighted audio is never committed.
- Bug fixes include a regression test.

## Deployment promotion (planned)

| Environment | Purpose | Trigger |
| --- | --- | --- |
| DEV | Integration of merged changes | Automatic on merge to `main`, after gates pass |
| TEST | Pre-production verification, end-to-end tests against deployed services | Promotion of a build already verified in DEV |
| PROD | Personal production use | Promotion of the same build verified in TEST, after **manual approval** |

- The same build artifact is promoted between environments; it is not rebuilt per environment.
- Each environment has its own Cloudflare resources, configuration and secrets. See [ADR 0004](docs/architecture/adr/0004-environment-isolation.md).
- Database migrations are applied per environment, in order, before the code that depends on them.

## Manual production approval

- PROD deployment requires an explicit human approval step (planned: GitHub Actions environment protection rules).
- The approver confirms that TEST verification passed, migrations are understood, and no unapproved billable resources are introduced.
- AI assistants never deploy, merge or approve production changes on their own.

## Rollback principles

- **Prefer roll-forward** for small fixes; roll back when user impact is ongoing.
- **Workers:** keep the previous deployed version identifiable so it can be redeployed quickly.
- **Database:** migrations are backward compatible (expand, migrate, contract) so the previous code version keeps working against the new schema. Destructive schema changes are separated from code releases and require approval.
- **Data recovery:** use D1's point-in-time restore capability for the database. R2 objects are re-creatable from the local processor's outputs; any additional backup approach will be decided separately. Restore procedures will be documented in [docs/runbooks/](docs/runbooks/).
- **Infrastructure:** revert the Terraform change through a pull request and apply it; never edit PROD resources manually without recording it.
- Every rollback is followed by a short written incident note.
