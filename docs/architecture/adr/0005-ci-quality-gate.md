# ADR 0005: Use parallel validation jobs with a single dynamic CI Quality Gate

- **Status:** Accepted
- **Date:** 2026-11-30

## Context

Pull requests to `main` must pass automated validation before merging ([CLAUDE.md](../../../CLAUDE.md), [CONTRIBUTING.md](../../../CONTRIBUTING.md)). The initial pipeline has four independent checks: workflow lint, Markdown lint, secret scanning and repository structure validation. More jobs will follow when application code exists (type-checking, unit, integration and end-to-end tests, builds, dependency scanning).

GitHub branch rulesets enforce status checks by **name**. Requiring each job individually means every added, renamed or removed job also needs a ruleset change. A mismatch either blocks all merges (a required check that never reports) or silently leaves a new job unenforced. In addition, a job skipped by a condition reports as skipped, and GitHub treats a skipped required check as passing.

Implementation details and evidence are in [CI architecture and repository governance](../ci-governance.md).

## Decision

1. Run the validation jobs **in parallel**, with no `needs` between them.
2. Add one final job, **CI Quality Gate**, that:
   - lists every validation job in `needs`;
   - runs with `if: ${{ !cancelled() }}`, so it reports even when dependencies fail or are skipped;
   - receives `toJSON(needs)` through an environment variable and evaluates **every** dependency with `jq`;
   - **fails closed**: empty or malformed dependency data, a missing result, or any result other than `success` fails the gate.
3. Require **only** `CI Quality Gate` in the `Protect main` ruleset, bound to the GitHub Actions app, with the strict up-to-date policy.
4. Keep the gate's check name stable. New validation jobs are enforced by adding them to the gate's `needs`, without changing the ruleset.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Require every validation job as a separate status check | Ruleset must change with every job change; renamed or removed jobs block merges; new jobs are unenforced until someone remembers to add them; skipped jobs count as passing |
| A single job running all validations sequentially | Slower; one failure can hide later results; mixes unrelated tool setup; harder to read failures |
| Gate with `if: always()` | Also runs on cancelled workflow runs and reports a misleading failure for superseded runs |
| Gate that checks a hard-coded list of job results | Adding a job to `needs` without updating the script leaves it unchecked; duplicated lists drift |
| Third-party "all checks passed" action | Adds an external dependency for logic that is a few lines of shell and `jq` |

## Positive consequences

- One stable required check name; the ruleset rarely changes.
- Validation jobs run concurrently, so total time is roughly the slowest job plus the gate.
- Each failure is visible as its own job with focused logs, and the gate names every failed dependency.
- Skipped, cancelled or malformed results cannot pass the gate.
- New jobs are enforced by adding them to `needs`; the gate script does not change.

## Negative consequences and trade-offs

- **Enforcement depends on `needs`:** a validation job that is not listed in the gate's `needs` is not enforced, and the ruleset cannot detect this.
- **Indirection:** contributors see a failed gate and must open the failed dependency to find the cause.
- **Extra job:** the gate adds a short runner job to every run.
- **Single point of definition:** an incorrect change to the gate job, such as weakening its condition or script, weakens enforcement for every check.
- **Not run when cancelled:** a cancelled run produces no gate result. This is intended for superseded pull request runs, but means a cancelled run cannot satisfy the requirement.

## Mitigation strategies

- Review every change to `ci.yml` with attention to the gate's `needs`, condition and script. Workflow changes are linted by actionlint in CI.
- The gate prints every dependency and its result, and emits an error naming each failed job.
- Keep the gate logic small, dependency-free apart from runner-provided `jq`, and tested locally against success, failure, skipped, cancelled, missing, empty and malformed inputs.
- Document troubleshooting in the [CI troubleshooting runbook](../../runbooks/ci-troubleshooting.md).
- Consider a future automated check that every non-gate job appears in the gate's `needs`.

## Conditions for revisiting

- GitHub provides a native way to require "all jobs in a workflow" as one enforceable check.
- The pipeline splits into multiple workflows, requiring a cross-workflow aggregation approach.
- Deployment workflows need separate required checks with different trust boundaries.
- The gate pattern causes repeated confusion or missed enforcement in practice.
