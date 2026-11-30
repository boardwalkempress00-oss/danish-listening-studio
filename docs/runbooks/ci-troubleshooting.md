# CI Troubleshooting Runbook

How to diagnose and fix CI and branch-governance failures **without bypassing governance**. Architecture and settings are described in [CI architecture and repository governance](../architecture/ci-governance.md).

## Ground rules

- Fix the cause in a pull request. Do not disable rules, add broad ignores, or edit the ruleset to get a change merged.
- Do not use `--no-verify`, force pushes to `main`, or ruleset bypasses. The `Protect main` ruleset has no bypass actors by design.
- Changes to the ruleset, repository settings or Git history rewrites require explicit approval (see [CLAUDE.md](../../CLAUDE.md)).
- Never paste secrets into issues, pull requests, commit messages or logs while troubleshooting.

## Quick triage

| Symptom | Go to |
| --- | --- |
| `CI Quality Gate` failed | [5. CI Quality Gate failure](#5-ci-quality-gate-failure) |
| `Workflow validation (actionlint)` failed | [1. actionlint failure](#1-actionlint-failure) |
| `Markdown lint (markdownlint-cli2)` failed | [2. Markdown lint failure](#2-markdown-lint-failure) |
| `Secret scanning (Gitleaks)` failed | [3. Gitleaks detection](#3-gitleaks-detection) |
| `Repository validation` failed | [4. Repository structure validation failure](#4-repository-structure-validation-failure) |
| "Expected — Waiting for status to be reported" | [6. Missing or pending required status check](#6-missing-or-pending-required-status-check) |
| Merge button disabled | [7. Blocked pull request](#7-blocked-pull-request) |
| `git push` to `main` rejected | [8. Direct push rejected](#8-direct-push-rejected) |
| "This branch is out-of-date with the base branch" | [9. Outdated feature branch](#9-outdated-feature-branch) |

## 1. actionlint failure

**Symptoms:** the `Workflow validation (actionlint)` job fails at "Verify shellcheck is available", "Install actionlint" or "Run actionlint".

**Diagnose:**

- *Run actionlint* fails: the log lists `file:line:col` findings. Shell findings such as `SC2086` come from shellcheck inside `run:` blocks.
- *Verify shellcheck is available* fails: the runner image no longer provides shellcheck. This is an infrastructure change, not a code defect.
- *Install actionlint* fails at `sha256sum`: the downloaded archive does not match the pinned checksum. Treat it as a possible supply-chain issue. Do not "fix" it by changing the checksum without verifying the release.

**Fix:**

- Correct the workflow syntax or shell issue reported. Quote variables, and pass untrusted values through `env:` rather than `${{ }}` inside `run:`.
- Disable a specific shellcheck finding only with a targeted, justified directive, never globally.
- When updating actionlint deliberately, update `ACTIONLINT_VERSION` and `ACTIONLINT_SHA256` together from the official release checksums file, in a dedicated pull request.

**Reproduce locally:**

```bash
actionlint -color
```

## 2. Markdown lint failure

**Symptoms:** the `Markdown lint (markdownlint-cli2)` job fails, with annotations such as `docs/file.md:3:1 MD018/no-missing-space-atx`. For example, PR #2 failed deliberately with MD018 on a temporary test file.

**Diagnose:** each annotation names the file, line, rule ID and a link to the rule documentation.

**Fix:**

- Correct the Markdown. Common rules:
  - **MD022 and MD032:** blank lines around headings and lists.
  - **MD040:** code fence language, such as `text`, `bash` or `yaml`.
  - **MD060:** table pipe spacing, such as `| --- | --- |`.
  - **MD036:** emphasis used as a heading.
- Do not disable rules in `.markdownlint-cli2.jsonc` to make a change pass. Only MD013 (line length) is disabled, by design.
- markdownlint-cli2 can apply some fixes automatically (see the command below); review the diff afterwards.

**Reproduce locally** (same version and configuration as CI):

```bash
npx --yes markdownlint-cli2@0.24.2 "**/*.md"
# optional automatic fixes, then review with git diff:
npx --yes markdownlint-cli2@0.24.2 --fix "**/*.md"
```

## 3. Gitleaks detection

**Symptoms:** `Secret scanning (Gitleaks)` fails with `leaks found: N`. Findings are redacted in the log and show the rule ID, file, line and commit.

**If the secret is real, treat it as an incident** ([SECURITY.md](../../SECURITY.md#incident-response)):

1. **Revoke or rotate the credential first.** Removing it from Git does not make it safe again.
2. Remove the secret from the branch and replace it with configuration loaded from a secret store or a git-ignored local file (`.env`, `.dev.vars`).
3. If the commit exists only on an unmerged feature branch, rewrite that branch's history, or recreate the branch, so the secret is not merged. Force-pushing a feature branch rewrites shared history, so confirm before doing it.
4. If the secret reached `main`, history rewriting is a destructive operation that **requires explicit approval**. Rotation is mandatory regardless.

**If it is a false positive:**

- Change the test data so it does not look like a real credential, for example by using obvious placeholders.
- If that is not possible, add the specific finding fingerprint to a `.gitleaksignore` file in a reviewed pull request, with a justification in the pull request description. Do not disable rules or add broad path allowlists.

**Reproduce locally:** use Gitleaks 8.30.1 obtained from the official release and verified against its checksums file.

```bash
gitleaks git --redact --verbose --no-banner --exit-code 1 .   # full history, as in CI
gitleaks dir --redact --no-banner --exit-code 1 .             # working tree, including uncommitted files
```

GitHub push protection is also enabled. If a push is rejected for containing a secret, follow the same steps. Do not use the "allow secret" bypass for real credentials.

## 4. Repository structure validation failure

**Symptoms:** `Repository validation` fails with `::error::` lines such as:

| Message | Cause | Fix |
| --- | --- | --- |
| `Missing, empty or ignored required directory: <dir>/` | A required directory has no non-ignored files | Restore its content or `.gitkeep`, or check `.gitignore` is not hiding it |
| `Required file is missing or ignored: <file>` | Required document deleted, renamed or ignored | Restore it; if a rename is intended, update the script in the same pull request |
| `Required file is empty: <file>` | Required document has no content | Restore its content |
| `<adr> is missing required section: <section>` | An ADR lacks a mandatory heading or field | Add the section using the existing ADR structure |
| `<adr> is tracked but missing from the working tree` | ADR deleted locally but still tracked | Restore it or remove it from Git deliberately |
| `Local data file is tracked and must be removed from Git: <path>` | Audio or transcript data was committed | Remove it from the index (`git rm --cached <path>`); never commit local data; check whether it contains copyrighted or personal content |

An ADR is reported `ok` only when all required sections are present.

**Reproduce locally:**

```bash
bash .github/scripts/validate-repository.sh
```

The script counts tracked files plus untracked files that are not ignored, so a local run before committing matches what CI will check.

## 5. CI Quality Gate failure

**Symptoms:** `CI Quality Gate` fails. It is the only required check, so the pull request cannot merge.

**Diagnose:** open the gate log. It prints every dependency and its result, followed by one of these messages:

| Message | Meaning | Action |
| --- | --- | --- |
| `Required job did not succeed: <job> (failure)` | That validation job failed | Fix the named job using the sections above |
| `Required job did not succeed: <job> (skipped)` | A dependency was skipped (for example, a condition was added to it) | Remove the unintended condition; validation jobs should always run |
| `Required job did not succeed: <job> (cancelled)` | A dependency was cancelled or timed out | Re-run the workflow; if it repeats, investigate the job timeout |
| `Dependency results are empty.` / `malformed or missing a result.` | The gate received unexpected data | Check recent changes to the gate job in `ci.yml`; this should not occur in normal operation |

**Do not** weaken the gate condition or script, or remove a job from `needs`, to get a merge through. Changes to the gate follow [ADR 0005](../architecture/adr/0005-ci-quality-gate.md) and need review.

## 6. Missing or pending required status check

**Symptoms:** the pull request shows `CI Quality Gate` as "Expected — Waiting for status to be reported", or the check never appears.

**Diagnose and fix:**

| Cause | Fix |
| --- | --- |
| The pull request does not target `main` | CI runs only for pull requests targeting `main`; retarget it |
| The workflow run was cancelled (superseded by a newer push) | Wait for the newer run; cancelled runs intentionally produce no gate result |
| The workflow file is invalid, so no jobs started | Check the Actions tab for a workflow error; fix `ci.yml` and push |
| The gate job was renamed | The ruleset requires the exact name `CI Quality Gate`; restore the name |
| Workflow is still queued or running | Wait; check the Actions tab |
| Actions disabled or runner outage | Check the repository Actions settings and GitHub status; do not bypass the rule |

To re-run without new commits, use "Re-run all jobs" in the Actions tab, or:

```bash
gh run list --workflow CI --limit 5
gh run rerun <run-id>
```

## 7. Blocked pull request

The `Protect main` ruleset blocks merging until **all** of these hold:

- `CI Quality Gate` succeeded on the latest commit.
- The branch is up to date with `main` (strict policy).
- All review conversations are resolved.
- Squash merge is used (the only enabled method).

Check the merge box at the bottom of the pull request, or:

```bash
gh pr checks <number>
gh pr view <number> --json mergeStateStatus,mergeable,reviewDecision
```

Fix each unmet condition. Do not disable rules, edit the ruleset, or merge locally and push to `main`; the push will be rejected.

## 8. Direct push rejected

**Symptoms:** `git push origin main` fails with ruleset violations such as "Changes must be made through a pull request" and "Required status check "CI Quality Gate" is expected". This behaviour was verified on 2026-11-30.

**Fix:** move the commits to a feature branch and open a pull request.

```bash
git switch -c <type>/<short-description>   # new branch at your current commit
git push -u origin <type>/<short-description>
gh pr create --base main
# then reset local main to match the remote (discards local-only commits on main;
# they are preserved on the feature branch created above)
git switch main
git reset --hard origin/main
```

Check that the feature branch contains your commits before resetting `main`.

## 9. Outdated feature branch

**Symptoms:** "This branch is out-of-date with the base branch"; merge blocked by the strict status check policy.

**Fix:** update the branch, then let CI run again on the updated code.

- In the pull request, use **Update branch** (enabled for this repository), or
- Locally:

```bash
git fetch origin
git switch <feature-branch>
git merge origin/main        # or: git rebase origin/main (then force-push the feature branch only)
git push
```

Resolve conflicts carefully. The new CI run must pass before merging. Never force-push `main`.

## 10. Local reproduction

Run all CI checks locally from the repository root:

```bash
actionlint -color
npx --yes markdownlint-cli2@0.24.2 "**/*.md"
bash .github/scripts/validate-repository.sh
gitleaks git --redact --verbose --no-banner --exit-code 1 .
gitleaks dir --redact --no-banner --exit-code 1 .
git diff --check
```

Local tools may differ from CI. For example, the runner's shellcheck version can differ from a local install. When results differ, CI is authoritative.

## 11. Inspect governance (read-only)

These commands only read settings and history:

```bash
gh api repos/{owner}/{repo}/rulesets                       # rulesets
gh api repos/{owner}/{repo}/rules/branches/main            # rules effective on main
gh api repos/{owner}/{repo}/rulesets/rule-suites           # recent rule evaluations (accepted and rejected pushes)
gh api repos/{owner}/{repo}/actions/permissions/workflow   # default GITHUB_TOKEN permissions
gh api repos/{owner}/{repo} --jq '{allow_squash_merge, allow_merge_commit, allow_rebase_merge, security_and_analysis}'
gh run list --workflow CI --limit 10
gh run view <run-id> --log-failed
```

`gh` replaces `{owner}` and `{repo}` with the current repository's values.
