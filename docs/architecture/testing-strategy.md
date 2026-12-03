# Testing Strategy

How the audio processor is tested, how tests are organized and isolated, and which quality gates CI enforces. TypeScript and Terraform tests are summarized in [section 12](#12-typescript-and-terraform-tests).

> **Status (Milestones 3 and 4, 2026-12-03):** 939 Python tests (100% line and branch coverage; 10 more upload tests for loopback use and the size limit). TypeScript: 49 in `packages/shared`, 61 in `apps/web`, 80 in `apps/api` plus 5 Node configuration checks, 9 for the local scripts. Playwright: 6 end-to-end tests, each on a desktop and a mobile viewport. Terraform: 4 module tests.
>
> **Status (Milestone 1, 2026-12-03):** 895 automated tests with 100% line and branch coverage. Milestone 1 added 135 tests for translation, the OPUS-MT adapter, the resource guard, batch processing and the `translate` and `batch` commands. Locally on macOS arm64 with the `mlx` and `translate` extras, all 895 pass. On Linux CI, 5 skips are expected: the `mlx` test, the 2 `translate` tests and the 2 macOS-only system-probe checks.
>
> **Status (Step 3.9.6E.3A, 2026-12-03):** 760 automated tests with 100% line and branch coverage ([section 2](#2-test-inventory)). Locally on macOS arm64: 759 passed and 1 expected skip (the `mlx` test without the extra); with the extra, 760 passed. The suite, including the benchmark-harness and model-selection tests, passed in CI on pull request #13; on Linux CI, 3 skips are expected: the `mlx` test and the macOS-only memory-pressure and thermal-state checks.
>
> **Status (Step 3.9.4A, local, 2026-12-02):** 661 automated tests; Steps 3.9.2–3.9.4A added 241 benchmark-harness tests.
>
> **Status (Step 3.8, verified 2026-12-02):** 420 automated tests with 100% line and branch coverage. The full suite runs in CI on every pull request to `main` and every push to `main`, on `ubuntu-24.04` with a pinned FFmpeg 9.1: **419 passed, 1 expected skip** (the `mlx` test), coverage 100% (runs 46861045727 and 46861557099). It also runs locally on macOS arm64. The CI gates are in [section 10](#10-ci-quality-gates-implemented-in-step-38); the job itself is described in [CI governance](ci-governance.md#3-python-quality-job).

Related: [CI architecture and repository governance](ci-governance.md), [Transcription engine](transcription-engine.md), [Transcript data contract](transcript-data-contract.md), [Audio processor CLI runbook](../runbooks/audio-processor-cli.md).

## 1. Testing pyramid

```text
                    ┌───────────────────────────────┐
                    │ Manual real-model E2E          │  real MLX inference on a private
                    │ (Steps 3.3B–3.6A, not in CI)   │  Danish sample; never automated
                    ├───────────────────────────────┤
                    │ Platform-specific: mlx (1),    │  Apple Silicon + extras only
                    │ translate (2)                  │
                    ├───────────────────────────────┤
                    │ Integration: ffmpeg (97),      │  real FFmpeg on synthetic audio,
                    │ subprocess (91; 14 also ffmpeg)│  child Python interpreters
                    ├───────────────────────────────┤
                    │ Unit (718), including contract │  pure Python, fakes, no external
                    │ (72) and most security (117)   │  tools; a few seconds
                    └───────────────────────────────┘
```

| Level | What it verifies | External dependencies |
| --- | --- | --- |
| Unit | Logic of each module: timestamps, contract, safe output, backend configuration, model registry and selection, MLX cache-limit handling, CLI argument handling. Fakes replace FFmpeg, MLX (`mlx_whisper` and `mlx.core`) and the Hugging Face hub | None |
| Integration | Real FFmpeg/FFprobe conversions and probes on generated sine tones; the pipeline and CLI end to end with a mocked recognition backend; installed entry points and import isolation in child interpreters; benchmark workers in child processes (timeouts, termination, reports) with synthetic models | FFmpeg (97 tests), subprocess (55 tests: child Python interpreters, and Git in temporary repositories; 14 also FFmpeg) |
| Platform-specific | The real `mlx_whisper` package imports and reports a missing model, without any weights. The benchmark's kernel memory readings match `/usr/bin/memory_pressure`, and `NSProcessInfo.thermalState` is readable | MLX extra on Apple Silicon (1 test); macOS (2 tests, skipped elsewhere) |
| End-to-end with a real model | Actual Danish transcription with the pinned Whisper model through the real CLI | Model weights, private audio. **Manual only** (results in the runbook and engine docs) |

## 2. Test inventory

Counts are actual collected test cases (parametrized cases counted individually). They were collected with a temporary pytest plugin that recorded each test's fixtures, markers and use of fakes or subprocesses.

| File | Tests | Classification |
| --- | --- | --- |
| `test_timestamps.py` | 58 | Unit: validation and normalization rules |
| `test_transcript_contract.py` | 72 | Contract: schema ↔ Python parity, valid and invalid corpora |
| `test_public_transcript.py` | 42 | Unit (41) and integration (1): export, rounding, identifiers, serialization, privacy |
| `test_safe_output.py` | 16 | Unit, security: atomic no-overwrite publication, interruption boundary, publication recording |
| `test_mlx_backend.py` | 64 | Unit (62, fake modules), subprocess (1), mlx (1): model selection, offline resolution, dependency errors |
| `test_model_registry.py` | 13 | Unit, security: preserved pins, production and benchmark-only aliases, pins defined only in the registry, benchmark re-exports, error hierarchy |
| `test_model_selection.py` | 53 | Unit (9 security): model resolution, integrity verification before loading, provenance, MLX cache limit applied and restored (including on errors and interruption), concurrency lock |
| `test_preprocessing_failures.py` | 40 | Unit with a fake `subprocess.run`: FFmpeg failure modes, timeouts, publication |
| `test_preprocessing_integration.py` | 24 | Integration (FFmpeg): all formats, tricky file names, corrupted input |
| `test_transcription.py` | 21 | Unit (12) and integration (9): engine with a mocked backend |
| `test_pipeline.py` | 2 | Integration: end-to-end pipeline function |
| `test_ffmpeg_and_models.py` | 10 | Unit: path redaction, metadata models |
| `test_cli.py` | 14 | CLI: help, version, exit codes; 2 subprocess |
| `test_cli_commands.py` | 11 | CLI: inspect and preprocess; 5 FFmpeg |
| `test_cli_transcribe.py` | 59 | CLI: transcribe (mocked backend), model and cache-limit options, summary fields; 19 FFmpeg, 4 subprocess (CI-like forced-terminal environments) |
| `test_cli_validate.py` | 16 | CLI: validate |
| `test_benchmark_text_metrics.py` | 70 | Unit: Danish normalization, edit distance against an independent oracle, WER/CER, metric labels |
| `test_benchmark_integrity.py` | 24 | Unit, security: trust registry, SHA-256 content verification, missing and tampered models, config checks |
| `test_benchmark_system.py` | 18 | Unit (scripted `sysctl` and `pmset` output), subprocess (1), macOS (2): memory pressure, swap, thermal state, disk, environment |
| `test_benchmark_worker.py` | 20 | Unit and integration (11 FFmpeg): timing, MLX memory, integrity gate, offline guard |
| `test_benchmark_runner.py` | 72 | Unit and integration (22 FFmpeg, 22 subprocess): preflight, supervision, termination, worker evidence, worker and session swap limits, thermal reporting, provenance in reports, report compatibility, reports end to end |
| `test_benchmark_provenance.py` | 21 | Subprocess (Git in isolated temporary repositories), 1 security: clean, dirty and untracked sources, renames, Git unavailable, deterministic fingerprints, privacy |
| `test_benchmark_cli.py` | 20 | CLI: benchmark exit codes, refusals and summaries; 4 FFmpeg, 4 subprocess |
| `test_translation.py` | 13 | Unit: segment translation, skipped non-speech segments, unchanged Danish data, refusals |
| `test_marian_backend.py` | 36 | Unit (34, fake `torch`, `transformers` and `sentencepiece`; 3 security), translate (2, a tiny real Marian model): pinned-file verification, offline loading, device selection, generation limits |
| `test_resources.py` | 15 | Unit (9, scripted probe and fake clock) and subprocess (6): preflight, abort reasons, termination, timeouts, interruption |
| `test_batch.py` | 44 | Subprocess (30, scripted fake worker) and unit: identity, idempotent resume, deduplication, retries, resource stops, quality warnings, processing-profile fingerprints, completed-lesson integrity, private output location, lock |
| `test_batch_worker.py` | 11 | Unit (1 security): stage execution, failure results, offline guard |
| `test_cli_bilingual.py` | 16 | CLI (1 security): translate and batch commands, exit codes, summaries |
| `test_upload.py` | 44 | Unit and integration against a loopback fake API (25 `subprocess`, 5 security, 5 CLI): protocol order, resume, retries and backoff, redirect refusal, profile matching, integrity, reports |
| **Total** | **939** | |

Overlapping classifications (by marker):

| Marker | Tests | Overlaps |
| --- | --- | --- |
| `ffmpeg` | 97 | 28 are also `cli`, 28 also `security`, 14 also `subprocess` |
| `subprocess` | 116 | 14 also `ffmpeg` (benchmark workers on synthetic audio); 24 run Git (21 in temporary repositories); 36 run batch workers or supervised stages; 25 run the uploader against a loopback HTTP server |
| `mlx` | 1 | none |
| `translate` | 2 | none |
| `contract` | 72 | all are fast unit-level tests |
| `cli` | 141 | spans unit and integration; 20 for the benchmark CLI |
| `security` | 150 | 122 fast, 28 need FFmpeg |
| none of `ffmpeg`, `subprocess`, `mlx`, `translate` | 737 | the fast suite |

Counting each test once (FFmpeg first): 737 fast + 97 `ffmpeg` + 102 `subprocess` only + 1 `mlx` + 2 `translate` = 939.

At the start of Step 3.7A there were 411 tests, 52 of them FFmpeg-dependent. Step 3.7A added 4 tests (1 FFmpeg), giving 415 and 53. The final review replaced 1 FFmpeg interruption test with 3 more precise ones and added 3 `safe_output` cases, giving 420 and 55. Step 3.9.2 added 197 benchmark tests (28 FFmpeg), giving 617 and 83. Step 3.9.3A added 21 reliability regression tests (7 FFmpeg), giving 638 and 90. Step 3.9.4A added 23 provenance tests (2 FFmpeg), giving 661 and 92. The benchmark CLI terminal fix, Step 3.9.6E.2 (model registry, model selection and MLX cache limit) and Step 3.9.6E.3A (CI terminal-wrapping regressions) added 99 tests (5 FFmpeg), giving 760 and 97. Milestone 1 added 135 tests (no FFmpeg), giving 895 and 97. Milestone 2 added 34 upload tests (no FFmpeg), giving 929 and 97. Milestones 3 and 4 added 10 upload tests (no FFmpeg), giving 939 and 97.

## 3. Markers and commands

Markers are registered in `pyproject.toml`, and `--strict-markers` rejects unknown ones. `ffmpeg` is applied automatically to any test that uses the synthetic-audio fixtures (`make_audio`, `real_tools`, `audio`), so new FFmpeg tests cannot be misclassified. A plain `pytest` run selects **all** tests: markers only narrow a selection when `-m` is given.

| Marker | Meaning |
| --- | --- |
| `ffmpeg` | Needs FFmpeg/FFprobe (integration) |
| `subprocess` | Starts a separate process: a Python interpreter or Git |
| `mlx` | Needs the MLX extra on Apple Silicon |
| `translate` | Needs the translate extra on Apple Silicon |
| `contract` | Checks the canonical JSON Schema against the Python contract |
| `cli` | Exercises the command-line interface |
| `security` | Regression test for a safety, integrity or privacy guarantee |

Run from `tools/audio-processor/`:

| Purpose | Command |
| --- | --- |
| Complete base suite | `uv run --locked pytest` |
| Fast unit tests (a few seconds) | `uv run --locked pytest -m "not ffmpeg and not subprocess and not mlx and not translate"` |
| Integration and contract tests | `uv run --locked pytest -m "ffmpeg or subprocess or contract"` |
| Security regressions | `uv run --locked pytest -m security` |
| Platform-specific (Apple Silicon) | `uv sync --locked --extra mlx && AUDIO_PROCESSOR_REQUIRE_MLX=1 uv run --locked --extra mlx pytest -m mlx` |
| Translation libraries (Apple Silicon) | `uv sync --locked --extra translate && uv run --locked --extra translate pytest -m translate` |
| Coverage report (terminal and HTML) | `uv run --locked pytest --cov=audio_processor --cov-report=term-missing --cov-report=html:test-results/htmlcov` |
| Linux CI suite (exact CI command) | See [section 10](#10-ci-quality-gates-implemented-in-step-38) |

## 4. Isolation and reproducibility

Safeguards in `tests/conftest.py`:

| Guarantee | Mechanism | Verified by |
| --- | --- | --- |
| No model downloads; real model cache untouched | `HF_HUB_OFFLINE=1`; `HF_HOME` and `HF_HUB_CACHE` point to an empty temporary directory for the session (restored and removed afterwards); the backend also uses `local_files_only=True` | Probe test |
| No network access (in-process) | Python-level IPv4/IPv6 `connect`, `create_connection` and `getaddrinfo` are blocked and recorded. Any attempt, even if the code swallows the error, fails the session | Probe tests: a direct attempt and a swallowed DNS lookup |
| No writes into the repository | Before/after comparison of every repository file's path, size and nanosecond modification time (ignoring caches, `.venv`, `dist`, `test-results`, `.coverage*`). Any created, removed or **modified** file fails the session | Probe tests: a created file, and an existing file modified in place |
| No leaked environment or working-directory changes | Autouse fixture compares `os.environ` and the working directory before and after each test, fails the test and restores the state | Probe tests |
| No silent loss of FFmpeg tests | `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1` makes missing FFmpeg a session error (exit 4) instead of skipped tests (52 at the time of the check, 97 now) | Run with FFmpeg removed from `PATH` |
| No dependence on private data or model weights | Audio is generated in `tmp_path`; transcripts are synthetic; no test reads `data/` or model weights | Code review; repository guard |
| Order independence | Full suite passed in normal order, reversed, three shuffle seeds and file by file, with `RuntimeWarning` treated as an error | Temporary ordering plugin (not committed) |
| Determinism | Fixed seeds for property-style tests; no `sleep`; no timing-sensitive assertions (only `processing_seconds > 0`) | Code review |

**Enforcement boundary.** The network guard covers Python code running in the test process. It does **not** cover:

- **FFmpeg/FFprobe subprocesses.** They receive only local `file:` URLs, so they have no network inputs, but this is not enforced.
- **Child Python interpreters.** Three tests run `--version`, `-m audio_processor` and an import check; they do no I/O.
- **Native libraries that open sockets directly.**

Full network isolation would require an OS-level sandbox or a network-less container, which is not used. In CI, the runner has network access for setup steps; the tests themselves do not use it.

The **repository write guard** has its own limits:

- **Repository tree only:** it does not see writes elsewhere, such as the home directory or system temporary directories. Tests write only to pytest's `tmp_path`, and the Hugging Face cache is redirected to a session temporary directory.
- **Metadata only:** it compares size and modification time and never reads file contents, so private files in `data/` are never opened. A write that restores both the original size and the modification time (for example with `os.utime`) would not be detected.
- **End of session:** it reports at the end of the session, not per test.

## 5. Unit, integration and end-to-end boundaries

- **Unit tests** use fakes deliberately:
  - a fake `subprocess.run` for FFmpeg failure modes that cannot be produced on demand (timeouts, odd exit codes, malformed JSON);
  - fake `mlx_whisper`, `numpy` and `huggingface_hub` modules, so MLX behaviour is testable on Linux without weights;
  - a fake `mlx.core` (`FakeMlxCore` in `tests/mlx_support.py`) that records cache-limit calls and can fail on demand, and a synthetic model registry with small hash-pinned snapshots, so verification, cache-limit restoration and the concurrency lock are tested without MLX or real weights. Shared fixtures are in `tests/conftest.py`;
  - a fake recognition backend for the engine and CLI.
- **Each fake is complemented by a real integration test** where one is possible:
  - FFmpeg: 97 tests with the real executables;
  - the real `mlx_whisper` import (1 test);
  - the real file system for hard links, symlinks and Unicode names.
- **What no automated test covers:** real MLX inference and the real MLX cache limit. The recognition backend's output parsing is tested with recorded-shape fake results. Real inference was validated manually (Steps 3.3B–3.6A: byte-identical output across runs) and by the Step 3.9.6E.4 production smoke test, which also checked the cache limit with real MLX ([benchmark evaluation, section 11](whisper-benchmark-evaluation.md#11-production-smoke-test-step-396e4)).
- **CLI output in CI-like terminals:** Typer forces a terminal when `GITHUB_ACTIONS`, `FORCE_COLOR` or `PY_COLORS` is set, and Rich then wraps at 80 columns and ignores `COLUMNS`. CLI tests therefore compare rendered words, not raw lines, and `test_cli_transcribe.py` includes regressions that run the CLI under those environments (Step 3.9.6E.3A).

## 6. Regression protection and mutation testing

Critical guarantees and the tests that protect them:

| Guarantee | Protected by |
| --- | --- |
| Atomic no-overwrite publication, concurrent conflicts, unsupported file systems | `test_safe_output.py`, `test_preprocessing_failures.py`, `test_preprocessing_integration.py`, `test_cli_transcribe.py` |
| Temporary-file cleanup, including interruption before and after publication | `test_safe_output.py`, `test_cli_transcribe.py`, `test_transcription.py` |
| Repository-ID shadowing (M1), explicit revisions, offline resolution | `test_mlx_backend.py` |
| Invalid timestamps rejected; fail-closed export | `test_timestamps.py`, `test_public_transcript.py`, `test_cli_transcribe.py` |
| Schema ↔ Python contract consistency | `test_transcript_contract.py` |
| Private data exclusion, path redaction | `test_public_transcript.py`, `test_ffmpeg_and_models.py`, `test_preprocessing_failures.py`, `test_cli_transcribe.py` |
| Machine-readable output and exit codes | `test_cli_transcribe.py`, `test_cli_validate.py`, `test_cli.py` |

**Interruption at the publication boundary.** Before the hard link is created, an interruption leaves no destination and no temporary file. After the link, the destination is complete (it was written, flushed and validated before linking); only the temporary link is removed. Both cases are tested.

The CLI (exit code 130) claims a published output **only** when this run recorded its own publication: `write_new_file` calls `on_published` immediately after the link exists. A destination that merely exists is never claimed, because another process may have created it. That case, and an interruption between linking and recording, are reported as "did not confirm publication". The final review found and fixed this defect; the regression test simulates another process creating the destination.

**Mutation testing (Step 3.7A).** A temporary harness, not committed, copied the code to a scratch directory and applied one defect at a time. The working tree was verified unchanged afterwards. Results:

| Mutation | Result | Failing tests |
| --- | --- | --- |
| Publish with `os.replace` (overwrites) | Detected | 16 |
| Remove the early "destination exists" check | Detected | 2 |
| Skip temporary-file cleanup | Detected | 12 |
| Bypass timestamp validation (always produce normalized output) | Detected | 12 |
| Export raw instead of normalized segments | Detected | 17 |
| Let a local directory override a repository ID | Detected | 2 |
| Allow model downloads (`local_files_only=False`) | Detected | 3 |
| Accept unknown public transcript fields | Detected | 11 |
| Skip relational contract invariants | Detected | 12 |
| Accept a newer minor schema version | Detected | 2 |
| Accept `NaN` in transcript JSON | Detected | 5 |
| Truncate instead of round milliseconds | Detected | 44 |
| `transcribe` exits 0 on a processing failure | Detected | 12 |
| `validate` exits 0 on an invalid transcript | Detected | 10 |
| Disable path redaction | Detected | 3 |
| Run FFmpeg with `shell=True` | Detected | 41 |

16 of 16 mutations were detected. The first `shell=True` attempt mutated a comment instead of the argument (a harness error), and was re-run correctly.

In the final review, a 17th mutation reintroduced the defective "destination exists, so it was published" logic in the CLI. It was detected by 2 tests.

## 7. Coverage policy

- **Thresholds:** branch coverage is on (`[tool.coverage.run] branch = true`), and `fail_under = 90` stays the minimum. Current coverage is 100% (2,511 statements, 514 branches, Step 3.9.4A).
- **Exclusions:** there are four `# pragma: no cover` lines, all justified:
  - the `PackageNotFoundError` fallback, which is only reachable when running from an uninstalled tree;
  - the unreachable `else` branch of the exhaustive backend enum;
  - the benchmark worker's `if __name__ == "__main__":` line, which only runs in a child process (tested there);
  - the macOS-only Objective-C call that reads `NSProcessInfo.thermalState`; it is exercised by a macOS-only test, and the code around it (platform check, error handling, value validation) is tested everywhere with an injected reader.

  The `if TYPE_CHECKING:` exclusion pattern currently matches nothing.
- **Is 100% meaningful?** Mutation testing shows the critical lines are asserted, not just executed. Coverage is not a goal in itself: tests were added only for real gaps, and the threshold is not raised to 100%, so legitimate refactoring is not blocked.
- **Limits of coverage:** it cannot show the quality of real recognition, or behaviour on Linux, other FFmpeg versions or other file systems.

## 8. Linux CI environment (implemented)

Section 8 was a static assessment before Step 3.8. It is now replaced by the implemented configuration and the observed results.

| Requirement | Implementation | Evidence |
| --- | --- | --- |
| Runner | `ubuntu-24.04` (x86_64) | Verified |
| Python | 3.12.13, installed by uv, matching `.python-version` | Verified (asserted in the job) |
| uv | `astral-sh/setup-uv` pinned by commit SHA, uv 0.11.23, download cache keyed on `uv.lock` | Verified |
| FFmpeg/FFprobe | Pinned static build `ffmpeg-n9.1-7-gb19b76de55-linux64-lgpl-9.1`, SHA-256 verified before extraction. Replaced the planned `apt-get install ffmpeg` (FFmpeg 6.1), which took 10–14 minutes ([CI governance, section 5](ci-governance.md#5-performance-optimization)) | Verified |
| Environment | `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1`, `PYTHONUTF8=1`; `AUDIO_PROCESSOR_REQUIRE_MLX` not set | Verified |
| MLX | Not installed; the `mlx` test is skipped (1 expected skip) | Verified |
| Timeouts | Job `timeout-minutes: 15`, FFmpeg install step 5 min; tests have per-subprocess timeouts (≤ 60 s) | Configured |
| Artifacts | `python-test-reports` (`test-results/junit.xml`, `test-results/coverage.xml`), 7-day retention, uploaded even when tests fail | Verified (artifacts 15591184972 and 15593094932) |
| Caching | uv's download cache only; `.venv` is never cached | Verified |

Residual risks from the static assessment, now resolved by CI execution:

- **FFmpeg version differences:** CI uses the same FFmpeg major version (9.1) as local development, and the job checks every required encoder, muxer, demuxer and filter before tests run. All 55 FFmpeg tests pass.
- **Linux file-system behaviour:** hard-link, symlink and Unicode file name tests pass on the runner's file system.
- **Tests need the full repository:** still true. Tests read the shared schema from `packages/shared`, so CI runs them from the checkout, not from the sdist.

## 9. CI execution rehearsal and commands

Rehearsed locally in the base environment (no MLX) on macOS arm64, with `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 PYTHONUTF8=1`, from `tools/audio-processor/`:

| Step | Command | Exit | Duration |
| --- | --- | --- | --- |
| Sync | `uv sync --locked` | 0 | 0.03 s (warm cache) |
| Lock check | `uv lock --check` | 0 | 0.02 s |
| Lint | `uv run --locked ruff check .` | 0 | 0.06 s |
| Format | `uv run --locked ruff format --check .` | 0 | 0.03 s |
| Types | `uv run --locked mypy src tests` | 0 | 0.22 s (warm mypy cache) |
| Tests | `uv run --locked pytest --cov=audio_processor --cov-report=term-missing --cov-report=xml:test-results/coverage.xml --junitxml=test-results/junit.xml --cov-fail-under=90` | 0 | 6.63 s (415 tests: 414 passed, 1 skipped) |
| Build | `uv build` | 0 | 0.41 s |
| Wheel smoke | `uv run --isolated --no-project --with ./dist/danish_audio_processor-0.1.0-py3-none-any.whl audio-processor --version` | 0 | 0.68 s |
| Wheel smoke | `… audio-processor validate ../../packages/shared/schemas/examples/transcript.v1.minimal.json --json` | 0 | 0.24 s |

The only skip is `test_real_mlx_whisper_imports_and_missing_model_is_reported` (MLX extra not installed), which is expected and intended. These figures are from the Step 3.7A rehearsal (415 tests). After the final review, the same test command runs 420 tests (419 passed, 1 skipped) in about 6.2 s. Durations are local warm-cache measurements.

**Measured in CI (Step 3.8):** the test step reports 419 passed, 1 skipped in 6.2–8.4 s. The whole Python Quality job, including uv, Python, FFmpeg setup, build and smoke test, takes 29–34 s (runs 46861045727 and 46861557099).

**Artifacts:** `test-results/junit.xml` (JUnit XML, 415 tests) and `test-results/coverage.xml` (Cobertura, line rate 1.0, branch rate 1.0). `test-results/`, `dist/` and `.coverage` are ignored by the root `.gitignore`.

## 10. CI quality gates (implemented in Step 3.8)

The `python-quality` job in the `CI` workflow runs these gates in order, and the `CI Quality Gate` job lists it in `needs`. The gate evaluates `needs` dynamically, so no ruleset change was required ([ADR 0005](adr/0005-ci-quality-gate.md)). The first failing step stops the job.

| Gate | Command | Blocks merge |
| --- | --- | --- |
| Dependency lock | `uv lock --check`, `uv sync --locked`, `uv pip check` | Yes |
| Lint and format | `ruff check .`, `ruff format --check .` | Yes |
| Strict typing | `mypy src tests` | Yes |
| Tests, FFmpeg required | `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 pytest --cov=audio_processor --cov-report=term-missing --cov-report=xml:test-results/coverage.xml --junitxml=test-results/junit.xml --cov-fail-under=90` | Yes |
| Package | `uv build`, then `audio-processor --version` and `audio-processor validate` on the example transcript from the installed wheel | Yes |
| Reports | Upload `test-results/junit.xml` and `test-results/coverage.xml` as `python-test-reports` | No (diagnostic) |

All commands run with `uv run --locked` from `tools/audio-processor/`.

**Failure paths verified in PR #11** ([CI governance, section 4](ci-governance.md#4-validated-failure-scenarios)):

- A lint violation stopped the job at "Check Python linting" before any test ran.
- An intentional `pytest.fail()` failed "Run Python tests" (`1 failed, 419 passed, 1 skipped`), skipped build and smoke test, and still uploaded the JUnit report containing the failure.
- In both cases `CI Quality Gate` failed and the pull request was `BLOCKED`.

The MLX test and real-model end-to-end runs remain local, opt-in checks on Apple Silicon.

## 11. Known limitations

- **Linux x86_64 only in CI:** CI runs on `ubuntu-24.04` x86_64; Linux aarch64 is not tested. Local runs cover macOS arm64.
- **MLX skip message:** on Linux the `mlx` test is skipped with "MLX Whisper extra not installed on Apple Silicon", which misstates the reason (TD-1 in [CI governance](ci-governance.md#12-technical-debt-register)).
- **Partial network guard:** it covers in-process Python only (section 4).
- **No automated real-model test:** real inference quality, performance and memory behaviour are validated manually only, with the benchmark harness and smoke tests ([Whisper benchmark evaluation](whisper-benchmark-evaluation.md)).
- **Mutation testing not repeatable:** it was a one-off controlled exercise, not a permanent framework.
- **Implementation coupling:**
  - some tests patch `audio_processor.safe_output.os.link`, because the hard link is the mechanism under test;
  - one regression test inspects a private attribute (`_model_dir`) to show which directory was resolved;
  - the fake subprocess dispatches on the executable name.

## 12. TypeScript and Terraform tests

| Suite | Runner | Tests | What it covers |
| --- | --- | --- | --- |
| `packages/shared` | Vitest (Node) | 46 | Transcript validator: differential tests against Ajv with the canonical JSON Schema on valid and invalid corpora, relational invariants, untranslated segments; lesson and transcript identity against vectors produced by the Python processor |
| `apps/api` | Vitest in `workerd` (`@cloudflare/vitest-plugin`) with emulated D1 and R2, migrations applied per test file; plus Node checks of `wrangler.jsonc` | 80 + 5 | Access JWT verification (forged, expired, wrong audience or issuer, unknown key, unauthorised roles), CSRF header, ingestion protocol and idempotency, integrity and quota failures, Range and conditional requests, library, deletion safeguards, progress and vocabulary ordering |
| `apps/web` | Vitest with jsdom, fake IndexedDB and an in-memory Cache Storage | 61 | Timeline mapping (zero-duration words, gaps, overlaps), player controller (clock, seek, speed, repeat), sync (offline queue, last-write-wins, tombstones), verified downloads and per-user isolation, UI flows (highlighting, click to seek, repeat, speed preference, saving and editing vocabulary, session expiry, offline fallback) |
| `apps/web/e2e` | Playwright (Chromium, desktop and Pixel 7 viewports) against `npm start` | 6 × 2 | Ingestion-to-playback with synthetic lessons, word highlighting, seeking, speed persistence, sentence repeat, vocabulary sync, download then offline playback and seeking, progress sync on reconnect, CSRF rejection |
| `scripts/local` | `node --test` | 9 | Synthetic lessons are valid transcripts with the intended edge cases; seeding is idempotent and refuses non-loopback URLs |
| `infrastructure/terraform/modules/environment` | `terraform test` with `mock_provider` | 4 | Environment-scoped naming and plan-time attributes; rejection of empty owner emails, invalid hostnames and unknown environment names |

JWTs in the API tests are signed with a locally generated RSA key served from a mocked JWKS endpoint; no request leaves the runtime. Commands: `npm test` (both TypeScript suites), `npm run typecheck`, `npx biome ci .`, and the Terraform commands in the [Terraform README](../../infrastructure/terraform/README.md#validation-no-credentials-needed).

Limitations: the API is tested in the local `workerd` emulation, not against deployed Cloudflare resources; the Terraform tests use a mocked provider, so attribute acceptance by the live Cloudflare API is unverified until the first `plan`; the Python uploader is tested against a fake of the API, not the Worker itself.
