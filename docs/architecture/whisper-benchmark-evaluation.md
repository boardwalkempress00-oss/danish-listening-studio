# Whisper Benchmark Evaluation

The results of the local Whisper benchmarks (Steps 3.9.3–3.9.6), the production smoke test (Step 3.9.6E.4) and the evidence behind the production model choice. The decision itself is recorded in [ADR 0006 — Whisper model selection and bounded MLX cache](adr/0006-whisper-model-selection-bounded-mlx-cache.md).

> **Status (2026-12-03):** 18 benchmark reports and one human-reviewed accuracy evaluation. Production uses Whisper Medium with a 1024 MiB MLX cache limit (Step 3.9.6E.2). All results come from **one Mac** and **three recordings**; accuracy rests on **233 human-reviewed words**. Treat every figure as evidence for this decision, not as a general property of the models.

Related documentation: [Whisper benchmark runbook](../runbooks/whisper-benchmark.md) (how to run the harness and read its reports), [Transcription engine](transcription-engine.md), [audio-processor README](../../tools/audio-processor/README.md#model-configuration), [Testing strategy](testing-strategy.md).

## Evidence labels

| Label | Meaning |
| --- | --- |
| **Measured** | Recorded by the benchmark harness or a scripted check in a real run; traceable to a report ID ([section 16](#16-report-index-and-traceability)) |
| **Derived** | Calculated from measured values (ratios, pooled error rates); the calculation is stated |
| **Estimated** | An approximation with a stated basis, not a direct measurement |
| **Hypothesis** | A possible explanation that has not been tested |
| **Unverified** | An observation that has not been confirmed against the audio or by a controlled experiment |

## 1. Objectives

1. Choose a production Whisper model for Danish on the reference Mac, balancing accuracy, speed, memory and stability.
2. Find out whether long recordings can be transcribed without memory pressure or swap growth, and whether limiting the MLX buffer cache helps (finding M4 in the [transcription engine review](transcription-engine.md#9-step-33c-review-findings)).
3. Check that outputs are reproducible and that models load only from verified, pinned files (finding M3).
4. Record the limits of the evidence, so later decisions do not over-read it.

Out of scope: translation, chunked or streamed processing, other hardware, decoding options other than MLX Whisper's defaults.

## 2. Methodology

- **Harness:** `python -m audio_processor.benchmark` ([runbook](../runbooks/whisper-benchmark.md)). Models run one at a time, each in fresh worker processes. Each worker verifies the model files by SHA-256, then performs one **cold** run (first call in a new process, including model loading) and a configurable number of **warm** runs (model already loaded).
- **Audio:** the original recording at **1.0× speed**, preprocessed by the production pipeline to mono 16 kHz PCM. No speed change, trimming or enhancement.
- **Decoding:** production options (`language="da"`, `task="transcribe"`, word timestamps), MLX Whisper 0.4.3 defaults otherwise.
- **Real-time factor (RTF):** total wall time of one transcription ÷ audio duration. Lower is faster; 0.14 means about 7× faster than real time. Medians are reported with ranges.
- **Memory:** MLX peak, active and cache memory from the MLX allocator; process peak RSS from `getrusage`. These measure different things and must not be added together.
- **System safety:** kernel memory pressure and **system-wide** swap are sampled every second. A worker or session stops when swap grows by more than 1.5 GiB (1,610,612,736 bytes) or pressure becomes critical. Swap growth can be caused by other applications.
- **Offline:** workers run with the Hugging Face offline variables and a socket guard. Schema 2 and 3 reports record the outcome (`no_attempts` or `unknown` for stopped workers).
- **Consistency:** each run's text and word timings are hashed (SHA-256). The report counts distinct outputs.
- **Accuracy:** word error rate (WER) and character error rate (CER) against human-reviewed references, with the harness's Danish normalization `da-v1`. Whisper output is never used as a reference.
- **Provenance:** schema 3 reports record the Git commit and a source fingerprint. Reports with schema 1 and 2 cannot be traced to a commit.

## 3. Environment

All values are **measured** and recorded in the reports.

| Item | Value |
| --- | --- |
| Machine | Mac15,5, Apple M3, 8 logical CPUs |
| Memory | 16 GiB unified memory (17,179,869,184 bytes) |
| Operating system | macOS 15.7.4 (build 24G517), arm64 |
| Power | AC power for every run |
| Python and packages | Python 3.12.13; mlx 0.32.5; mlx-metal 0.32.5; mlx-whisper 0.4.3; huggingface-hub 2.5.0; numpy 2.5.5; pydantic 2.14.4 |
| FFmpeg | 9.1 |
| Thermal state | Nominal before, during and after every schema 2 and 3 session; no thermal warnings |

Other applications were running during some sessions; the swap observations below must be read with that in mind.

## 4. Datasets

The audio, the reference transcripts and all Whisper outputs are private and stay in the Git-ignored `data/` directory. Only the characteristics needed to interpret the results are given here. Audio is identified by the first 8 hex characters of its SHA-256.

| Dataset | Audio ID | Duration | Source format | Size | Character |
| --- | --- | --- | --- | --- | --- |
| **S** | `402b19b3` | 59.536 s | PCM s16le WAV, 44.1 kHz stereo | 10,502,222 bytes | A 59.5 s excerpt (64.0–123.5 s) of a Danish-learner podcast episode: clear read speech, cut at speech pauses |
| **M** | `4ff8e97c` | 396.780 s (6.6 min) | PCM s16le WAV, 44.1 kHz stereo | 70,128,830 bytes | The complete episode that S comes from, including its spoken introduction |
| **L** | `5e8a0cd1` | 3,406.421 s (56.8 min) | AAC in M4A, 48 kHz stereo | 109,645,538 bytes | A Danish public-radio programme. Its speech has not been characterized in detail, and there is no reference transcript |

## 5. Models and integrity verification

All four models are float16 MLX conversions of multilingual Whisper models, pinned to immutable 40-character commits. The full checksums live only in `tools/audio-processor/src/audio_processor/model_registry.py`. A test fails if any other source file repeats them.

| Alias | Revision (prefix) | Weights file | Weights size | Verified files (config + weights) | Production use |
| --- | --- | --- | --- | --- | --- |
| `small` | `45f39159` | `weights.npz` | 481,307,592 bytes | 481,307,858 bytes | Explicit fallback (`--model small`) |
| `medium` | `7fc08c4e` | `weights.npz` | 1,524,924,912 bytes | 1,524,925,180 bytes | **Default** |
| `large-v3-turbo` | `a4aaeec0` | `weights.safetensors` | 1,613,977,612 bytes | 1,613,977,880 bytes | Benchmark only |
| `large-v3` | `49e6aa28` | `weights.npz` | 3,083,520,416 bytes | 3,083,520,685 bytes | Benchmark only |

**Measured:**

- Integrity was `verified` before every completed or partly completed worker.
- Verification hashes the complete files, with a warm file cache. It took about 0.18–0.21 s for Small, 0.61–0.66 s for Medium and Turbo, and 1.25–1.34 s for Large-v3.
- The only unchecked worker was the first Dataset M attempt (`ededa7e3`). It was stopped before verification.

## 6. Comparative results

### 6.1 Speed and memory without a cache limit

**Measured.** RTF medians, with the range in brackets. "Runs" counts cold and warm runs together. MLX cache is the retained buffer cache after runs.

| Model | Dataset | Report | Runs | Cold RTF | Warm RTF | MLX peak (MiB) | MLX cache (MiB) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| small | S | `731490a4` | 18 | 0.0597 (0.0596–0.0746) | 0.0493 (0.0492–0.0509) | 1,173 | 2,117–2,123 |
| small | M | `6f4eb09e` | 12 | 0.0459 (0.0456–0.0462) | 0.0442 (0.0438–0.0447) | 1,296–1,306 | 5,291–5,298 |
| medium | S | `86eafb16` | 18 | 0.1485 (0.1475–0.1489) | 0.1337 (0.1332–0.1357) | 2,102–2,136 | 3,053–3,055 |
| medium | M | `91977a5d` | 12 | 0.1376 (0.1312–0.1396) | 0.1363 (0.1287–0.1375) | 2,250–2,264 | 6,741–6,857 |
| large-v3-turbo | S | `fcc910cb` | 18 | 0.1279 (0.1266–0.1302) | 0.1179 (0.1167–0.1245) | 2,047 | 1,446 |
| large-v3-turbo | M | `42c8efac` | 12 | 0.1071 (0.1049–0.1094) | 0.1089 (0.1047–0.1118) | 2,205–2,223 | 3,042–3,050 |
| large-v3 | S | `f318a2d4` | 18 | 0.2682 (0.2679–0.2691) | 0.2490 (0.2475–0.2537) | 3,563–3,566 | 3,800–3,804 |
| large-v3 | M | `23ab039b` (stopped) | 10 of 12 | 0.2120 (0.2109–0.2144) | 0.2085 (0.2067–0.2152) | 3,608–3,624 | 7,428 |

Earlier Small reports (`26f3c464`, `a0917620`, `4fb5c24e`) agree with these within their ranges. Their sessions had more background memory use.

### 6.2 Timestamps and output size

**Measured.** "Normalized" is the production timestamp layer's result after normalization.

| Model | Dataset S | Dataset M |
| --- | --- | --- |
| small | 123 words, 8 segments; `valid` (1 correction) | 828 words, 53 segments; `valid_with_warnings` (1 correction) |
| medium | 118 words, 12 segments; `valid_with_warnings` (no correction needed) | 823 words, 53–54 segments; `valid_with_warnings` (3–4 corrections) |
| large-v3-turbo | 117 words, 8 segments; `valid` | 737 words, 51 segments; `valid_with_warnings` |
| large-v3 | 123 words, 9 segments; **`invalid`, 1 error remains after normalization** | 796 words, 79 segments; **`invalid`, 7 errors remain after normalization** |

Large-v3 is the only model whose timestamps failed validation after normalization. Production would refuse to publish those transcripts.

## 7. Accuracy against human-reviewed references

**Source:** `data/benchmarks/references/episode-99-accuracy-evaluation.json` (private), created 2026-12-02, normalization `da-v1`.

**Reference status:** human-reviewed in a single listening pass at 1.0× speed, as reported by the user. The references have **not** been fully verified under the worksheet protocol: the 0.75× pass, the boundary checklist and a second listener were not done. Small differences between models, within a few words, are within the uncertainty of the references.

### 7.1 Reference A (Dataset S, 120 words)

**Measured.** Each model's single Dataset S output, scored against the whole reference.

| Model | Output | WER | CER | Substitutions | Deletions | Insertions | Note |
| --- | --- | --- | --- | --- | --- | --- | --- |
| small | `3211f12d` | 0.2167 | 0.0757 | 21 | 1 | 4 | |
| medium | `9c6f62d2` | 0.1333 | 0.0412 | 14 | 2 | 0 | |
| large-v3-turbo | `4356defc` | **0.1083** | **0.0199** | 10 | 3 | 0 | Best on this clip |
| large-v3 | `ab6bd2eb` | 0.1583 | 0.0691 | 10 | 3 | 6 | One run of 6 inserted words |

### 7.2 Reference B (preliminary, 113 words)

Reference B covers 0.0–64.0 s of the episode, which is the start of Dataset M. Whisper only produced outputs for the whole of M. B was therefore scored with a **free-end alignment**: the hypothesis was cut at the word position with the lowest edit cost against B.

**Measured.**

| Model | Output | WER | CER | Deletions | Longest deletion run | Words scored | Completeness |
| --- | --- | --- | --- | --- | --- | --- | --- |
| small | `ceadbda3` | 0.2566 | 0.1173 | 0 | 0 | 116 | 1.000 |
| medium | `54b654fc`, `c8cd8d61` | **0.1239** | **0.0308** | 1 | 1 | 112 | 0.991 |
| medium | `80314d20` | 0.1327 | 0.0337 | 1 | 1 | 112 | 0.991 |
| large-v3-turbo | `7a204f9b` | 0.9204 | 0.8783 | 100 | 84 | 13 | 0.115 |
| large-v3 | `05fa07df` | 0.4071 | 0.3783 | 43 | 17 | 70 | 0.620 |

**Limitations of the free-end alignment:**

- **The cut point is chosen by the scorer, not by timestamps.** When a model omits most of the passage, the lowest-cost cut is very early. For example, Turbo's lowest-cost cut came after 13 words. The scores therefore measure omission plus alignment, not ordinary recognition errors.
- **The cut is ambiguous.** Cut positions within one edit of the minimum ranged from 12 to 68 words for Turbo. For the other models the range was ±1 word.
- **The B boundary at 64.0 s has not been verified** against the audio (worksheet section 5 is unticked).
- **The scores are sensitive to the reference.** Scoring the same outputs against the unreviewed publisher text (the B candidate) instead of the reviewed reference gives WER 0.391 (Small), 0.278–0.286 (Medium), 0.932 (Turbo) and 0.496 (Large-v3). The ranking is the same, but the absolute values differ substantially.
- **Interpretation (unverified):** the large Turbo and Large-v3 deletion runs suggest that both models omitted much of the spoken introduction. This has not been confirmed by listening.

### 7.3 Pooled accuracy

**Derived** as (word errors A + word errors B) ÷ 233 reference words. Values are rounded.

| Model | Pooled WER | Interpretation |
| --- | --- | --- |
| medium | about 13% (12.9–13.3% across its three M outputs) | Lowest pooled error, and stable on both references |
| small | 23.6% | No large omissions, but about twice Medium's errors |
| large-v3 | 27.9% | Insertions on A, a deletion run on B, and invalid timestamps |
| large-v3-turbo | 50.2% | Best on A, but most of B omitted |

Only 233 words were scored, so these are indicative results. One error on A alone changes WER by 0.8 percentage points.

## 8. Long-audio stability

| Model | Dataset | Cache limit | Report | Outcome |
| --- | --- | --- | --- | --- |
| small | M | none | `ededa7e3` | **Stopped:** memory pressure, before any run. Swap 1,847,465,082 bytes, lowest free memory 27% (schema 1) |
| small | M | none | `4fb5c24e`, `6f4eb09e` | Completed after a restart with fewer background applications; no swap |
| large-v3 | M | none | `23ab039b` | **Stopped:** session swap growth 1,654,852,157 bytes, over the 1,610,612,736-byte limit, during the third worker. 10 of 12 runs finished |
| small | L | none | `0c14bcd0` | **Stopped:** swap growth 1,618,676,285 bytes after 59 s, before any run finished; lowest free memory 28% |
| small | L | 1 GiB | `81005839`, `b20072f1` | Completed: 7 runs, no swap growth, pressure level 1 |
| medium | L | 1 GiB | `03f12561`, `1d19cc36` | Completed: 7 runs, no swap growth, pressure level 1 |

**Medium on Dataset L, 1 GiB limit, report `1d19cc36`** (all **measured**):

- **Runs:** 3 workers, each with 1 cold and 1 warm run.
- **Speed:** RTF median 0.1427 for cold runs (0.1426–0.1428) and 0.1427 for warm runs (0.1421–0.1428). The median run took 485.97 s cold and 486.12 s warm, about 8.1 minutes for 56.8 minutes of audio.
- **Memory:**
  - MLX peak 3,709–3,723 MiB;
  - MLX cache 1,024–1,027 MiB;
  - MLX active 1,457 MiB;
  - process peak RSS 2,358–2,608 MiB;
  - lowest free memory 56–62%;
  - swap 0, pressure level 1, thermal state nominal;
  - network `no_attempts`.
- **Output:** all 6 runs produced the same text (`94857adf`) and word timings: 10,194 words. The pilot `03f12561` produced the same text in 1,021 segments. 367 words have zero duration (start equals end). Normalization made 4 corrections.

**Small on Dataset L, 1 GiB limit, report `b20072f1`** (**measured**):

- RTF median 0.0566 cold and 0.0565 warm.
- MLX peak 2,775–2,779 MiB; process peak RSS 1,311–1,591 MiB; lowest free memory 54–58%; swap 0.
- Three different texts, one per worker (10,973, 10,978 and 10,991 words). The pilot `81005839` produced a fourth (11,042 words, 1,245 segments).
- 191–221 zero-duration words; 9–10 normalization corrections.

**Determinism (measured):** within each worker process, every run produced the same output, in all reports. Differences appeared only **between** worker processes:

- Medium on Dataset M: 3 workers, 3 texts, all 823 words.
- Small on Dataset L: 3 workers, 3 texts.

Medium on L, Small on S and M, Turbo, and Large-v3 were identical across processes. **Hypothesis:** non-deterministic GPU reductions or the fallback to a higher decoding temperature differ between processes. The cause has not been investigated.

## 9. Unbounded-cache failures

Without a limit, MLX keeps freed GPU buffers for reuse. The default limit on this machine is about 15,565 MiB (**measured** with `mx.set_cache_limit`), so the cache is effectively unbounded.

- **The retained cache grows with the length of the audio (measured):**
  - Small: about 2.1 GiB on S and about 5.2 GiB on M.
  - Medium: about 3.0 GiB on S and 6.6–6.7 GiB on M.
  - Large-v3: 7,428 MiB on M.
- **The three stopped sessions all lacked a cache limit (measured):** `ededa7e3`, `23ab039b` and `0c14bcd0`. Each showed pressure level 2 and lowest free memory of 24–28%.
- **Cause (hypothesis, not proven):** the growing MLX cache, together with the memory used by other applications, caused the swap growth. Swap is system-wide, and the first M attempt succeeded after a restart without a limit. Unbounded cache is a likely contributor, not a proven sole cause.

## 10. Bounded-cache experiments

All runs used `--mlx-cache-limit-mib 1024`, which is 1,073,741,824 bytes.

| Comparison | Report(s) | Result |
| --- | --- | --- |
| Small, Dataset M, unbounded and then 1 GiB | `6f4eb09e` → `0cb8c818` | **Measured:** cache 5,291–5,298 → 1,024 MiB (**derived:** −80.7%). Text `ceadbda3` identical to the unbounded runs. **Derived** from total times (one cold and one warm run, so indicative only): cold +5.2%, warm +0.7% |
| Small, Dataset L, 1 GiB | `81005839`, `b20072f1` | **Measured:** cache 1,024–1,026 MiB; no swap; completed. The same configuration without a limit stopped (`0c14bcd0`) |
| Medium, Dataset L, 1 GiB | `03f12561`, `1d19cc36` | **Measured:** cache 1,024–1,027 MiB; no swap; completed; identical output across all processes |

What the limit does and does not do:

- It bounds **retained** MLX cache. MLX **peak** memory still rises with audio length, because peak memory is the working set during inference. Medium's peak was 2,102–2,136 MiB on S and 3,709–3,723 MiB on L.
- It is **not** a limit on total process memory, and it does not bound RSS, FFmpeg or other processes.
- A 1024 MiB limit was the only value tested. The speed cost on Medium was not measured against an unbounded Medium run on L, because none exists.

## 11. Production smoke test (Step 3.9.6E.4)

The production CLI was run twice on Dataset S on 2026-12-03: the default (Medium) and `--model small`. **Measured** unless stated.

| Check | Medium (default) | Small (`--model small`) |
| --- | --- | --- |
| Model integrity | `verified` (0.59–0.62 s) | `verified` (0.19 s) |
| MLX cache limit | 1024 MiB (`limited`) | 1024 MiB (`limited`) |
| Processing time | 11.706 s; wall clock 12.27 s; RTF about 0.20 (**derived**, includes the cold start) | 4.832 s |
| Output | 12 segments, 118 words; `valid_with_warnings` (1 warning) | 8 segments, 123 words; `valid` (1 correction) |
| Agreement with earlier evidence | Text matches benchmark `86eafb16` | Transcript byte-identical to the Step 3.6A CLI transcript |
| Process peak RSS | 915,996,672 bytes | not recorded |
| System memory | **Swap 0 → 1,386.19 MiB; pressure level 1 → 2; free memory 48% → 46%** | No swap change; pressure level 1 throughout |
| Network | No sockets in 71 `lsof` samples | No sockets |
| Overwrite protection | Second run to the same output refused, exit code 1 | Same |

- **Cache restoration (measured with real MLX, stubbed transcription):** the cache limit changed from 15,565 to 1,024 MiB (or 2,048 MiB with that option) during the call and returned to 15,565 MiB afterwards. With `--no-mlx-cache-limit` it stayed unchanged.
- **Outputs:** the smoke outputs are kept in `data/transcripts/smoke-3.9.6E.4/`, which is Git-ignored.

### The Medium swap observation

**Observed (measured):**

- The Medium run completed successfully.
- During the run, system-wide swap grew from 0 to 1,386.19 MiB, and kernel memory pressure rose from level 1 to level 2 (warning).
- Free memory was 48% at the start. Background applications were running.
- The swap files were created about 3 s into the 12 s run.
- The Small run immediately afterwards did not change swap.

**Unverified:**

- The cause is unknown. The benchmark runs of Medium on S had no swap, but they started with 62% free memory.
- Candidate explanations (**hypotheses**): memory used by other applications; model weights loaded while free memory was lower; transient allocations during loading that the cache limit does not cover.
- No experiment has separated these causes.

**Consequence:** a bounded MLX cache is **not** a total process memory limit. Production transcription currently has no memory or swap guard. This is now a mandatory prerequisite for batch ingestion ([section 13](#13-prerequisite-production-resource-protection)).

## 12. Model selection rationale

| Criterion | small | medium | large-v3-turbo | large-v3 |
| --- | --- | --- | --- | --- |
| Pooled WER (233 words) | 23.6% | **about 13%** | 50.2% (omission) | 27.9% |
| Large omissions on the references | None | None | 84-word deletion run | 17-word deletion run |
| Normalized timestamps | Valid | Valid | Valid | **Invalid** (S and M) |
| Warm RTF on M | **0.044** | 0.136 | 0.109 | 0.209 |
| MLX peak on M | **about 1.3 GiB** | about 2.2 GiB | about 2.2 GiB | about 3.5 GiB |
| Weights | **0.48 GB** | 1.52 GB | 1.61 GB | 3.08 GB |
| 57-minute audio with 1 GiB limit | Completed; outputs differ across processes | **Completed; identical outputs** | Not tested | Not tested |

**Medium** is the default. It had the lowest pooled error and no large omissions on the references, and its timestamps were valid. On L with the limit it was stable and reproducible. Its speed is acceptable for offline batch work: about 7× faster than real time.

**Small** is kept as an **explicit** fallback (`--model small`). It is about 2.5–3× faster and uses less memory, but makes about twice as many errors.

**Turbo and Large-v3** are kept for benchmarking only.

- **Turbo** was best on Reference A but omitted most of Reference B.
- **Large-v3** was slowest, used the most memory, inserted text, omitted text, and produced timestamps that fail validation.

See [ADR 0006](adr/0006-whisper-model-selection-bounded-mlx-cache.md) for the alternatives and consequences.

## 13. Prerequisite: production resource protection

Batch ingestion **must not start** until production transcription protects the machine against memory exhaustion. This is a design proposal only. **Nothing here is implemented.**

The proposal reuses the benchmark monitoring components in `audio_processor/benchmark/system.py`: `MacSystemProbe`, `swap_growth`, `pressure_abort_reason` and `ResourceLimits`. Those components would first move behind a production interface, so that production code does not import the benchmark package.

| Protection | Proposed behaviour |
| --- | --- |
| Resource preflight | Before each file, read memory pressure, swap and free memory. Refuse to start when pressure is above level 1, or when swap or free memory is past a configured threshold. Report a clear reason, such as "close other applications" |
| Memory-pressure monitoring | Sample kernel pressure during inference, as the benchmark does every second. Stop at critical pressure |
| Swap-growth monitoring | Limit swap growth per transcription worker and cumulatively per batch session, as the benchmark's worker and session limits do. Record that swap is system-wide |
| Safe interruption and clean-up | Run inference in a supervised child process. Stop it with `SIGTERM`, then `SIGKILL` after a grace period. Always remove temporary audio. Restore the MLX cache limit. Never leave a partial transcript |
| Atomic publication | Keep the existing safe-output rule: write to a temporary file and publish without overwriting, only after validation. A stopped job publishes nothing |
| Structured failure reporting | Report each stopped file as a typed failure in the batch report: the reason (`memory_pressure`, `swap_growth`, `timeout`), measured values and thresholds. No paths and no transcript text. The batch continues or pauses according to policy |

Open design questions:

- **Thresholds:** the benchmark's 1.5 GiB swap-growth limit would **not** have stopped the smoke-test run, which grew 1.35 GiB.
- **Stop or pause:** whether a stop should pause the batch or skip the file.
- **Attribution:** system-wide swap cannot be attributed to one process.
- **Platform:** the probes are macOS-specific.

## 14. Reproducibility limitations

- **One machine and three recordings.** Other hardware, memory sizes, speakers, noise levels and accents were not tested.
- **Background load was not controlled.** It varied between sessions: the lowest free memory ranged from 24% to 68%. System-wide swap cannot be attributed to one process.
- **Some outputs differ across processes.** Medium on M and Small on L produced different outputs in different processes ([section 8](#8-long-audio-stability)). Repeating a run can give a different transcript.
- **Provenance is incomplete.** Schema 1 and 2 reports (`26f3c464`, `a0917620`, `ededa7e3`, `4fb5c24e`) have no commit. The schema 3 reports record commit `0b2246d`.
- **The references are only human-reviewed.** They were checked in a single pass and not fully verified. Reference B uses a preliminary free-end alignment.
- **Some data exists only locally.** The audio, references and hypotheses are private and stored on one machine. They are not backed up and cannot be shared. Copyright prevents redistribution.
- **Model loading time is estimated,** not measured separately. MLX Whisper loads lazily.
- **Some combinations were not tested:** an unbounded Medium run on Dataset L, other cache limits, Turbo and Large-v3 on L, and Medium on audio longer than 57 minutes.

## 15. Suspected omission (Medium, Dataset L)

**Unverified.** An automatic comparison of the Medium and Small outputs for Dataset L found a passage of 81–82 words in the Small output, about 94.1–94.7% of the way through its text. Every Medium output on L replaces that passage with 2 words, which corresponds to roughly 25 s of audio (**estimated** from the word positions).

- No reference exists for Dataset L, so it is not known which model is right.
- The passage has not been checked by listening.
- If Medium did omit the speech, that would be a silent loss of content in long audio: the timestamps pass validation, and no warning is raised.

Verifying this is a high-priority item in the [technical debt list](#17-prioritized-technical-debt).

## 16. Report index and traceability

All reports are private JSON files in the Git-ignored `data/benchmarks/`, named `benchmark-<UTC time>-<id>.json`. All 18 are kept unchanged. Accuracy is in `data/benchmarks/references/episode-99-accuracy-evaluation.json`. The smoke-test outputs are in `data/transcripts/smoke-3.9.6E.4/`.

| Report ID | UTC time (2026-12-02) | Dataset | Model | Cache limit | Schema | Outcome | Used in |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `26f3c464` | 11:44 | S | small | none | 1 | Completed (harness smoke validation) | Runbook section 10 |
| `a0917620` | 12:16 | S | small | none | 1 | Completed | 6.1 |
| `ededa7e3` | 12:18 | M | small | none | 1 | **Stopped:** `memory_pressure` | 8, 9 |
| `4fb5c24e` | 12:47 | M | small | none | 2 | Completed | 6.1, 8 |
| `731490a4` | 13:49 | S | small | none | 3 | Completed | 6, 7.1 |
| `6f4eb09e` | 13:55 | M | small | none | 3 | Completed | 6, 7.2, 10 |
| `86eafb16` | 14:00 | S | medium | none | 3 | Completed | 6, 7.1, 11 |
| `91977a5d` | 14:04 | M | medium | none | 3 | Completed (3 distinct outputs) | 6, 7.2, 8 |
| `fcc910cb` | 14:20 | S | large-v3-turbo | none | 3 | Completed | 6, 7.1 |
| `42c8efac` | 14:34 | M | large-v3-turbo | none | 3 | Completed | 6, 7.2 |
| `f318a2d4` | 14:47 | S | large-v3 | none | 3 | Completed (invalid timestamps) | 6, 7.1 |
| `23ab039b` | 14:54 | M | large-v3 | none | 3 | **Stopped:** `swap_growth` | 6, 7.2, 8, 9 |
| `0c14bcd0` | 17:38 | L | small | none | 3 | **Stopped:** `swap_growth` | 8, 9 |
| `0cb8c818` | 17:46 | M | small | 1 GiB | 3 | Completed | 10 |
| `81005839` | 17:52 | L | small | 1 GiB | 3 | Completed (pilot, 1 run) | 8, 10 |
| `b20072f1` | 17:59 | L | small | 1 GiB | 3 | Completed (3 distinct outputs) | 8, 10 |
| `03f12561` | 18:22 | L | medium | 1 GiB | 3 | Completed (pilot, 1 run) | 8, 10, 15 |
| `1d19cc36` | 18:36 | L | medium | 1 GiB | 3 | Completed | 8, 10, 12, 15 |

## 17. Prioritized technical debt

Priority reflects the risk to batch ingestion of real lessons.

**Status after Milestone 1 ([ADR 0007](adr/0007-local-translation-and-guarded-batch.md)):**

- **P0 (resource protection):** implemented for `batch`. The thresholds are initial values that have been exercised only on short audio.
- **P1 (idempotency):** implemented. Lessons are keyed by the audio's SHA-256, and their outputs by a processing-profile fingerprint (pipeline version, model revisions and decoding settings). Validated outputs are reused only within the same profile.
- **P1 (omission) and P1 (zero-duration words):** mitigated only. The batch manifest flags long gaps, sparse segments and zero-duration words. The omission is still unverified, and there is no playback rule yet.
- **P2 (determinism):** not resolved. Reuse means re-runs do not regenerate outputs.
- **P3 (verification-to-load race):** not resolved. It also applies to the translation model.
- All other items are unchanged.

| Priority | Item | Why it matters | Evidence | Proposed next step |
| --- | --- | --- | --- | --- |
| **P0 (blocks batch ingestion)** | Production memory and swap protection | The smoke test produced 1,386 MiB of swap and pressure level 2 with no guard. The cache limit does not cap process memory | Section 11 | Implement [section 13](#13-prerequisite-production-resource-protection), reusing the benchmark probes |
| **P1** | Suspected Medium omission on Dataset L | Possible silent content loss on long audio from the default model | Section 15 (unverified) | Listen to the passage; if confirmed, reproduce it and assess whether chunking or a different decoding setting avoids it |
| **P1** | Input-based ingestion idempotency | Some outputs differ across processes, so a re-run can produce a different transcript, and with the default identifier a different `transcript_id`. Batch idempotency must rely on the input and configuration, not on the output | Section 8; [overview](overview.md#4-audio-ingestion-and-ai-processing-data-flow) | Key lessons by audio SHA-256 plus model revision and pipeline version; skip existing results |
| **P1** | Zero-duration word highlighting | 367 zero-duration words in Medium's L output (3.6%). The player cannot highlight a word with no duration | Section 8 | Define a playback rule, for example a minimum display duration or merging with a neighbour, in the transcript contract or the player |
| **P2** | Cross-process determinism | Identical input and configuration give different outputs in different processes (Medium on M, Small on L) | Section 8 | Investigate the cause (temperature fallback, GPU reductions); record which segments differ |
| **P2** | Per-segment fallback diagnostics | It is not recorded which segments needed a temperature fallback or produced suspicious output. That would help locate omissions and non-determinism | Sections 8 and 15 | Expose fallback and compression-ratio events per segment in internal diagnostics, not in the public contract |
| **P2** | Chunking and resumability | A 57-minute file is one 8-minute job. An interruption loses all of it, and MLX peak memory grows with length | Sections 8 and 10 | Design chunked transcription with overlap and checkpointing; measure its accuracy effect first |
| **P2** | Extended reference verification | Accuracy rests on 233 words with single-pass review. Reference B's alignment is preliminary. Dataset L has no reference | Section 7 | Complete the worksheet protocol for A and B; add a time-aligned B hypothesis; create a verified excerpt reference for L |
| **P3** | Publisher transcript alignment | Publisher transcripts differ substantially from the audio (candidate sensitivity in 7.2), so they cannot be used as references without review | Section 7.2 | Keep requiring human review; consider tooling that highlights the places where the publisher text and the audio may differ |
| **P3** | Integrity verification-to-load race | Files are hashed, then read again by MLX. A file changed between those two reads is not detected | [Runbook section 8](../runbooks/whisper-benchmark.md#8-model-integrity-m3-benchmark-level) | Load from the verified bytes, or re-check file identity (inode, size and modification time) after loading. The risk is low on a single-user machine |

## 18. Remaining limitations of this evaluation

- No translation quality, translation memory use, or combined transcription-and-translation runs were measured.
- Medium's speed cost from the cache limit on long audio is unknown (no unbounded Medium L run).
- The smoke-test swap growth is unexplained.
- Thresholds for production resource protection have not been chosen or tested.
