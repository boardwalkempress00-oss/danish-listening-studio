# Whisper Benchmark Runbook

How to run the local Whisper benchmark harness (Step 3.9.2) safely and how to read its reports. The harness compares pinned, hash-verified MLX Whisper models on your own Danish audio, entirely offline, and writes a structured JSON report.

> **Status:** the harness is implemented and tested (241 automated tests; synthetic models, fake backends and temporary Git repositories). Step 3.9.3A hardened evidence reporting, swap monitoring and thermal reporting (schema version 2); Step 3.9.4A added source provenance (schema version 3). The Whisper Small baseline is complete for the 59.5 s excerpt and the full 396.8 s episode; the episode's first attempt was stopped by the swap safeguard and the retry after a restart succeeded ([section 13](#13-controlled-retry-of-the-full-episode-dataset-m)). Steps 3.9.4–3.9.6 then compared all four models on three recordings and measured the MLX cache limit; the results, accuracy, report index and production decision are in the [Whisper benchmark evaluation](../architecture/whisper-benchmark-evaluation.md) and [ADR 0006](../architecture/adr/0006-whisper-model-selection-bounded-mlx-cache.md).

Related documentation: [Whisper benchmark evaluation](../architecture/whisper-benchmark-evaluation.md), [Transcription engine](../architecture/transcription-engine.md), [audio-processor CLI runbook](audio-processor-cli.md), [Testing strategy](../architecture/testing-strategy.md).

## 1. Safety rules

