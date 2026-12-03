# CI Architecture and Repository Governance

This document describes the continuous integration (CI) pipeline and repository governance **as currently implemented**, and separates verified evidence from expected behaviour.

- Workflow: [.github/workflows/ci.yml](../../.github/workflows/ci.yml)
- Repository validation script: [.github/scripts/validate-repository.sh](../../.github/scripts/validate-repository.sh)
- Markdown lint configuration: [.markdownlint-cli2.jsonc](../../.markdownlint-cli2.jsonc)
- Decision record: [ADR 0005 — Parallel validation jobs with a single dynamic CI Quality Gate](adr/0005-ci-quality-gate.md)
- Troubleshooting: [CI troubleshooting runbook](../runbooks/ci-troubleshooting.md)
- Python test design: [Testing strategy](testing-strategy.md)

> **Scope.** CI validates repository content (workflows, Markdown, secrets, repository structure) and the Python audio processor in `tools/audio-processor` (lockfile, lint, formatting, types, tests with coverage, package build and installed-wheel smoke test). It also covers the TypeScript workspaces, the end-to-end tests and Terraform. Deployment and monitoring run in the separate `Deploy` and `Monitor` workflows (see [Deployment and monitoring workflows](#deployment-and-monitoring-workflows)).

## Evidence levels

| Label | Meaning |
| --- | --- |
| **Verified** | Observed in GitHub API data, workflow run logs, downloaded artifacts or ruleset evaluation history (read-only inspection; repository content on 2026-11-30, Python Quality on 2026-12-02) |
| **Configured** | Present in repository files or settings, but the specific behaviour has not been exercised |
| **Expected** | Documented GitHub behaviour that follows from the configuration; not tested in this repository |
| **Estimate** | A projection, not a measurement |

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

    subgraph parallel["Eight parallel validation jobs - no needs between them"]
        wv["workflow-validation<br/>actionlint 1.7.12 + shellcheck"]
        ml["markdown-lint<br/>markdownlint-cli2 0.24.2"]
        ss["secret-scanning<br/>Gitleaks 8.30.1, full history"]
        rv["repository-validation<br/>validate-repository.sh"]
        pq["python-quality<br/>uv lock, Ruff, mypy, pytest 90%,<br/>build, wheel smoke test<br/>pinned FFmpeg 9.1"]
        ts["typescript-quality<br/>npm ci, Biome, tsc, Vitest in workerd,<br/>Wrangler dry-run build"]
        e2e["end-to-end<br/>Playwright Chromium against the<br/>local Worker stack"]
        tf["terraform-validation<br/>fmt, validate, mocked-provider tests"]
    end

    gate["CI Quality Gate<br/>needs: all eight<br/>if: not cancelled<br/>evaluates toJSON of needs"]
    ruleset["Ruleset: Protect main<br/>required check: CI Quality Gate<br/>strict, PR required, no bypass"]
    main[("Protected main<br/>squash merge only")]

    trigger --> wv
    trigger --> ml
    trigger --> ss
    trigger --> rv
    trigger --> pq
    trigger --> ts
    trigger --> e2e
    trigger --> tf
    wv --> gate
    ml --> gate
    ss --> gate
    rv --> gate
    pq --> gate
    ts --> gate
    e2e --> gate
    tf --> gate
    gate -->|"status check"| ruleset
    ruleset -->|"all rules pass"| main
```

### Parallel validation jobs

| Job ID | Check name | Responsibility | Timeout |
| --- | --- | --- | --- |
| `workflow-validation` | Workflow validation (actionlint) | Verifies shellcheck is present, then lints all workflows with actionlint (which runs shellcheck on `run:` scripts) | 5 min |
| `markdown-lint` | Markdown lint (markdownlint-cli2) | Lints `**/*.md` with all default rules except MD013 (line length); skips git-ignored files | 5 min |
| `secret-scanning` | Secret scanning (Gitleaks) | Scans the full Git history with default Gitleaks rules; findings are redacted in logs | 10 min |
| `repository-validation` | Repository validation | Checks required directories, required documents, required ADR sections, and that nothing under `data/` is tracked | 5 min |
| `python-quality` | Python Quality | Verifies the lockfile, lints, checks formatting and types, runs the full test suite with FFmpeg required and coverage ≥ 90%, builds the package and smoke-tests the installed wheel; uploads JUnit and coverage reports. See [section 3](#3-python-quality-job) | 15 min (FFmpeg install step: 5 min) |
| `typescript-quality` | TypeScript Quality | Node 24.18.0; `npm ci` from `package-lock.json` (install scripts allowed only for the pinned esbuild and workerd versions listed in `allowScripts`), `biome ci`, strict type-check, Vitest for `packages/shared`, `apps/web` (jsdom) and `apps/api` (in `workerd` with emulated D1 and R2), Node tests for the local scripts and `wrangler.jsonc`, then the web build and a `wrangler deploy --dry-run` bundle build. No Cloudflare credentials | 15 min |
| `end-to-end` | End-to-end (Playwright) | `npm ci`, installs the Chromium version pinned by `@playwright/test` in the lockfile, then runs `npm run e2e -w apps/web`: Playwright starts the complete local stack (`npm start`: web build, Worker with emulated D1 and R2, local-only development authentication, synthetic lessons) and runs the browser tests on desktop and mobile viewports. Uploads the report and traces (synthetic data only) on failure. No Cloudflare credentials | 20 min |
| `terraform-validation` | Terraform Validation | Terraform 1.15.8; `fmt -check`, `init -lockfile=readonly -backend=false`, `validate` for every environment and `terraform test` of the module with a mocked provider. No credentials, no state | 10 min |

The jobs declare no `needs`, so GitHub schedules them concurrently. **Verified:** in PR #11 recovery run 46861045727 the five jobs started between 10:25:43 and 10:25:45 UTC, and the gate started only after all five completed (10:26:22).

## 3. Python Quality job

The job runs in `tools/audio-processor` with `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1` (missing FFmpeg is a session error, not skipped tests) and `PYTHONUTF8=1`. It restates `permissions: contents: read` at job level; this is identical to the workflow default.

```mermaid
flowchart TB
    subgraph setup["Setup"]
        co["Checkout<br/>persist-credentials: false"] --> uv["setup-uv 0.11.23<br/>require-checksums, cache keyed on uv.lock"]
        uv --> py["uv python install 3.12.13"]
        py --> ff["Download pinned FFmpeg archive<br/>sha256sum --check --strict<br/>extract ffmpeg + ffprobe only"]
        ff --> ffv["Verify PATH resolution<br/>and required codecs, muxers, filters"]
        ffv --> env["Print runner environment"]
    end
    subgraph quality["Quality checks (fail fast, in order)"]
        lock["uv lock --check<br/>uv sync --locked<br/>uv pip check"] --> ruff["ruff check"]
        ruff --> fmt["ruff format --check"]
        fmt --> mypy["mypy src tests"]
        mypy --> pt["pytest, coverage ≥ 90%<br/>JUnit + Cobertura XML"]
        pt --> build["uv build"]
        build --> smoke["Installed-wheel smoke test<br/>--version, validate example"]
    end
    up["Upload python-test-reports<br/>if: not cancelled, 7 days"]
    env --> lock
    smoke --> up
    pt -.->|"also on failure"| up
```

### 3.1 Runner and Python

| Item | Value | Evidence |
| --- | --- | --- |
| Runner | `ubuntu-24.04` (x86_64) | Configured; logged by "Verify runner environment" |
| Python | 3.12.13, installed by `uv python install` (python-build-standalone) | Configured; asserted with `sys.version_info[:3] == (3, 12, 13)`. Matches `.python-version` and `requires-python = ">=3.12,<3.13"` |
| Python installation cache | None: downloaded on every run | Verified: "Install Python" takes about 1–2 s |

### 3.2 uv dependency locking and caching

| Control | Implementation |
| --- | --- |
| uv itself | `astral-sh/setup-uv` pinned by commit SHA (v10.4.1), uv version pinned to `0.11.23`, `require-checksums: true` |
| Lockfile freshness | `uv lock --check` fails if `uv.lock` does not match `pyproject.toml` |
| Reproducible environment | `uv sync --locked` installs exactly the locked versions; every later command uses `uv run --locked` |
| Consistency | `uv pip check` verifies installed requirements are compatible |
| Cache | uv download cache only (`enable-cache: true`, key includes the hash of `tools/audio-processor/uv.lock`). `.venv` is never cached |

**Cache behaviour (verified):**

| Run | Ref | Result |
| --- | --- | --- |
| 46842003148 | PR #11, first run | Miss (`No GitHub Actions cache found`); cache saved |
| 46847774261 to 46861045727 | PR #11, later runs | Hit (`Cache hit for: setup-uv-2-…-53e52c99…`); not re-saved |
| 46861557099 | `main` push after merge | **Miss**; cache saved with the same key |

GitHub Actions caches are scoped by ref: a cache created for a pull request is not visible to `main`, but caches on `main` are visible to later pull requests (**expected** GitHub behaviour). The first `main` run after a lockfile change therefore misses. The miss did not materially slow the job (29 s).

The cache key also contains the runner's system Python version (`3.12.3`), not the 3.12.13 used by the job. A runner image update that changes the system Python produces a one-time miss.

### 3.3 Pinned FFmpeg with SHA-256 verification

| Setting | Value |
| --- | --- |
| Publisher | [FFmpeg-Builds/FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) (formerly BtbN/FFmpeg-Builds) GitHub releases |
| Release tag | `autobuild-2026-11-30-12-45` (a month-end build) |
| Build | `ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1` (static, LGPLv3, FFmpeg 9.1) |
| SHA-256 | `bf268ec74d429d326b1aabcce78012d463f383ada0a2d1c438f9343a753cb1d6` |

The install step:

1. Rejects an `FFMPEG_SHA256` that is not 64 lowercase hexadecimal characters.
2. Downloads with `curl --fail`, three retries, a 20 s connect timeout and a 180 s overall limit. There is **no fallback** to APT or an unverified download.
3. Verifies the archive with `sha256sum --check --strict` **before** extracting or executing anything.
4. Extracts only `bin/ffmpeg` and `bin/ffprobe` into a fresh directory (`--no-same-owner`), deletes the archive, and rejects symlinks or non-executable files.
5. Prepends the directory to `PATH`.

"Verify FFmpeg build and required components" then checks that `ffmpeg` and `ffprobe` resolve to the pinned directory, and that the encoders (`libmp3lame`, `aac`, `flac`, `pcm_s16le`), muxers (`mp3`, `ipod`, `adts`, `flac`, `wav`), demuxers (`mp3`, `wav`, `mov`, `aac`, `flac`, `lavfi`) and the `sine` filter used by the tests and the processor are present.

**Verified:**

- The pinned SHA-256 equals both the release's `checksums.sha256` entry and the GitHub asset digest (58,722,972 bytes).
- Run logs report `ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1.tar.xz: OK` and `ffmpeg version n9.1-7-gb19b76de55-20261130`.
- A wrong checksum is rejected (see [section 4](#4-validated-failure-scenarios)).
- The publisher's README states that the last build of each month is kept for two years and only the last 14 daily builds are kept. That is why a month-end build is pinned.

The checksum detects corruption or substitution after the pin was recorded. It does **not** prove who built the binary: the publisher provides no build attestation (the attestations API returns 404 for this digest). See the [technical debt register](#12-technical-debt-register).

### 3.4 Static analysis

| Check | Command | Configuration |
| --- | --- | --- |
| Lint | `uv run --locked ruff check .` | `[tool.ruff.lint]` in `pyproject.toml` (Ruff 0.17.6 from the lockfile) |
| Formatting | `uv run --locked ruff format --check .` | Same |
| Types | `uv run --locked mypy src tests` | `[tool.mypy]` with `strict = true` and `warn_unreachable = true` |

### 3.5 Tests and coverage

```bash
uv run --locked pytest \
  --cov=audio_processor \
  --cov-report=term-missing \
  --cov-report=xml:test-results/coverage.xml \
  --junitxml=test-results/junit.xml \
  --cov-fail-under=90
```

- `pyproject.toml` adds `-ra --strict-markers --strict-config --import-mode=importlib`; branch coverage is on and `fail_under = 90`.
- The full suite runs: unit, contract, security, FFmpeg integration and subprocess tests. The single `mlx` test is skipped on Linux because the MLX extra installs nothing there.
- **Verified** (runs 46861045727 and 46861557099): `419 passed, 1 skipped`, total coverage 100.00% (1,050 statements, 228 branches, none missed).

Test design, markers and isolation guarantees: [Testing strategy](testing-strategy.md).

### 3.6 Package build and installed-wheel smoke test

1. `uv build` produces `dist/danish_audio_processor-0.1.0.tar.gz` and `dist/danish_audio_processor-0.1.0-py3-none-any.whl`.
2. `uv run --isolated --no-project --with ./dist/danish_audio_processor-0.1.0-py3-none-any.whl` installs the wheel into a throw-away environment, outside the project, and runs:
   - `audio-processor --version`, which printed `audio-processor 0.1.0` (verified);
   - `audio-processor validate ../../packages/shared/schemas/examples/transcript.v1.minimal.json --json`, which printed `"status": "valid"` (verified).

This proves that the wheel's metadata, entry point and packaged modules work without the source tree on `sys.path`. The wheel's runtime dependencies are resolved independently of `uv.lock` (see the [technical debt register](#12-technical-debt-register)).

### 3.7 Diagnostic artifacts

| Setting | Value |
| --- | --- |
| Artifact | `python-test-reports`: `test-results/junit.xml` (JUnit XML) and `test-results/coverage.xml` (Cobertura XML) |
| Action | `actions/upload-artifact` pinned by commit SHA (v7.0.2) |
| Condition | `if: ${{ !cancelled() }}`: uploads after test **failures** too, but not when the run is cancelled |
| Retention | 7 days |
| Missing files | `if-no-files-found: warn`: a warning, not a job failure |

The reports exist only if pytest ran. When an earlier step fails (for example linting), the upload step logs `No files were found with the provided path … No artifacts will be uploaded.` (verified in runs 46857069736 and 46858080635). `test-results/`, `dist/` and `.coverage` are git-ignored.

## 4. Validated failure scenarios

PR #11 deliberately exercised the failure paths with temporary commits, all of which were reverted or removed before the squash merge. All evidence is **verified** from run logs, the GitHub API and downloaded artifacts.

| # | Scenario | Commit | Run | Result |
| --- | --- | --- | --- | --- |
| 1 | Incorrect FFmpeg checksum | `ad572a2` (first hex digit changed `b`→`a`) | 46855621303 | Failed at "Install FFmpeg (pinned, checksum-verified)"; later steps skipped; gate failed |
| 2 | Checksum restored | `1363b5e` (revert) | 46856304448 | All jobs passed (Python Quality 28 s) |
| 3 | Ruff lint failure (`assert False`) | `4208775` | 46857069736 | Failed at "Check Python linting" with `PT015` and `B011`; tests skipped; no artifact |
| 4 | Ruff lint failure (missing final newline) | `6828302` (`pytest.fail(...)`) | 46858080635 | Failed at "Check Python linting" with `W292`; tests skipped; no artifact |
| 5 | Intentional pytest failure | `8509d34` | 46860087845 | Lint, format and mypy passed; failed at "Run Python tests": `1 failed, 419 passed, 1 skipped`; build and smoke test skipped |
| 6 | Failed-test artifact preservation | `8509d34` | 46860087845 | `python-test-reports` (ID 15591184972) uploaded; JUnit `tests=421 failures=1 errors=0 skipped=1` containing `Failed: Intentional CI failure injection`; coverage XML valid |
| 7 | PR merge blocking | `6828302`, `8509d34` | 46858080635, 46860087845 | Gate failed with `Required job did not succeed: python-quality (failure)`; PR #11 `mergeStateStatus: BLOCKED` |
| 8 | Recovery | `7a50db2` (injection test removed) | 46861045727 | All six checks passed; `419 passed, 1 skipped`, coverage 100%; artifact ID 15593094932 (`failures=0`); `mergeStateStatus: CLEAN` |
| 9 | Post-merge CI on `main` | `5471cf8` (squash merge of PR #11) | 46861557099 | All six jobs passed; `419 passed, 1 skipped`, coverage 100%; build and smoke test passed; artifact ID 15594125865 |

Log excerpts:

```text
# Run 46855621303: checksum rejection
sha256sum: WARNING: 1 computed checksum did NOT match
/home/runner/work/_temp/ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1.tar.xz: FAILED
##[error]Checksum mismatch for ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1.tar.xz. Refusing to use it.

# Run 46858080635: lint failure
W292 [*] No newline at end of file
 --> tests/test_ci_failure_injection.py:7:52

# Run 46860087845: intentional test failure
FAILED tests/test_ci_failure_injection.py::test_ci_failure_injection - Failed: Intentional CI failure injection
=================== 1 failed, 419 passed, 1 skipped in 8.50s ===================

# CI Quality Gate in runs 46858080635 and 46860087845
##[error]Required job did not succeed: python-quality (failure)
```

**Lesson from scenarios 3 and 4:** a failure-injection test must itself pass every static check. Otherwise CI fails at linting and never reaches the step under test. Two attempts were needed before pytest was exercised.

## 5. Performance optimization

### 5.1 Measured Python Quality job durations

All values are **measured** wall-clock job durations (`completedAt − startedAt`) from the GitHub API.

| Run | Commit | FFmpeg installation | Python Quality | FFmpeg step |
| --- | --- | --- | --- | --- |
| 46842003148 | `979b262` | `apt-get update` + `apt-get install -y ffmpeg` (99 packages) | **13 min 36 s** (816 s) | 785 s |
| 46847774261 | `f1f2e21` | Skip if present, else `apt-get install --no-install-recommends` (87 packages) | **10 min 42 s** (642 s) | 602 s |
| 46854807264 | `2801616` | Pinned static build, SHA-256 verified | **31 s** | 4 s |
| 46861045727 | `7a50db2` | Same (recovery run) | **34 s** | 6 s |
| 46861557099 | `5471cf8` | Same (post-merge `main`, uv cache miss) | **29 s** | 4 s |

Reduction from the original APT run to the recovery run: (816 − 34) / 816 ≈ **95.8%**. Against the first pinned run it is (816 − 31) / 816 ≈ 96.2%.

### 5.2 Root cause

FFmpeg installation accounted for 96% of the original job (785 of 816 s). The 13.4 MB index update took 2 s; the time went into **downloading the package set from the Ubuntu archive mirror**. Individual package downloads stalled for minutes; the longest gaps between consecutive log lines were 421 s (run 46842003148) and 230 s (run 46847774261). Reducing the package count from 99 to 87 with `--no-install-recommends` saved about 3 minutes, but it could not remove the dependency on mirror throughput. The `ubuntu-24.04` image does not include FFmpeg, so the "skip if present" branch never applied.

### 5.3 Decision and security trade-offs

A single ~59 MB static archive from GitHub release storage replaces ~90 Ubuntu packages. It is pinned by release tag, build name and SHA-256, with no fallback.

| Aspect | APT (Ubuntu archive) | Pinned static build (chosen) |
| --- | --- | --- |
| Speed and variance | 10–14 min, dominated by mirror stalls | 4–6 s download, verify and extract |
| Integrity | APT verifies signed repository metadata | SHA-256 pin recorded at review time; mismatch fails closed |
| Provenance and trust | Canonical, distribution-signed packages | Third-party publisher; no signature or build attestation |
| Security updates | Picked up automatically from Ubuntu updates | **Manual**: nothing changes until the pin is updated |
| Reproducibility | Version drifts with the archive (FFmpeg 6.1 at the time) | Byte-identical binary on every run; FFmpeg 9.1 matches local development |
| Availability | Ubuntu mirrors | One GitHub release; month-end builds retained for two years by the publisher's stated policy |

The trade-off accepts third-party publisher trust and manual updates in exchange for speed, determinism and version parity with local development. The FFmpeg binary is only used to transcode synthetic test audio inside the ephemeral runner. The job holds a read-only token and no secrets, which limits the impact of a malicious binary.

### 5.4 Measured results versus estimates

- **Measured:** the durations in 5.1, and a cache miss on `main` that still completed in 29 s.
- **Estimate:** Python Quality should remain around 30–40 s while the test suite stays at its current size and GitHub-hosted runner performance is similar. Test growth, a slower runner image or a GitHub release-download outage would change this. The job is now the longest of the five parallel jobs by about 20 s, so it determines total CI time (about 45 s from job start to the gate result in run 46861045727).
- **Estimate:** caching the Python installation or the FFmpeg archive would save at most a few seconds per run (their steps take 1–6 s), so it is not currently worthwhile.

## 6. Dynamic CI Quality Gate

### Orchestration with `needs`

The `ci-quality-gate` job (check name **CI Quality Gate**) lists all five validation jobs in `needs` and uses `if: ${{ !cancelled() }}`:

- It runs after its dependencies finish, whether they succeeded, failed or were skipped.
- It does not run when the workflow run itself is cancelled.

### Dynamic evaluation with `toJSON(needs)`

The gate passes `${{ toJSON(needs) }}` to its script through the `NEEDS_JSON` environment variable, not by interpolating it into the script. It then evaluates **every** entry with `jq`. Adding a job to `needs` automatically includes it in the gate; no script change is required. Adding `python-quality` in PR #11 required only a `needs` entry; the ruleset was not changed.

### Fail-closed behaviour

The gate exits with failure if any of these is true:

| Condition | Message |
| --- | --- |
| `NEEDS_JSON` is unset, empty or whitespace | `Dependency results are empty.` |
| Not valid JSON, not an object, an empty object, a job entry that is not an object, or a missing or non-string `result` | `Dependency results are malformed or missing a result.` |
| Any job result other than `success` (`failure`, `skipped`, `cancelled`) | `Required job did not succeed: <job> (<result>)` |

**Verified:**

- The PR #2 run on commit `6b4c245` (run 46403130130) failed `markdown-lint` with MD018, and the gate failed with `Required job did not succeed: markdown-lint (failure)`.
- PR #11 runs 46855621303, 46857069736, 46858080635 and 46860087845 failed `python-quality`. Each time, the gate printed all five dependency results and failed with `Required job did not succeed: python-quality (failure)`.
- Successful runs printed `All required jobs succeeded.`
- The empty, malformed, skipped, cancelled, extra-dependency and job-name-injection cases were tested locally against the gate script extracted from the workflow, but have not occurred in GitHub.

## 7. Concurrency and cancellation

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

- **Pull requests:** a new push to a pull request cancels the in-progress run for the same pull request ref (`refs/pull/<n>/merge`).
- **`main`:** push and manual runs are never cancelled, so every `main` commit receives a complete result. Runs for the same `main` ref still queue in the same group.
- Cancellation behaviour is **configured** but has not been observed in a recorded run.

## 8. Permissions

### Workflow token (`GITHUB_TOKEN`)

| Control | Value | Evidence |
| --- | --- | --- |
| Workflow-level `permissions` | `contents: read`; `python-quality` restates the same value; no job grants more | Configured in `ci.yml` |
| Repository default workflow permissions | `read` | Verified (repository Actions settings, 2026-12-02) |
| Workflows can approve pull requests | Disabled | Verified (repository Actions settings, 2026-12-02) |
| Checkout credentials | `persist-credentials: false` in every job | Configured in `ci.yml` |
| Secrets used by CI | None | Configured in `ci.yml` |

### Human identity versus workflow token

| Identity | Capability | Constraint |
| --- | --- | --- |
| Repository owner (human) | Administers the repository and can change settings and rulesets | The `Protect main` ruleset has **no bypass actors**, and the API reports `current_user_can_bypass: never`, so the owner's pushes to `main` are subject to the same rules |
| `GITHUB_TOKEN` in CI | Read repository contents | Cannot push, approve reviews, or access secrets; untrusted pull request code runs with this read-only token |

Because the owner can still edit or disable the ruleset, governance relies on the owner not weakening rules to merge. Rule changes are visible in the ruleset version history.

## 9. Supply chain pinning

### External actions (full commit SHAs)

| Action | Version | Commit SHA | Upstream verification |
| --- | --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` | Lightweight tag resolves to this commit; commit signature verified by GitHub; reachable from upstream `main` |
| `DavidAnson/markdownlint-cli2-action` | v25.1.0 | `3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7` | Annotated, signed tag peels to this commit; the commit itself is unsigned; reachable from upstream `main` |
| `astral-sh/setup-uv` | v10.4.1 | `2a39bcff78b189a5800d31cfcf0205c7a3e8381e` | Pinned by SHA in `ci.yml`; tag-to-SHA mapping not re-verified in this review |
| `actions/upload-artifact` | v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` | Pinned by SHA in `ci.yml`; tag-to-SHA mapping not re-verified in this review |
| `actions/setup-node` | v7.2.0 | `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` | Pinned by SHA in `ci.yml` |
| `hashicorp/setup-terraform` | v4.0.1 | `dfe3c3f87815947d99a8997f908cb6525fc44e9e` | Pinned by SHA in `ci.yml` |

### Tools (pinned version plus integrity control)

| Tool | Version | Artifact | Integrity control |
| --- | --- | --- | --- |
| actionlint | 1.7.12 | `actionlint_1.7.12_linux_amd64.tar.gz` | `sha256sum --check --strict` against a value from the release checksums file |
| Gitleaks | 8.30.1 | `gitleaks_8.30.1_linux_x64.tar.gz` | Same |
| markdownlint-cli2 | 0.24.2 | Bundled in the pinned action | Covered by the action SHA pin |
| uv | 0.11.23 | Downloaded by `setup-uv` | `require-checksums: true` |
| Python | 3.12.13 | python-build-standalone, downloaded by uv | Managed by uv; not independently pinned by hash in `ci.yml` |
| Python packages | `uv.lock` | PyPI | Hashes recorded in `uv.lock`; `--locked` everywhere except the wheel smoke test |
| FFmpeg / FFprobe | 9.1 (`n9.1-7-gb19b76de55`) | `ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1.tar.xz` | `sha256sum --check --strict`; equals the GitHub asset digest |
| npm packages | `package-lock.json` | npm registry | `integrity` hashes in the lockfile; exact versions (`save-exact`) |
| Terraform provider `cloudflare/cloudflare` | 5.29.0 | Terraform registry | `.terraform.lock.hcl` hashes; `-lockfile=readonly` |
| shellcheck, jq, tar, xz | Runner-provided | Preinstalled on `ubuntu-24.04` | Presence checked for shellcheck only; versions not pinned |

**Verified:** run logs show the actionlint, Gitleaks and FFmpeg checksums reported `OK`. The runner provided shellcheck 0.9.0 in run 46406405747.

The actionlint and Gitleaks checksums come from the same release as the binaries. The FFmpeg checksum was recorded at review time and matches the publisher's checksums file and the GitHub asset digest. All of them detect corruption or substitution after the pin was recorded, not a compromised release. Signature and provenance verification is deferred.

The repository setting that would *require* SHA-pinned actions (`sha_pinning_required`) is currently disabled, and all actions are allowed. Pinning is enforced by convention and review, not by a repository setting.

## 10. Secret scanning and push protection

| Layer | Status | Evidence |
| --- | --- | --- |
| Gitleaks in CI, full history (`fetch-depth: 0`) | Active | Verified: checkout logged `fetch-depth: 0`; no leaks found in any recorded run |
| GitHub secret scanning | Enabled | Verified (repository `security_and_analysis`) |
| GitHub push protection | Enabled | Verified that it is enabled. The rejected direct push below shows the `secret_scanning` rule was evaluated and passed. Blocking of an actual secret has **not** been tested |
| Non-provider patterns, validity checks | Disabled | Verified (repository `security_and_analysis`) |

## 11. Branch ruleset, required status checks and merge strategy

Governance uses a repository **ruleset** named `Protect main` (ID 28331946), not classic branch protection. The classic branch protection API reports that `main` is not protected.

| Rule | Setting (verified 2026-12-02) |
| --- | --- |
| Target | `refs/heads/main`; enforcement `active`; no bypass actors |
| Restrict deletions | Enabled |
| Block force pushes (`non_fast_forward`) | Enabled |
| Require a pull request | Enabled; 0 required approvals; stale approvals dismissed on push; conversation resolution required |
| Require status checks | `CI Quality Gate`, bound to the GitHub Actions app (integration ID 15368) |
| Strict policy | `strict_required_status_checks_policy: true`: the branch must be up to date with `main` before merging |

Only the gate is a required check. The individual validation jobs, including Python Quality, are not required directly; see [ADR 0005](adr/0005-ci-quality-gate.md). Binding the check to the GitHub Actions app means a status with the same name from another source cannot satisfy it (**expected** GitHub behaviour).

### Strict branch update policy

With the strict policy, a pull request whose branch is behind `main` cannot merge until it is updated (the repository allows the "Update branch" button) and the gate passes again on the updated code. It is **configured** but has not been exercised in a recorded pull request.

### Ruleset history

| Version | Time (UTC) | Rules |
| --- | --- | --- |
| 1 | 2026-11-29 10:12 | Deletion, non-fast-forward, pull request |
| 2 | 2026-11-30 10:32 | Adds required status check `CI Quality Gate` (strict) |

The ruleset has not changed since version 2 (`updated_at` 2026-11-30 10:32 UTC). PR #1 was merged before the required status check existed; every later pull request ran under version 2.

### Merge strategy

| Setting | Value (verified 2026-12-02) |
| --- | --- |
| Allowed merge methods (repository setting) | **Squash only**: merge commits and rebase merges disabled |
| Squash commit title / message | Pull request title / pull request body |
| Delete head branch on merge | Enabled |
| Auto-merge | Disabled |
| Update branch button | Enabled |

**Verified:** PR #11's nine commits, including the temporary failure-injection commits, were squashed into the single `main` commit `5471cf8` (`ci: integrate Python quality checks and required gate (#11)`). The injection commits are not in `main`'s history.

Because the squash commit title is the pull request title, **pull request titles must follow Conventional Commits** (see [CONTRIBUTING.md](../../CONTRIBUTING.md#conventional-commits)). The ruleset's own `allowed_merge_methods` still lists merge, squash and rebase; the effective method is squash-only because of the repository setting.

## 12. Technical debt register

Recorded in Step 3.8G; **none of these is fixed yet**. Severity reflects impact on CI correctness or security for this single-maintainer repository.

| ID | Item | Status | Severity | Impact | Suggested remediation |
| --- | --- | --- | --- | --- | --- |
| TD-1 | Misleading MLX skip message on Linux: `tests/conftest.py` always reports "MLX Whisper extra not installed on Apple Silicon", including on the Linux runner | Confirmed (runs 46860087845, 46861045727) | Low | Cosmetic; can mislead triage | Report the platform when it is not Apple Silicon, for example "MLX requires macOS on Apple Silicon (running on Linux x86_64)" |
| TD-2 | Manual FFmpeg security updates: the pin never changes on its own | Confirmed by design | Medium | FFmpeg security fixes are not applied until someone updates the pin | Periodic review (for example monthly, aligned with month-end builds), or automation that proposes a pin update in a pull request; follow the [upgrade procedure](../runbooks/ci-troubleshooting.md#11-safe-ffmpeg-upgrade) |
| TD-3 | Third-party binary publisher trust; no build attestation or signature | Confirmed (attestations API 404) | Medium | A compromised publisher release recorded at pin time would be trusted; impact limited by the read-only token, absence of secrets and synthetic inputs | Verify attestations if the publisher adds them; or build FFmpeg in a separate reproducible pipeline; or use a signed distribution package for security-sensitive work |
| TD-4 | FFmpeg release retention and availability: one GitHub release, no mirror or fallback | Confirmed by design | Medium | After about 2028-11-30 (two-year retention), or if the release or publisher repository is removed, the job fails at download and **all merges are blocked** | Update the pin well before expiry; optionally mirror the verified archive to repository-controlled storage (needs approval) |
| TD-5 | Wheel smoke-test dependencies are resolved independently of `uv.lock` (`uv run --isolated --no-project --with <wheel>` resolves Pydantic and Typer from PyPI at run time) | Confirmed (log: `Installed 13 packages`) | Medium | Non-reproducible; a new upstream release can break or mask a smoke-test result unrelated to the change | Export locked requirements (`uv export --locked --no-dev`) and install the wheel with them as constraints |
| TD-6 | Hardcoded wheel filename `danish_audio_processor-0.1.0-py3-none-any.whl` | Confirmed | Low | A version bump fails the smoke test (fails closed, but needs a workflow change) | Resolve the single wheel in `dist/` with a glob and assert exactly one match |
| TD-7 | Python installation is not cached | Confirmed | Low | About 1–2 s per run plus a download dependency on python-build-standalone | Accept; revisit only if the download becomes slow or unreliable |
| TD-8 | Missing reports only warn (`if-no-files-found: warn`) | Confirmed (runs 46857069736, 46858080635) | Low | Correct when tests did not run, but a broken report path after a successful test run would also only warn | Keep `warn`, and add a check after the test step that both XML files exist |
| TD-9 | First `main` run after a lockfile change misses the uv cache (ref-scoped caches); key also includes the runner's system Python version | Confirmed (run 46861557099) | Low | A few seconds per miss | Accept |
| TD-10 | Ruleset `allowed_merge_methods` broader than the repository's squash-only setting | Confirmed | Low | If the repository setting changed, the ruleset would not enforce squash | Restrict the ruleset to squash (settings change; needs approval) |
| TD-11 | Python Quality timeout (15 min) was sized for the APT installation | Confirmed | Low | A hung job holds a runner for up to 15 min instead of failing quickly | Reduce to about 5 min after a period of stable timings |
| TD-12 | Runner-provided tools (`tar`, `xz`, `sha256sum`, `jq`, shellcheck) are not pinned | Confirmed | Low | A runner image update can change behaviour | Accept; CI logs record versions where relevant |

## 13. Known limitations

- **No web, API or end-to-end CI yet:** there is no TypeScript code, so Vitest, Playwright, TypeScript builds and dependency vulnerability scanning are not implemented.
- **Gate scope equals `needs`:** a validation job added to the workflow but not to the gate's `needs` is not enforced.
- **Checksum source:** tool checksums share a trust root with the downloaded release; no signature or provenance verification.
- **Owner can change governance:** the ruleset has no bypass actors, but the repository owner can edit or disable it.
- **Zero required approvals:** suitable for a single maintainer; no second-person review is enforced.
- **Pin maintenance:** action SHAs, tool versions, Python version and the FFmpeg build are updated manually (see TD-2).
- **No real-model test in CI:** the MLX test is skipped on Linux, and real inference is validated manually on Apple Silicon only.

## Evidence summary

| Behaviour | Evidence level | Source |
| --- | --- | --- |
| All jobs pass on a clean change | Verified | PR #1 run 46398919901; PR #11 run 46861045727; `main` run 46861557099 (`5471cf8`) |
| A failing repository validation job fails the gate | Verified | PR #2 run 46403130130 (MD018) |
| A wrong FFmpeg checksum fails closed | Verified | Run 46855621303 |
| Lint failures stop the Python job before tests | Verified | Runs 46857069736 (`PT015`, `B011`) and 46858080635 (`W292`) |
| A test failure fails the Python job and the gate | Verified | Run 46860087845 |
| Test reports are uploaded after a test failure | Verified | Artifact 15591184972 from run 46860087845 |
| No reports exist when tests did not run | Verified | Runs 46857069736 and 46858080635: `No files were found` warning |
| Merging is blocked while the gate fails | Verified | PR #11 `mergeStateStatus: BLOCKED` at `6828302` and `8509d34`; `CLEAN` after recovery at `7a50db2` |
| Direct push to `main` is rejected | Verified | Ruleset evaluation on 2026-11-30: push of `6fe075f` rejected by `pull_request` and `required_status_checks` |
| Squash merge removes temporary commits from `main` | Verified | `5471cf8` is a single commit for PR #11 |
| Out-of-date branches must update before merging | Expected | Strict policy configured; not exercised |
| Push protection blocks a pushed secret | Expected | Enabled; not exercised |
| Gate fails closed on empty or malformed `needs` data | Verified locally only | Gate script extracted from `ci.yml` and run against simulated input |
| PR-only cancellation of superseded runs | Expected | Configured; not observed |

The evidence can be re-inspected with the read-only commands in the [troubleshooting runbook](../runbooks/ci-troubleshooting.md#13-inspect-governance-read-only).

## Deployment and monitoring workflows

These are separate from CI and never run on pull requests. Details are in [ADR 0010](adr/0010-production-release.md) and the [production runbook](../runbooks/production.md).

| Workflow | Trigger | Gate and protection | Credentials |
| --- | --- | --- | --- |
| `Deploy` (`deploy.yml`) | Manual dispatch from `main`; dev automatically after CI on `main` when `DLS_AUTO_DEPLOY_DEV=true` | Requires a successful CI run on `main` for the commit. GitHub environments `dev`, `test` and `prod` accept deployments only from `main`; `prod` requires the owner's approval. Concurrency is one per environment, never cancelled | Per-environment `CLOUDFLARE_API_TOKEN` (Workers Scripts and D1 Edit) and the read-only monitor service token |
| `Monitor` (`monitor.yml`) | Daily at 06:17 UTC; manual | Unprotected environment `monitor`, restricted to `main`, holding only read-only monitor tokens | Monitor service token per environment |

## Deferred improvements

Documented here and intentionally **not implemented** in this step.

| Improvement | Notes |
| --- | --- |
| Technical debt remediation | Items TD-1 to TD-12 in [section 12](#12-technical-debt-register) |
| Dependabot | Version updates for `github-actions` and the Python lockfile so pins do not go stale; Dependabot security updates are currently disabled |
| Release signature and provenance verification | Verify tool signatures or build attestations in addition to checksums |
| Dependency vulnerability scanning | `npm audit` and `pip-audit` jobs added to the gate's `needs` |
| Reusable workflow standardization | Extract shared setup (pinned tool install, checkout) into reusable workflows or composite actions as more workflows appear |
| Require SHA pinning setting | Enable the repository setting that rejects unpinned actions |
| Align ruleset merge methods | Restrict the ruleset's allowed merge methods to squash (TD-10) |
