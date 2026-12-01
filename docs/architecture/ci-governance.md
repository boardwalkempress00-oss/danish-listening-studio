# CI Architecture and Repository Governance

This document describes the continuous integration (CI) pipeline and repository governance **as currently implemented**, and separates verified evidence from expected behaviour.

- Workflow: [.github/workflows/ci.yml](../../.github/workflows/ci.yml)
- Repository validation script: [.github/scripts/validate-repository.sh](../../.github/scripts/validate-repository.sh)
- Markdown lint configuration: [.markdownlint-cli2.jsonc](../../.markdownlint-cli2.jsonc)
- Decision record: [ADR 0005 — Parallel validation jobs with a single dynamic CI Quality Gate](adr/0005-ci-quality-gate.md)
- Troubleshooting: [CI troubleshooting runbook](../runbooks/ci-troubleshooting.md)

> **Scope.** The CI pipeline currently validates repository content only: workflows, Markdown, secrets and repository structure. There is no application code yet, so there are no build, unit test, end-to-end test or deployment jobs. Those are planned (see [Deferred improvements](#deferred-improvements)).

## Evidence levels

| Label | Meaning |
| --- | --- |
| **Verified** | Observed in GitHub API data, workflow run logs or ruleset evaluation history (read-only inspection on 2026-11-30) |
| **Configured** | Present in repository files or settings, but the specific behaviour has not been exercised |
| **Expected** | Documented GitHub behaviour that follows from the configuration; not tested in this repository |

## 1. Workflow triggers

| Trigger | Scope | Purpose |
| --- | --- | --- |
| `pull_request` | Pull requests targeting `main` | Validate proposed changes before merge; produces the required status check |
| `push` | Pushes to `main` (in practice, squash merges) | Validate the resulting `main` commit |
| `workflow_dispatch` | Manual | Re-run validation on demand |

`pull_request_target` is not used, so pull request code never runs with elevated permissions or secrets.

## 2. Architecture

```mermaid
flowchart LR
    trigger["Trigger<br/>pull_request to main<br/>push to main<br/>workflow_dispatch"]

    subgraph parallel["Parallel validation jobs - no needs between them"]
        wv["workflow-validation<br/>actionlint 1.7.12 + shellcheck"]
        ml["markdown-lint<br/>markdownlint-cli2 0.24.2"]
        ss["secret-scanning<br/>Gitleaks 8.30.1, full history"]
        rv["repository-validation<br/>validate-repository.sh"]
    end

    gate["CI Quality Gate<br/>needs: all four<br/>if: not cancelled<br/>evaluates toJSON of needs"]
    ruleset["Ruleset: Protect main<br/>required check: CI Quality Gate<br/>strict, PR required"]
    merge["Squash merge to main"]

    trigger --> wv
    trigger --> ml
    trigger --> ss
    trigger --> rv
    wv --> gate
    ml --> gate
    ss --> gate
    rv --> gate
    gate -->|"status check"| ruleset
    ruleset -->|"all rules pass"| merge
```

### Parallel validation jobs

| Job ID | Check name | Responsibility | Timeout |
| --- | --- | --- | --- |
| `workflow-validation` | Workflow validation (actionlint) | Verifies shellcheck is present, then lints all workflows with actionlint (which runs shellcheck on `run:` scripts) | 5 min |
| `markdown-lint` | Markdown lint (markdownlint-cli2) | Lints `**/*.md` with all default rules except MD013 (line length); skips git-ignored files | 5 min |
| `secret-scanning` | Secret scanning (Gitleaks) | Scans the full Git history with default Gitleaks rules; findings are redacted in logs | 10 min |
| `repository-validation` | Repository validation | Checks required directories, required documents, required ADR sections, and that nothing under `data/` is tracked | 5 min |

The four jobs declare no `needs`, so GitHub schedules them concurrently. **Verified:** in all five recorded runs the four jobs started within about one second of each other, and the gate started only after all four completed.

## 3. Dynamic CI Quality Gate

### Orchestration with `needs`

The `ci-quality-gate` job (check name **CI Quality Gate**) lists all four validation jobs in `needs` and uses `if: ${{ !cancelled() }}`:

- It runs after its dependencies finish, whether they succeeded, failed or were skipped.
- It does not run when the workflow run itself is cancelled.

### Dynamic evaluation with `toJSON(needs)`

The gate passes `${{ toJSON(needs) }}` to its script through the `NEEDS_JSON` environment variable, not by interpolating it into the script. It then evaluates **every** entry with `jq`. Adding a job to `needs` automatically includes it in the gate; no script change is required.

### Fail-closed behaviour

The gate exits with failure if any of these is true:

| Condition | Message |
| --- | --- |
| `NEEDS_JSON` is unset, empty or whitespace | `Dependency results are empty.` |
| Not valid JSON, not an object, an empty object, a job entry that is not an object, or a missing or non-string `result` | `Dependency results are malformed or missing a result.` |
| Any job result other than `success` (`failure`, `skipped`, `cancelled`) | `Required job did not succeed: <job> (<result>)` |

**Verified:**

- The PR #2 run on commit `6b4c245` (run 46403130130) failed `markdown-lint` with MD018. The gate printed each dependency's result and failed with `Required job did not succeed: markdown-lint (failure)`.
- Successful runs printed `All required jobs succeeded.`
- The empty, malformed, skipped, cancelled, extra-dependency and job-name-injection cases were tested locally against the gate script extracted from the workflow, but have not occurred in GitHub.

## 4. Concurrency and cancellation

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

- **Pull requests:** a new push to a pull request cancels the in-progress run for the same pull request ref (`refs/pull/<n>/merge`).
- **`main`:** push and manual runs are never cancelled, so every `main` commit receives a complete result. Runs for the same `main` ref still queue in the same group.
- Cancellation behaviour is **configured** but has not been observed in a recorded run.

## 5. Permissions

### Workflow token (`GITHUB_TOKEN`)

| Control | Value | Evidence |
| --- | --- | --- |
| Workflow-level `permissions` | `contents: read` only; no job overrides it | Configured in `ci.yml` |
| Repository default workflow permissions | `read` | Verified (repository Actions settings) |
| Workflows can approve pull requests | Disabled | Verified (repository Actions settings) |
| Checkout credentials | `persist-credentials: false` in every job | Configured in `ci.yml` |
| Secrets used by CI | None | Configured in `ci.yml` |

### Human identity versus workflow token

| Identity | Capability | Constraint |
| --- | --- | --- |
| Repository owner (human) | Administers the repository and can change settings and rulesets | The `Protect main` ruleset has **no bypass actors**, and the API reports `current_user_can_bypass: never`, so the owner's pushes to `main` are subject to the same rules |
| `GITHUB_TOKEN` in CI | Read repository contents | Cannot push, approve reviews, or access secrets; untrusted pull request code runs with this read-only token |

Because the owner can still edit or disable the ruleset, governance relies on the owner not weakening rules to merge. Rule changes are visible in the ruleset version history.

## 6. Supply chain pinning

### External actions (full commit SHAs)

| Action | Version | Commit SHA | Upstream verification |
| --- | --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` | Lightweight tag resolves to this commit; commit signature verified by GitHub; reachable from upstream `main` |
| `DavidAnson/markdownlint-cli2-action` | v25.1.0 | `3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7` | Annotated, signed tag peels to this commit; the commit itself is unsigned; reachable from upstream `main` |

### Tools (pinned version plus SHA-256)

| Tool | Version | Artifact | Integrity control |
| --- | --- | --- | --- |
| actionlint | 1.7.12 | `actionlint_1.7.12_linux_amd64.tar.gz` | `sha256sum --check --strict` against a value from the release checksums file |
| Gitleaks | 8.30.1 | `gitleaks_8.30.1_linux_x64.tar.gz` | Same |
| markdownlint-cli2 | 0.24.2 | Bundled in the pinned action | Covered by the action SHA pin |
| shellcheck | Runner-provided | Preinstalled on `ubuntu-24.04` | Presence checked; version not pinned |

**Verified:** run logs show both checksums reported `OK`. The runner provided shellcheck 0.9.0 in run 46406405747.

The checksums come from the same release as the binaries. They detect corruption or substitution in transit, not a compromised release. Signature and provenance verification is deferred.

The repository setting that would *require* SHA-pinned actions (`sha_pinning_required`) is currently disabled, and all actions are allowed. Pinning is enforced by convention and review, not by a repository setting.

## 7. Secret scanning and push protection

| Layer | Status | Evidence |
| --- | --- | --- |
| Gitleaks in CI, full history (`fetch-depth: 0`) | Active | Verified: checkout logged `fetch-depth: 0`; Gitleaks scanned 2 commits on the `main` push run and 4 on the latest PR #2 run; no leaks found |
| GitHub secret scanning | Enabled | Verified (repository `security_and_analysis`) |
| GitHub push protection | Enabled | Verified that it is enabled. The rejected direct push below shows the `secret_scanning` rule was evaluated and passed. Blocking of an actual secret has **not** been tested |
| Non-provider patterns, validity checks | Disabled | Verified (repository `security_and_analysis`) |

## 8. Branch ruleset and required status checks

Governance uses a repository **ruleset** named `Protect main`, not classic branch protection. The classic branch protection API reports that `main` is not protected.

| Rule | Setting |
| --- | --- |
| Target | `refs/heads/main`; enforcement `active`; no bypass actors |
| Restrict deletions | Enabled |
| Block force pushes (`non_fast_forward`) | Enabled |
| Require a pull request | Enabled; 0 required approvals; stale approvals dismissed on push; conversation resolution required |
| Require status checks | `CI Quality Gate`, bound to the GitHub Actions app (integration ID 15368) |
| Strict policy | `strict_required_status_checks_policy: true`: the branch must be up to date with `main` before merging |

Only the gate is a required check. The individual validation jobs are not required directly; see [ADR 0005](adr/0005-ci-quality-gate.md). Binding the check to the GitHub Actions app means a status with the same name from another source cannot satisfy it (**expected** GitHub behaviour).

### Strict branch update policy

With the strict policy, a pull request whose branch is behind `main` cannot merge until it is updated (the repository allows the "Update branch" button) and the gate passes again on the updated code. This prevents merging changes that were only validated against an older `main`. It is **configured** but has not been exercised in a recorded pull request.

### Ruleset history

| Version | Time (UTC) | Rules |
| --- | --- | --- |
| 1 | 2026-11-29 10:12 | Deletion, non-fast-forward, pull request |
| 2 | 2026-11-30 10:32 | Adds required status check `CI Quality Gate` (strict) |

PR #1 was merged at 10:23 UTC, **before** the required status check existed. Its CI run passed, but the merge was not gated by the check. PR #2 ran under version 2.

## 9. Merge strategy

| Setting | Value |
| --- | --- |
| Allowed merge methods (repository setting) | **Squash only**: merge commits and rebase merges disabled |
| Squash commit title / message | Pull request title / pull request body |
| Delete head branch on merge | Enabled |
| Auto-merge | Disabled |

**Verified:** the PR #1 merge commit `f1d2902` has a single parent and the pull request title as its subject.

Because the squash commit title is the pull request title, **pull request titles must follow Conventional Commits** (see [CONTRIBUTING.md](../../CONTRIBUTING.md#conventional-commits)).

The ruleset's own `allowed_merge_methods` lists merge, squash and rebase. The effective method is squash-only because of the repository setting. Aligning the ruleset to squash-only is a recommended follow-up.

## 10. Evidence summary

| Behaviour | Evidence level | Source |
| --- | --- | --- |
| All jobs pass on a clean change | Verified | PR #1 run 46398919901 (`8105fe4`); `main` push run 46399527610 (`f1d2902`) |
| A failing validation job fails the gate | Verified | PR #2 run 46403130130 (`6b4c245`): MD018 in a temporary test file; gate failed naming `markdown-lint` |
| Fixing the failure restores the gate | Verified | PR #2 runs 46404578935 (`b748d56`) and 46406405747 (`91a4cfd`) succeeded |
| Required check `CI Quality Gate` is configured, strict, app-bound | Verified | Ruleset `Protect main`, version 2 |
| Direct push to `main` is rejected | Verified | Ruleset evaluation at 11:01 UTC: push of `6fe075f` failed `pull_request` ("Changes must be made through a pull request") and `required_status_checks` ("Required status check "CI Quality Gate" is expected") |
| Merging is blocked while the gate fails | Expected | Follows from ruleset version 2; PR #2 was closed unmerged and no merge attempt is recorded |
| Out-of-date branches must update before merging | Expected | Strict policy configured; not exercised |
| Push protection blocks a pushed secret | Expected | Enabled; not exercised |
| Gate fails closed on empty or malformed `needs` data | Verified locally only | Gate script extracted from `ci.yml` and run against simulated input |
| PR-only cancellation of superseded runs | Expected | Configured; not observed |

The evidence can be re-inspected with the read-only commands in the [troubleshooting runbook](../runbooks/ci-troubleshooting.md#11-inspect-governance-read-only).

## 11. Known limitations

- **Content-only CI:** no build, type-check, unit test, end-to-end test or dependency vulnerability scan exists yet, because there is no application code.
- **Gate scope equals `needs`:** a validation job added to the workflow but not to the gate's `needs` is not enforced.
- **Checksum source:** tool checksums share a trust root with the downloaded release; no signature or provenance verification.
- **Unpinned runner tools:** shellcheck and jq come from the runner image and can change when the image changes; the `ubuntu-24.04` label receives image updates.
- **Owner can change governance:** the ruleset has no bypass actors, but the repository owner can edit or disable it.
- **Zero required approvals:** suitable for a single maintainer; no second-person review is enforced.
- **Ruleset merge methods:** broader than the effective repository setting.
- **Pin maintenance:** SHA and version pins are updated manually.

## Deferred improvements

Documented here and intentionally **not implemented** in this step.

| Improvement | Notes |
| --- | --- |
| Dependabot | Version updates for `github-actions` (and later npm/Python) so pins do not go stale; Dependabot security updates are currently disabled |
| Release signature and provenance verification | Verify tool signatures or build attestations in addition to checksums |
| Application-specific CI | Type-checking, Vitest, Pytest, Playwright, builds and dependency vulnerability scanning once code exists; each new job is added to the gate's `needs`. The Python audio processor's gates are proposed in [Testing strategy, section 10](testing-strategy.md#10-proposed-step-38-quality-gates) |
| Deployment environment governance | GitHub environments for DEV, TEST and PROD with protection rules and manual PROD approval, per [ADR 0004](adr/0004-environment-isolation.md) |
| Reusable workflow standardization | Extract shared setup (pinned tool install, checkout) into reusable workflows or composite actions as more workflows appear |
| Require SHA pinning setting | Enable the repository setting that rejects unpinned actions |
| Align ruleset merge methods | Restrict the ruleset's allowed merge methods to squash |