| Rule | How it is enforced |
| --- | --- |
| No downloads | Models load only from the local Hugging Face cache. Workers run with `HF_HUB_OFFLINE=1` (and the other offline variables) and a network guard. Any internet connection or DNS lookup fails the model (`network_access_attempt`) |
| Trusted models only | A model must be listed in the trust registry with an immutable 40-character commit and SHA-256 hashes ([section 3](#3-trusted-models)). Anything else is refused before any work (exit code 2) |
| Integrity, fail closed | The worker hashes `config.json` and the weights before loading. Any size or hash mismatch, a missing file, an unexpected second weights file or invalid config metadata stops that model |
| Sequential only | One model and one worker process at a time. An exclusive lock (`.benchmark.lock`) refuses a second benchmark on the same output directory |
| Disk | At least 20 GiB free on the output and model-cache file systems, checked before the benchmark and before each model. The minimum cannot be lowered |
| Memory | Kernel memory pressure and swap are sampled every second while a worker runs, and checked before every worker. Swap growth is limited per worker **and** cumulatively for the whole session ([section 6](#6-memory-monitoring-on-macos)) |
| Thermal | Thermal state is recorded before, during and after the session; unreadable values are reported as unavailable, never assumed normal. It does not abort ([section 6](#6-memory-monitoring-on-macos)) |
| Timeout | Each worker has a timeout (default: one real-time pass per run plus 5 minutes, at least 10 minutes) |
| Termination | Each worker runs in its own process group: `SIGTERM`, then `SIGKILL` after the grace period (default 30 s). Its temporary directory is always removed |
| Explicit reasons | Every stop is recorded in the report with a reason ([section 5](#5-report)). The report is still written when you press Ctrl-C |
| Evidence | A stopped worker keeps the evidence it already wrote (verified model, finished runs). Without evidence, integrity and offline execution are reported as `unknown`, never as verified |
| Private output | Inside the repository, the output directory must be ignored by Git. Use `data/benchmarks/` |
| Isolation | The harness never changes production code paths or settings. The MLX cache-limit experiment applies only inside a benchmark worker |

The harness uses no paid APIs or cloud resources.

## 2. Preparation

Run all commands from `tools/audio-processor/`. The harness needs Apple Silicon, the `mlx` extra and FFmpeg:

```bash
uv sync --locked --extra mlx
```

The default `uv sync --locked` removes the `mlx` extra again.

**Before a run:** connect the power adapter, close memory-heavy applications, and keep at least 20 GiB free disk. The report records the power source.

## 3. Trusted models

All models are float16 MLX conversions of multilingual Whisper models. Hashes were recorded on 2026-12-02 from the pinned commits. Weights use the Hugging Face LFS SHA-256; each `config.json` hash was taken from the file at the pinned commit and cross-checked against its Git blob ID.

| Alias | Repository | Revision | Weights file | Size |
| --- | --- | --- | --- | --- |
| `small` | `mlx-community/whisper-small-mlx` | `45f3915923c7a79a5a5b5a7d909d39aeb0e5630e` | `weights.npz` | 0.48 GB |
| `medium` | `mlx-community/whisper-medium-mlx` | `7fc08c4eac4c316526498f147dfdee6f6303f975` | `weights.npz` | 1.52 GB |
| `large-v3-turbo` | `mlx-community/whisper-large-v3-turbo` | `a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb` | `weights.safetensors` | 1.61 GB |
| `large-v3` | `mlx-community/whisper-large-v3-mlx` | `49e6aa286ad60c14352c404340ded53710378a11` | `weights.npz` | 3.08 GB |

`medium` is the production default and `small` the explicit fallback; `large-v3-turbo` and `large-v3` are for benchmarking only ([ADR 0006](../architecture/adr/0006-whisper-model-selection-bounded-mlx-cache.md)). The full hashes are in the shared registry `src/audio_processor/model_registry.py`, re-exported by `benchmark/integrity.py`.

**Downloading is your decision.** The harness never downloads anything. To add a model, download exactly the pinned files yourself. This is the only step that uses the network, and the four models together need about 6.7 GB:

```bash
uv run --extra mlx hf download mlx-community/whisper-medium-mlx \
  --revision 7fc08c4eac4c316526498f147dfdee6f6303f975 config.json weights.npz
```

For `large-v3-turbo`, request `weights.safetensors` instead of `weights.npz`. Do not download both weight files: MLX Whisper prefers `weights.safetensors`, so the harness rejects a snapshot that contains an unexpected second weights file.

## 4. Commands

```bash
# Trusted models and whether a snapshot is cached (not verified)
uv run python -m audio_processor.benchmark models

# Hash-verify one cached model
uv run python -m audio_processor.benchmark verify --model small

# Benchmark models one after another
uv run python -m audio_processor.benchmark run \
  --audio ../../data/audio/sample.m4a \
  --model small --model large-v3-turbo \
  --output-dir ../../data/benchmarks
```

| `run` option | Default | Meaning |
| --- | --- | --- |
| `--audio` | required | One audio file (MP3, WAV, M4A, AAC, FLAC) |
| `--model` | required, repeatable | Alias or `owner/name@revision` from the trust registry |
| `--output-dir` | required | Private output directory; must be ignored by Git inside the repository |
| `--reference` | none | Human-verified reference transcript (`.txt`), see [section 7](#7-accuracy-wer-and-cer) |
| `--reference-human-verified` | off | Your declaration that the reference was transcribed or checked by a person; required with `--reference` |
| `--cold-runs` | 3 | Worker processes per model; each starts a fresh interpreter (process-cold run) |
| `--warm-runs` | 3 | Further runs in the same process after the cold run (model already loaded) |
| `--timeout` | from duration | Seconds per worker process |
| `--grace` | 30 | Seconds between `SIGTERM` and `SIGKILL` |
| `--min-free-disk-gib` | 20 | Minimum free disk; cannot be lower than 20 |
| `--max-swap-growth-gib` | 1.5 | Abort when swap grows by more than this during a worker |
| `--mlx-cache-limit-mib` | none | Experiment: MLX buffer-cache limit inside the worker only ([section 9](#9-mlx-cache-limit-experiment-m4)) |
| `--hf-cache` | Hugging Face default | Hub cache directory (`HF_HUB_CACHE`, else `HF_HOME/hub`, else `~/.cache/huggingface/hub`) |

| Exit code | Meaning |
| --- | --- |
| 0 | Every model completed |
| 1 | A model failed, the benchmark was aborted, or the audio could not be read |
| 2 | Invalid arguments or a refused preflight: unsafe output directory, untrusted model, invalid or undeclared reference, another benchmark running |
| 130 | Interrupted (Ctrl-C); the report is still written |

The console summary shows outcomes, real-time factors, MLX peak memory and WER. It never shows transcript text or local paths.

**Disk and termination:** the harness never deletes model files, reports or hypotheses. A worker that is stopped loses only its own temporary directory.

## 5. Report

Each run writes `benchmark-<UTC time>-<id>.json` (schema version 3) to the output directory, and the transcripts it produced to `hypotheses/<benchmark id>/` (one `.txt` per distinct output). Both are private and ignored by Git.

**Every metric is labelled.** A metric has a `value`, a `unit`, a `status` (`measured`, `estimated` or `unavailable`) and a `note` that explains estimates and missing values. Unavailable metrics have no value and are never shown as zero.

| Metric | Status | Definition |
| --- | --- | --- |
| Total time, real-time factor | measured | Wall time of one `transcribe_audio` call; RTF = total ÷ processed audio duration |
| Preprocessing | measured | FFmpeg conversion to 16 kHz mono WAV, including temporary-directory set-up |
| Inference | measured | Backend transcription. In the cold run it includes model loading |
| Post-processing | measured | Temporary-file removal and timestamp validation and normalization |
| Model loading | **estimated** | Cold inference minus median warm inference in the same process. MLX Whisper loads the model lazily inside the first transcription, so it cannot be timed separately without changing production code |
| Integrity check | measured | SHA-256 of `config.json` and weights |
| Peak RSS | measured | Process lifetime peak up to the end of each run (cannot be reset between runs); excludes FFmpeg child processes and most MLX Metal buffers |
| MLX active, peak and cache memory | measured | `mx.get_active_memory`, `mx.get_peak_memory` (reset before each run) and `mx.get_cache_memory`, after each run |
| Model storage | measured | Bytes of the verified `config.json` and weights |
| System memory | measured | Per worker: samples, highest kernel pressure level, lowest free percentage, largest swap growth, warnings |
| Timestamp statistics | measured | Raw and normalized validation status, issue counts by code, normalization actions |
| Alignment accuracy | **unavailable** | No verified timing reference: only **structural** timestamp validity is reported, not whether a word was spoken at that time |
| WER, CER | measured or unavailable | Only against a declared human-verified reference ([section 7](#7-accuracy-wer-and-cer)) |
| Output consistency | measured | SHA-256 of each run's text and of its word timings; the number of distinct outputs per model |

**Reproducibility fields:** harness version; hardware model, chip, memory, macOS version and build, power source; Python, FFmpeg and package versions (mlx-whisper, MLX, NumPy and others); model repository, revision, precision and verified file hashes; decoding options; run counts, timeouts and limits; audio name, SHA-256, format and duration; and reference availability with its hash and normalization version.

**Outcomes and abort reasons.** Models end as `completed`, `failed`, `aborted` or `skipped`, each with an explicit reason:

| Reason | Effect |
| --- | --- |
| `model_not_available`, `integrity_failure`, `network_access_attempt`, `worker_failed`, `timeout` | That model stops; the next model still runs |
| `disk_space`, `memory_pressure`, `swap_growth`, `memory_monitoring_unavailable`, `interrupted` | The whole benchmark stops; remaining models are `skipped` (`earlier_abort` or `interrupted`) |

**Worker evidence (version 2).** Each worker writes progress atomically: right after it verifies the model, and after every finished run (outside the timed region). Each process in the report therefore states what is actually known:

| Field | Values | Meaning |
| --- | --- | --- |
| `worker_evidence` | `complete`, `partial`, `none` | The worker wrote its final result; or it was stopped (or exited) after writing progress; or it left nothing |
| `integrity` | `verified`, `failed`, `not_verified`, `unknown` | `verified` only with a verification result from the worker. `not_verified`: the worker reported that it could not verify (for example a missing model). `unknown`: no evidence |
| `network_verification` | `no_attempts`, `attempts_detected`, `unknown` | `no_attempts` only when the worker **finished** with its network guard installed. A partial or missing result is `unknown`, even when `network_attempts` is empty |

| Worker | `outcome` / `abort_reason` | Evidence |
| --- | --- | --- |
| Completed | `completed` / none | `complete` |
| Failed (reported its own error) | `failed` / `integrity_failure`, `model_not_available`, `network_access_attempt` or `worker_failed` | `complete` |
| Exited without finishing | `failed` / `worker_failed` | `partial` or `none` |
| Timed out | `aborted` / `timeout` | `partial` or `none` |
| Stopped for resources | `aborted` / `memory_pressure`, `swap_growth` or `memory_monitoring_unavailable` | `partial` or `none` |
| Interrupted (Ctrl-C) | `aborted` / `interrupted` | `partial` or `none` |

Runs that finished before a worker was stopped are kept in the report, their transcripts saved, and they count in the model summary; the process is still marked `aborted`. At model level, `integrity` is `failed` if any worker failed verification, `verified` if any worker verified, `unknown` if workers ran without evidence, and `not_checked` if none ran; `network_verification` is `no_attempts` only if every worker verified it.

**Session resources (version 2).** The report's `session` section records system-wide swap (baseline, maximum, largest growth, final value and limit), the thermal state before and after the session with `pmset` warning levels, the highest thermal state seen and any thermal warnings. Each process also has a `thermal` summary and its largest session-wide swap growth.

**Compatibility.** Version 2 only adds fields. Version 1 reports still validate: the new fields read as `unknown` (evidence, integrity, network) or are absent (`session`, `thermal`). Version 1 reported swap growth as `memory_pressure`, and an aborted worker as integrity `not_checked` with an empty `network_attempts` list; read those as unknown. Existing reports are never rewritten.

**Source provenance (version 3).** The report's `provenance` section records which code produced it. It is collected once, before the first worker starts:

| Field | Meaning |
| --- | --- |
| `harness_version`, `report_schema_version` | Package version and report schema version |
| `source_fingerprint`, `fingerprint_files` | SHA-256 over every `*.py` file of the `audio_processor` package (the harness **and** the production transcription code it runs), by package-relative path and content in sorted order. Deterministic, independent of the install location, and changed by any edit, added or removed file, committed or not |
| `git` | `available`, or `unavailable` with a reason: no Git, not inside a work tree (for example an installed wheel), an installed copy inside an ignored directory, no commit, or a failed `git status` |
| `commit` | The checked-out commit SHA, or `null` when Git is unavailable |
| `working_tree`, `working_tree_changes` | `clean` or `dirty` for the whole repository, and the number of changed entries (files Git ignores, such as benchmark outputs, do not count) |
| `package_source`, `package_changes` | `clean` or `dirty` for the `audio_processor` package alone, with each changed file's package-relative path and status (`modified`, `added`, `deleted`, `renamed`, `untracked`, …) |
| `clean_commit` | `true` only when the commit is known **and** the whole working tree is clean: the result can be reproduced from `commit` alone |

A result with `clean_commit: false` came from uncommitted code: use `source_fingerprint` and `package_changes` to identify it, and **commit before benchmarking** when results will be compared or published. The console summary marks such runs as "not reproducible from the commit alone". Git is called with fixed arguments, a 10 s timeout, no optional locks and no inherited `GIT_*` variables. Only `rev-parse`, `check-ignore` and `status` are used, so remote URLs, author names, e-mail addresses and absolute paths never enter the report. Version 1 and 2 reports have no `provenance` (`null`).

**Not in the report:** transcript text, reference text, local paths and user names. Worker error messages are reduced to the exception type when they could contain paths.

## 6. Memory monitoring on macOS

The harness reads the kernel's own signals instead of relying on free percentage alone:

| Signal | Source | Use |
| --- | --- | --- |
| Pressure level | `sysctl kern.memorystatus_vm_pressure_level` (1 normal, 2 warning, 4 critical) | **Critical aborts.** Warning is recorded |
| Free percentage | `sysctl kern.memorystatus_level` | Warning below 15% (never an abort by itself) |
| Swap | `sysctl vm.swapusage` | **Aborts** (`swap_growth`) when swap grows by more than 1.5 GiB since the worker started, **or** by more than 1.5 GiB since the benchmark session started |

The session baseline is taken once, before the first worker, and is never reset, so growth that builds up over several workers is caught even when each worker stays under the limit. The session limit is also checked before each worker starts. The same 1.5 GiB applies at both levels.

**Swap is system-wide.** macOS may page out other applications (browsers, editors) to make room, so swap growth cannot be attributed to the benchmark process alone, and it is reported that way. Swap also shrinks slowly: after a heavy run it can stay high for a long time.

Memory monitoring is required. If pressure or swap cannot be read at preflight, or for three consecutive samples while a worker runs, the benchmark aborts with `memory_monitoring_unavailable`.

**Validated on the real platform (Apple M3, macOS build 24G517):** the levels and swap values were read directly. `kern.memorystatus_level` matched the "free percentage" of `/usr/bin/memory_pressure` on repeated reads. A macOS-only test compares the two on every local test run. During the smoke run, pressure rose to level 2 (warning) and was recorded without aborting, as designed.

**Thermal state.** The harness reads `NSProcessInfo.thermalState` (`nominal`, `fair`, `serious`, `critical`) through the Objective-C runtime, using Python's standard `ctypes` (no extra dependency). It reads it once per second while a worker runs and once before and after the session. It also records the thermal and performance warning levels from `pmset -g therm` (`none recorded`, `level N`, or unavailable). Any state above nominal is recorded as a warning. If a value cannot be read, it is reported as `unavailable`, not as normal. Thermal state does not abort a run.

## 7. Accuracy: WER and CER

WER and CER are computed **only** against a reference transcript that you supply and declare human-verified. **Whisper output is never used as ground truth**, not even from a larger model. Without a reference, the report states that accuracy is unavailable.

**Reference requirements:** UTF-8 plain text with the `.txt` extension, at most 5 MiB, at least one word. Files that look like JSON are refused, so a transcript produced by this tool cannot be passed in by mistake. Timing annotations are not needed.

**Normalization `da-v1`** is deterministic and applied to both texts before scoring:

1. Unicode NFC (a decomposed `å` becomes `å`).
2. Lower case (`ÆBLE` becomes `æble`).
3. Every character that is not a letter, digit or combining mark becomes a space. Punctuation, hyphens and apostrophes split words: `Tv-program` becomes `tv program`.
4. Runs of whitespace collapse to one space.

`æ`, `ø`, `å` and accented letters are preserved. Nothing is transliterated: `aa` stays `aa`, and numbers stay digits (`12.30` becomes `12 30`). Spelled-out numbers, split compounds and spelling variants therefore count as errors. Interpret differences such as `god morgen` and `godmorgen` with this in mind.

**Scoring:**

- WER is the word-level Levenshtein distance divided by the number of reference words; CER is the same over normalized characters, including spaces. Both can exceed 100% when there are many insertions.
- The report gives substitution, deletion and insertion counts. For very long texts (over 4 million alignment cells) the breakdown is omitted, but the rate stays exact.

The scorer is tested on synthetic text only, against an independent textbook implementation.

## 8. Model integrity (M3, benchmark level)

Before loading, the worker checks the snapshot directory for the pinned revision:

- It hashes the **contents** of `config.json` and the weights with SHA-256 and compares their sizes and hashes with the registry. File and blob names are never trusted; the Hugging Face cache's blob names are not SHA-256 values.
- It rejects a snapshot that contains a second weights file, because MLX Whisper would load `weights.safetensors` in preference to `weights.npz`.
- It checks `config.json`: valid JSON, `model_type` `whisper`, positive integer dimensions, and a multilingual vocabulary.
- It loads from the verified directory in the same process.

Verifying Whisper Small takes about 0.2 s with a warm file cache.

**Scope:** the registry and `verify_model` now live in `src/audio_processor/model_registry.py` (re-exported by `benchmark/integrity.py`). Since Step 3.9.6E.2, production `audio-processor transcribe` also verifies registered pinned models (`medium`, `small`) before loading them; see the [audio-processor README](../../tools/audio-processor/README.md#model-configuration). Hashing and loading are separate file reads in both paths, so a file changed between the two would not be detected.

## 9. MLX cache-limit experiment (M4)

`--mlx-cache-limit-mib N` calls `mx.set_cache_limit(N MiB)` inside each benchmark worker before its runs. The report records the setting and whether it was applied, and the MLX cache memory after each run shows its effect. Benchmark workers create the production backend with its cache limit switched off (`mlx_cache_limit_mib=None`), so without this option a run measures MLX's own default. The experiment's results (1024 MiB on 6.6- and 56.8-minute audio) led to production's 1024 MiB default; see the [evaluation, section 10](../architecture/whisper-benchmark-evaluation.md#10-bounded-cache-experiments).

## 10. Smoke validation (Step 3.9.2)

One end-to-end run on the real platform, to validate the harness itself. **This is not a benchmark result.** Setup: the 59.5 s clean, read-speech sample, Whisper Small, 2 process-cold runs with 1 warm run each, on an Apple M3 with 16 GB.

| Check | Result |
| --- | --- |
| Outcome | Completed, exit code 0 |
| Integrity check | Verified, 0.21 s |
| Real-time factor | Cold 0.071, warm 0.053 |
| Model loading (estimated) | 1.48 s and 0.72 s (first and second process) |
| MLX memory | Peak 1,173 MiB; active 462 MiB; cache about 2,110 MiB after runs |
| Peak RSS | 888–998 MiB |
| Consistency | All 4 outputs identical (text and word timings) |
| Timestamps | Raw `invalid` (1 `word_outside_segment`), normalized `valid`, as in earlier steps |
| Accuracy | Unavailable (no reference) |
| System memory | Pressure rose to level 2 (warning), swap grew by about 0.4 GiB, lowest free 29%: recorded as warnings, no abort |
| Privacy | No local paths or transcript text in the report; report and hypotheses in ignored `data/benchmarks/` |

## 11. Troubleshooting

| Message | Action |
| --- | --- |
| `No trusted hashes for …` | Use an alias from `models`, or a pinned `owner/name@revision` from the registry. Branches such as `@main` are refused |
| `… was never downloaded` | Download the exact files shown in the message yourself ([section 3](#3-trusted-models)) |
| `SHA-256 …` or `… bytes, expected …` | The cached file differs from the pinned file. Do not use it; re-download that revision deliberately |
| `unexpected weights.safetensors` | Remove the extra weights file from the snapshot, or re-download only the pinned files |
| `… not ignored by Git` | Use `data/benchmarks/` or a directory outside the repository |
| `Another benchmark is already running` | Wait for it to finish; benchmarks never run in parallel |
| `disk_space` | Free disk space; the 20 GiB minimum cannot be lowered |
| `memory_pressure` | Close applications or use fewer warm runs; check the report's system-memory section |
| `swap_growth` | Swap grew by more than the limit for one worker or for the session. Quit memory-heavy applications, let swap settle (or restart), then retry ([section 13](#13-controlled-retry-of-the-full-episode-dataset-m)) |
| `memory_monitoring_unavailable` | `sysctl` could not be read; the harness is designed for macOS |
| `timeout` | Increase `--timeout` for long audio or large models |
| `RuntimeError (see worker stderr)` | An unexpected worker error. Its details are not copied into the report, because they could contain paths |

## 12. Limitations

- **Platform:** the real harness runs on Apple Silicon macOS only. On Linux, CI tests it with synthetic models and fake backends.
- **Model loading is estimated,** not measured separately (lazy loading inside MLX Whisper).
- **Peak RSS is cumulative** per process and does not capture most GPU (Metal) memory; use the MLX figures for model memory.
- **Structural timestamps only:** alignment accuracy needs a verified timing reference, which does not exist.
- **Normalization is simple by design:** numbers, compounds and spelling variants are not unified.
- **One audio file per run:** batch or long-audio benchmarks run the command once per file.
- **The reference declaration is trusted:** the harness cannot prove that a person verified the reference.
- **Verification-to-load race:** hashing and loading are separate file reads, in the benchmark and in production ([section 8](#8-model-integrity-m3-benchmark-level)).
- **Swap is system-wide:** a `swap_growth` stop can be caused by other applications.
- **Thermal readings are observations only:** they do not throttle or stop a run, and `pmset` warning levels are unavailable when its output is not recognized.
- **Network evidence covers Python-level sockets only,** and only up to the worker's last progress write when it was stopped.
- **Provenance scope:** the fingerprint covers the package's Python files only. Dependencies are identified by version (`environment.packages`), not by content, and FFmpeg by its version line. Source edited while a benchmark runs is not detected, because provenance is collected once at the start. Version 1 and 2 reports cannot be traced to a commit.

## 13. Controlled retry of the full episode (Dataset M)

**Outcome (Step 3.9.3D):** the retry after a restart, with background applications minimized, completed all 12 runs with no swap growth (report `benchmark-20261202T124736Z-4fb5c24e.json`).

The Step 3.9.3 run on the 396.8 s episode was stopped after 19.5 s because system swap grew by 1.72 GiB (limit 1.50 GiB), while kernel pressure stayed at warning. Its report is kept unchanged (version 1). To retry under controlled memory conditions, without raising any limit:

1. Quit memory-heavy applications (browsers, editors, other AI tools) and, ideally, restart the Mac so swap starts low.
2. Check the starting state: `sysctl kern.memorystatus_vm_pressure_level vm.swapusage` (level `1`, low swap) and `pmset -g therm` (no warnings).
3. From `tools/audio-processor/`, with the MLX extra installed (`uv sync --locked --extra mlx`), run:

```bash
uv run --locked python -m audio_processor.benchmark run \
  --audio ../../data/audio/Episode-99-niveau-2.wav \
  --model small --cold-runs 3 --warm-runs 3 \
  --output-dir ../../data/benchmarks
```

The default limits apply: 1.5 GiB swap growth per worker and per session, critical-pressure abort, 20 GiB minimum free disk and a timeout of 1,887 s per worker. If the run is stopped again, the report shows how much partial evidence each worker left.
