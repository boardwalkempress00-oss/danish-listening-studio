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
| `Python Quality` failed | [10. Python Quality failures](#10-python-quality-failures): find the failed step in the table there |
| `python-test-reports` artifact missing or empty | [10.6 Missing diagnostic artifacts](#106-missing-diagnostic-artifacts) |
| Python Quality slower than usual / `No GitHub Actions cache found` | [10.7 Cache misses](#107-cache-misses) |
| Updating the pinned FFmpeg build | [11. Safe FFmpeg upgrade](#11-safe-ffmpeg-upgrade) |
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
| `Required job did not succeed: <job> (failure)` | That validation job failed | Fix the named job using the sections above; for `python-quality` see [section 10](#10-python-quality-failures) |
| `Required job did not succeed: <job> (skipped)` | A dependency was skipped (for example, a condition was added to it) | Remove the unintended condition; validation jobs should always run |
| `Required job did not succeed: <job> (cancelled)` | A dependency was cancelled or timed out | Re-run the workflow; if it repeats, investigate the job timeout |
| `Dependency results are empty.` / `malformed or missing a result.` | The gate received unexpected data | Check recent changes to the gate job in `ci.yml`; this should not occur in normal operation |

The gate log only names the failing job. The cause is always in that job's own log; for example, in PR #11 run 46860087845 the gate reported `python-quality (failure)` and the Python Quality log showed the failing test.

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

- `CI Quality Gate` succeeded on the latest commit. This requires all five validation jobs, including Python Quality, to succeed.
- The branch is up to date with `main` (strict policy).
- All review conversations are resolved.
- Squash merge is used (the only enabled method).

Check the merge box at the bottom of the pull request, or:

```bash
gh pr checks <number>
gh pr view <number> --json mergeStateStatus,mergeable,reviewDecision
```

`mergeStateStatus` values seen in this repository:

| Value | Meaning |
| --- | --- |
| `BLOCKED` | A ruleset requirement is unmet; most often `CI Quality Gate` failed or is still running (verified on PR #11 while Python Quality failed) |
| `BEHIND` | The branch is out of date with `main`; see [section 9](#9-outdated-feature-branch) |
| `CLEAN` | All requirements are met (verified on PR #11 after recovery) |

`mergeable: MERGEABLE` only means there are no Git conflicts; it does not mean the rules are satisfied.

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

## 10. Python Quality failures

**Symptoms:** `Python Quality` fails, and `CI Quality Gate` fails with `Required job did not succeed: python-quality (failure)`.

**Diagnose:** find the first failed step. Steps after it are skipped, except the report upload.

```bash
gh run view <run-id> --json jobs \
  --jq '.jobs[] | select(.name=="Python Quality") | .steps[] | "\(.number) \(.name): \(.conclusion)"'
gh run view <run-id> --log-failed
```

| Failed step | Go to |
| --- | --- |
| Set up uv / Install Python | Transient download failure: re-run. If it repeats, check GitHub status and the pinned uv version |
| Install FFmpeg (pinned, checksum-verified) / Verify FFmpeg build and required components | [10.2](#102-ffmpeg-download-and-checksum-failures) |
| Verify dependency lockfile / Synchronize Python dependencies / Verify Python environment | [10.1](#101-dependency-lockfile-failures) |
| Check Python linting / formatting / types | [10.3](#103-ruff-and-mypy-failures) |
| Run Python tests | [10.4](#104-pytest-and-coverage-failures) |
| Build Python package / Smoke test installed package | [10.5](#105-build-and-wheel-smoke-test-failures) |

All commands below run from `tools/audio-processor/`. Use `uv run --locked` so the local environment matches CI.

### 10.1 Dependency lockfile failures

| Symptom | Cause | Fix |
| --- | --- | --- |
| `uv lock --check` fails: lockfile needs to be updated | `pyproject.toml` changed without updating `uv.lock` | Run `uv lock`, review the `uv.lock` diff, commit both files. Justify new dependencies in the PR ([CONTRIBUTING.md](../../CONTRIBUTING.md#dependency-management)) |
| `uv sync --locked` fails | Lockfile and project metadata disagree, or a locked package is unavailable for Linux x86_64 | Run `uv lock --check` locally; ensure the package has a Linux wheel or sdist |
| `uv pip check` fails | Incompatible installed requirements | Fix the version constraints and re-lock |
| Python version assertion fails | `uv python install` produced a different interpreter, or `.python-version` changed | Keep `ci.yml`, `.python-version` and `requires-python` consistent |

Do not remove `--locked` or `uv lock --check` to get past the failure.

### 10.2 FFmpeg download and checksum failures

| Log message | Meaning | Action |
| --- | --- | --- |
| `FFMPEG_SHA256 must be exactly 64 lowercase hexadecimal characters.` | The pin was edited incorrectly | Restore the value from the release's `checksums.sha256` |
| `Could not download pinned FFmpeg build …` | Network error, GitHub outage, or the release or asset no longer exists | Re-run once. If it repeats, open the release URL. If the release is gone, follow [section 11](#11-safe-ffmpeg-upgrade). There is intentionally no fallback |
| `sha256sum: WARNING: 1 computed checksum did NOT match` and `Checksum mismatch … Refusing to use it.` | The downloaded bytes differ from the pin | Treat it as a **possible supply-chain incident**. Do not update the checksum to match. Check whether the pin was edited (as in the deliberate test, run 46855621303) or whether the upstream asset changed; compare the release asset digest with the pin |
| `Could not extract ffmpeg and ffprobe …` / `is not a regular executable file` | The archive layout changed or `FFMPEG_BUILD` does not match the archive | Check that `FFMPEG_BUILD` is the archive's top-level directory name |
| `<tool> resolves to '…', not the pinned build` | Another FFmpeg is earlier on `PATH` | Find what installed it; do not remove the check |
| `Pinned FFmpeg lacks required <kind>: <name>` | A new build dropped a codec, muxer or filter used by the tests or processor | Choose a build variant that includes it, or update the processor and the check together |

Read-only check of the published digest:

```bash
gh api repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/<FFMPEG_RELEASE_TAG> \
  --jq '.assets[] | select(.name=="<FFMPEG_BUILD>.tar.xz") | .digest'
```

### 10.3 Ruff and mypy failures

```bash
uv run --locked ruff check .            # lint; add --fix for safe automatic fixes, then review the diff
uv run --locked ruff format --check .   # formatting; run without --check to apply
uv run --locked mypy src tests          # strict type checking
```

- Each Ruff finding names the rule, for example `W292` (no newline at end of file), `PT015` and `B011` (`assert False`; use `pytest.fail()`), all seen in PR #11.
- Fix the code rather than adding ignores. A `# noqa` or `# type: ignore[code]` needs a specific code and a justification.
- Format before linting: a formatting-only change can be committed separately.
- Test files are linted and type-checked too, including temporary ones. A failure-injection test that violates a lint rule fails at linting and never reaches pytest.

### 10.4 Pytest and coverage failures

Reproduce exactly as CI does:

```bash
AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 PYTHONUTF8=1 uv run --locked pytest \
  --cov=audio_processor --cov-report=term-missing \
  --cov-report=xml:test-results/coverage.xml --junitxml=test-results/junit.xml \
  --cov-fail-under=90
```

| Symptom | Cause | Fix |
| --- | --- | --- |
| `FAILED tests/…::<test>` | A test failed | Read the assertion in the log or in `junit.xml` from the artifact; reproduce with `uv run --locked pytest <node-id> -x` |
| Session error, exit code 4, mentioning FFmpeg | FFmpeg missing while `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1` | In CI this indicates an earlier FFmpeg step problem; locally install FFmpeg |
| `Required test coverage of 90% not reached` | New code without tests | Add tests for the uncovered lines and branches shown by `term-missing`. Do not lower `fail_under` or add `# pragma: no cover` without a justification |
| `TEST ISOLATION FAILURE` | A test wrote into the repository, changed the environment or working directory, or attempted network access | Write only to `tmp_path`; restore environment changes with `monkeypatch` |
| Expected skip count is not 1 | An extra test is being skipped | The only expected skip on Linux is the `mlx` test. Its message says "MLX Whisper extra not installed on Apple Silicon" even on Linux (a known cosmetic issue, TD-1 in [CI governance](../architecture/ci-governance.md#12-technical-debt-register)) |
| Passes locally (macOS), fails in CI (Linux) | Platform difference: file system, FFmpeg build, locale | Compare FFmpeg versions (`ffmpeg -version` is in "Verify runner environment"); CI uses FFmpeg 9.1 |

### 10.5 Build and wheel smoke test failures

- `uv build` fails: check `[build-system]` and package metadata in `pyproject.toml`.
- Smoke test cannot find the wheel: the filename is hardcoded as `danish_audio_processor-0.1.0-py3-none-any.whl`. A version bump in `pyproject.toml` needs the same change in `ci.yml` (TD-6).
- `audio-processor` fails in the smoke test but tests pass: usually a packaging problem, such as a module or data file missing from the wheel, or a wrong entry point. The smoke test runs outside the project, so it catches what in-tree tests cannot.
- Smoke-test dependencies are resolved from PyPI at run time, not from `uv.lock` (TD-5). A sudden failure without a code change may come from a new upstream release; compare the installed versions in the log with `uv.lock`.

### 10.6 Missing diagnostic artifacts

The `python-test-reports` artifact holds `junit.xml` and `coverage.xml` for 7 days.

| Situation | Explanation |
| --- | --- |
| Upload step logs `No files were found with the provided path … No artifacts will be uploaded.` | Pytest did not run because an earlier step failed (verified in runs 46857069736 and 46858080635). Fix the earlier step; the reports appear once tests run |
| Pytest ran but the artifact is missing | The report paths in the test step and the upload step diverged; this only produces a warning (TD-8) |
| Run was cancelled | Upload is skipped for cancelled runs (`if: ${{ !cancelled() }}`) |
| Artifact listed as expired | Retention is 7 days; re-run the workflow to regenerate |

Download and check the reports:

```bash
gh api repos/{owner}/{repo}/actions/runs/<run-id>/artifacts --jq '.artifacts[] | {id, name, expired}'
dir="$(mktemp -d)" && gh run download <run-id> -n python-test-reports -D "${dir}"
python3 -I -c 'import sys, xml.etree.ElementTree as E; [E.parse(f) for f in sys.argv[1:]]; print("valid")' \
  "${dir}/junit.xml" "${dir}/coverage.xml"
```

### 10.7 Cache misses

`Set up uv` logs either `Cache hit for: setup-uv-2-…` or `No GitHub Actions cache found for key: …`.

| Cause | Expected? |
| --- | --- |
| `uv.lock` changed (the key contains its hash) | Yes; the next run saves a new cache |
| First run on `main` after a pull request (caches are scoped per ref; a PR's cache is not visible to `main`) | Yes; verified in run 46861557099 |
| Runner image changed its system Python version (the key contains it, for example `3.12.3`) | Yes; one-time miss |
| Cache evicted (unused for 7 days, or repository cache storage full) | Yes |

A miss is not a failure: the job still completed in 29 s in run 46861557099. Never cache `.venv`, and do not add a cache only to reduce a few seconds.

## 11. Safe FFmpeg upgrade

Upgrade in a **dedicated pull request** that changes only the three `FFMPEG_*` values in `.github/workflows/ci.yml` (and documentation). Check for an update at least monthly, and promptly when an FFmpeg security advisory affects the decoders the processor uses.

1. **Choose a month-end build.** In [FFmpeg-Builds releases](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases), pick the last `autobuild-YYYY-MM-*` of a month. The publisher keeps month-end builds for two years and only the last 14 daily builds. Use the `linux64-lgpl` variant of a release branch (`nX.Y`), not `master`, unless there is a reason.
2. **Record the three values together:**
   - `FFMPEG_RELEASE_TAG`: the release tag;
   - `FFMPEG_BUILD`: the archive name without `.tar.xz`;
   - `FFMPEG_SHA256`: from the release's `checksums.sha256`.
3. **Cross-check the checksum independently** against the GitHub asset digest and a local download:

   ```bash
   tag=<FFMPEG_RELEASE_TAG>; build=<FFMPEG_BUILD>
   gh api "repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/${tag}" \
     --jq ".assets[] | select(.name==\"${build}.tar.xz\") | .digest"
   dir="$(mktemp -d)" && gh release download "${tag}" -R FFmpeg-Builds/FFmpeg-Builds \
     -p "${build}.tar.xz" -p checksums.sha256 -D "${dir}"
   (cd "${dir}" && grep " ${build}.tar.xz\$" checksums.sha256 | sha256sum --check --strict)
   ```

   All three sources must agree. If they do not, stop and investigate; do not use the build.
4. **Update the retention comment** in `ci.yml` with the new expiry date (release date plus two years).
5. **Open the pull request.** CI verifies the checksum, the required codecs, muxers and filters, and runs the full test suite against the new binary. Check "Verify runner environment" for the expected `ffmpeg version`.
6. **Optionally test the rejection path** with a temporary commit that changes one checksum digit, as in run 46855621303, then revert it before merging. Squash merge removes the temporary commits from `main`.
7. **Update documentation** that names the FFmpeg version or pin: [CI governance](../architecture/ci-governance.md#33-pinned-ffmpeg-with-sha-256-verification) and [Testing strategy](../architecture/testing-strategy.md).

Never point the workflow at a moving tag such as `latest`, remove the checksum check, or add an unverified fallback such as APT.

## 12. Local reproduction

Run all CI checks locally from the repository root:

```bash
actionlint -color
npx --yes markdownlint-cli2@0.24.2 "**/*.md"
bash .github/scripts/validate-repository.sh
gitleaks git --redact --verbose --no-banner --exit-code 1 .
gitleaks dir --redact --no-banner --exit-code 1 .
git diff --check
```

Python Quality, from `tools/audio-processor/` (requires FFmpeg on `PATH`):

```bash
uv lock --check && uv sync --locked
uv run --locked ruff check . && uv run --locked ruff format --check . && uv run --locked mypy src tests
AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 PYTHONUTF8=1 uv run --locked pytest --cov=audio_processor \
  --cov-report=term-missing --cov-report=xml:test-results/coverage.xml \
  --junitxml=test-results/junit.xml --cov-fail-under=90
uv build
uv run --isolated --no-project --with ./dist/danish_audio_processor-0.1.0-py3-none-any.whl audio-processor --version
```

Local tools may differ from CI. For example, the runner's shellcheck version can differ from a local install, and a local FFmpeg from Homebrew or APT is not the pinned CI build. When results differ, CI is authoritative.

## 13. Inspect governance (read-only)

These commands only read settings and history:

```bash
gh api repos/{owner}/{repo}/rulesets                       # rulesets
gh api repos/{owner}/{repo}/rules/branches/main            # rules effective on main
gh api repos/{owner}/{repo}/rulesets/rule-suites           # recent rule evaluations (accepted and rejected pushes)
gh api repos/{owner}/{repo}/actions/permissions/workflow   # default GITHUB_TOKEN permissions
gh api repos/{owner}/{repo} --jq '{allow_squash_merge, allow_merge_commit, allow_rebase_merge, security_and_analysis}'
gh run list --workflow CI --limit 10
gh run view <run-id> --log-failed
gh pr view <number> --json mergeStateStatus,mergeable,state
gh api repos/{owner}/{repo}/actions/runs/<run-id>/artifacts --jq '.artifacts[] | {id, name, expired}'
```

`gh` replaces `{owner}` and `{repo}` with the current repository's values.
