# Transcription Engine

This document describes the local speech recognition engine in `tools/audio-processor`: its architecture, model handling, the results of the first real inference (Step 3.3B) and the review findings (Step 3.3C).

> **Status:** implemented. Sections 5–6 describe the first real inference with Whisper Small (Step 3.3B). Since then, four models have been benchmarked on three recordings, and production uses **Whisper Medium**, pinned and verified before loading, with a **1024 MiB MLX cache limit** (Step 3.9.6E.2; [Whisper benchmark evaluation](whisper-benchmark-evaluation.md), [ADR 0006](adr/0006-whisper-model-selection-bounded-mlx-cache.md)). Production memory and swap protection is not implemented yet and is a prerequisite for batch ingestion. Timestamp validation and normalization are implemented (Step 3.4A, [section 8](#8-timestamp-validation-and-normalization)), and so is the public transcript format ([Transcript data contract](transcript-data-contract.md), Step 3.5A). The production CLI is implemented (Step 3.6A, [CLI runbook](../runbooks/audio-processor-cli.md)), and so is a local benchmark harness for comparing models (Step 3.9.2, [Whisper benchmark runbook](../runbooks/whisper-benchmark.md)). Related decisions: [ADR 0002 — Local AI processing](adr/0002-local-ai-processing.md). Usage details: [audio-processor README](../../tools/audio-processor/README.md#transcription).

## Evidence labels

| Label | Meaning |
| --- | --- |
| **Measured** | Observed in a real run on the reference hardware (section 6) |
| **Verified** | Confirmed by an automated test or a scripted check |
| **Expected** | Follows from the design or upstream documentation, not tested here |

## 1. Backend-independent architecture

```mermaid
flowchart LR
    input["Input audio<br/>MP3, WAV, M4A, AAC, FLAC"]
    prepare["backend.prepare()<br/>platform, dependencies,<br/>local model files"]
    preprocess["preprocess_audio()<br/>FFmpeg to mono 16 kHz PCM WAV<br/>in a private temporary directory"]
    backend["TranscriptionBackend.transcribe()<br/>e.g. MlxWhisperBackend"]
    validate["Typed validation<br/>Pydantic models,<br/>language check"]
    timestamps["Timestamp layer<br/>validate, normalize,<br/>re-validate"]
    result["TranscriptionResult<br/>raw segments, diagnostics,<br/>normalized segments"]
    cleanup["Temporary directory removed<br/>on success and failure"]

    input --> prepare --> preprocess --> backend --> validate --> timestamps --> result
    backend --> cleanup
```

| Component | Module | Responsibility |
| --- | --- | --- |
| `TranscriptionBackend` | `transcription.py` | `typing.Protocol`: `name`, `model_id`, `prepare()`, `transcribe(wav_path, options)` |
| `TranscriptionOptions` | `transcript.py` | Fixed by type to `language="da"`, `task="transcribe"`, `word_timestamps=True` |
| Transcript models | `transcript.py` | `TranscribedWord`, `TranscriptSegment`, `BackendTranscription`, with per-value timestamp invariants |
| Timestamp layer | `timestamps.py` | `validate_timestamps()`, `normalize_timestamps()`, `TimestampPolicy`, structured issues and actions. No backend dependency |
| `transcribe_audio()` | `transcription.py` | Pipeline: prepare, preprocess, transcribe, wrap and redact errors, check language, validate and normalize timestamps |
| `TranscriptionResult` | `transcription.py` | Internal result: raw segments, timestamp analysis, and normalized segments via `playback_segments()`. **Not** the public transcript schema |
| `MlxWhisperBackend` | `mlx_backend.py` | Adapter for MLX Whisper on Apple Silicon |

Design rules:

- **No Apple-specific imports at module load.** `mlx_whisper`, `huggingface_hub` and `numpy` are imported with `importlib` only inside `prepare()`. The base package installs, imports and type-checks without them (**verified** in an isolated environment and by an automated test that blocks those modules).
- **Prepare before processing.** Dependency and model errors are raised before any audio is converted.
- **The original audio is only read.** Preprocessed audio is written to a private temporary directory (created by `tempfile`, permissions 0700) and removed on every success and failure path (**verified**).
- **No second decoder.** The backend receives the validated 16 kHz WAV as samples, so MLX Whisper never runs its own FFmpeg on the original path.

## 2. Optional MLX dependencies and platform restrictions

The `mlx` extra contains `mlx-whisper>=0.4.3,<0.5`, `huggingface-hub` and `numpy`, all with the marker `sys_platform == 'darwin' and platform_machine == 'arm64'`.

| Platform | Inspection and preprocessing | MLX transcription |
| --- | --- | --- |
| macOS, Apple Silicon (native arm64 Python) | Yes | Yes |
| macOS, Intel or Rosetta Python | Yes | No: `BackendUnavailableError` |
| Linux x86_64 and aarch64 (CI runners) | Yes | No: the extra resolves to the base dependencies only (**verified** with `uv pip compile`) |

**Measured** cost on the reference Mac: installing the extra adds about 1.06 GB to the virtual environment. `mlx-whisper` 0.4.3 declares PyTorch as a dependency (571 MiB installed), but PyTorch is **not imported** during transcription (**verified**).

## 3. Model revision and integrity

Production models are defined once, with their revisions, sizes and SHA-256 checksums, in the shared registry `audio_processor/model_registry.py`, which the benchmark harness also uses.

| Alias | Role | Repository (multilingual, float16) | Pinned revision | Weights |
| --- | --- | --- | --- | --- |
| `medium` | Default (since Step 3.9.6E.2) | `mlx-community/whisper-medium-mlx` | `7fc08c4eac4c316526498f147dfdee6f6303f975` | `weights.npz`, 1,524,924,912 bytes |
| `small` | Explicit fallback (`--model small`); the default until Step 3.9.6E.2 | `mlx-community/whisper-small-mlx` | `45f3915923c7a79a5a5b5a7d909d39aeb0e5630e` | `weights.npz`, 481,307,592 bytes |

- **Pinning:** a registered model, by alias or by repository ID without a revision, always resolves to its pinned commit. A changed upload to the repository is never used silently (**verified** by tests).
- **Download check (verified):** after the Step 3.3B download, Small's files matched the hashes published by Hugging Face for that revision. The registry's hashes were recorded from the pinned commits on 2026-12-02.
- **Verified before loading (since Step 3.9.6E.2, resolves M3 for registered models):** the backend hashes the contents of `config.json` and the weights, compares sizes and SHA-256 with the registry, rejects an unexpected second weights file and checks the Whisper configuration. Any mismatch fails closed with `ModelIntegrityError` (**verified** by tests; about 0.6 s for Medium with a warm file cache, **measured**). Custom repositories, revisions and local paths are loaded without checksums and reported as `unverified`. Hashing and loading are separate reads, so a file changed between them is not detected. Details: [audio-processor README](../../tools/audio-processor/README.md#model-configuration).
- **No automatic fallback:** if Medium is missing or fails verification, the run fails; Small is used only when requested.
- **No code is executed from the model repository.** MLX Whisper reads only `config.json` and the weights file; there is no `trust_remote_code`, pickle or `torch.load` in its loading path (reviewed in the 0.4.3 source).

## 4. Explicit download and offline inference

Models are **never downloaded implicitly**:

1. Download once, explicitly (the only network step):

   ```bash
   uv sync --locked --extra mlx
   uv run --extra mlx hf download mlx-community/whisper-medium-mlx \
     --revision 7fc08c4eac4c316526498f147dfdee6f6303f975 config.json weights.npz
   ```

   The Small fallback is downloaded the same way, with its own revision ([audio-processor README](../../tools/audio-processor/README.md#model-download-and-cache-management)).

2. At run time the backend resolves the model with `snapshot_download(..., local_files_only=True)` and passes MLX Whisper a **local directory**. Given a repository ID instead, MLX Whisper would download the repository itself.
3. If the model is missing, `ModelNotAvailableError` states the exact download command. There is no fallback to another model.
4. During inference, the MLX buffer-cache limit is set to 1024 MiB by default and the previous limit is restored afterwards, also after errors and interruptions. This resolves M4: without a limit, the retained cache grew to 5–7 GiB on 6.6 minutes of audio. The limit does not cap total process memory ([Whisper benchmark evaluation, sections 9–11](whisper-benchmark-evaluation.md#9-unbounded-cache-failures)).

**Verified offline behaviour:** in Step 3.3C a real transcription was run with `HF_HUB_OFFLINE` **unset** and every socket connection blocked and recorded. It made **zero network attempts**, used the pinned snapshot, left the Hugging Face cache unchanged, and reproduced the Step 3.3B output exactly. Deleting the model directory between `prepare()` and transcription produced `ModelNotAvailableError`, also without network access. No audio, transcript or metadata leaves the machine, and no paid API is used.

Whisper Small occupies about 460 MiB in the Hugging Face cache, and Medium about 1.42 GiB (**measured** free-space change). huggingface_hub 2.5 records the file in both its shared blob store and the repository folder, but on APFS the second entry is a copy-on-write clone, not a second physical copy.

## 5. Step 3.3B real inference: method

| Item | Value |
| --- | --- |
| Hardware | Apple M3, 16 GB unified memory, MLX default device `gpu` |
| Software | macOS 15.7, Python 3.12.13, mlx 0.32.5, mlx-whisper 0.4.3 |
| Input | One 59.5 s excerpt (cut at speech pauses) of a user-provided Danish learner recording: clear, read speech by one speaker. The audio is kept locally in git-ignored `data/` and is not reproduced here |
| Runs | One cold and one warm call to `transcribe_audio()` in the same process, through the normal preprocessing pipeline |
| Safety checks | `HF_HUB_OFFLINE=1` plus a socket guard (zero network attempts); Hugging Face cache, original and sample audio unchanged (hash-compared); temporary audio removed |

A single short, clean sample is not a benchmark. All figures below apply only to this sample.

## 6. Measured performance

| Metric (59.536 s audio) | Cold run | Warm run |
| --- | --- | --- |
| Total `transcribe_audio()` | 6.947 s | 3.126 s |
| `prepare()` | 0.904 s | 0.001 s |
| Preprocessing and overhead | 0.140 s | 0.181 s |
| MLX Whisper call | 5.903 s (includes loading the model) | 2.944 s |
| Real-time factor (total ÷ audio duration) | 0.117 | 0.053 |
| Speed relative to real time | 8.6× | 19.0× |

### Cold versus warm execution

- **Cold:** the first call in a process pays for model resolution, loading the 481 MB weights and initial GPU set-up.
- **Warm:** MLX Whisper caches the loaded model for the life of the process (`ModelHolder`), so the second call costs only inference, about 2× faster.
- Process start-up and imports are *not* included in either figure. The whole diagnostic process, including imports, hashing and both runs, took 10.55 s of wall time. The very first import after installing the extra took 14.7 s, a one-off.
- Both runs produced **identical text and word timestamps**. Decoding was deterministic at temperature 0.

### Process RSS versus MLX allocator memory

| Measure | Value | What it represents |
| --- | --- | --- |
| Process peak RSS (`getrusage`) | 663.5 MiB | CPU-side resident memory of the Python process |
| MLX Metal allocator peak (`mx.get_peak_memory`) | 1,173.3 MiB per run | GPU buffers allocated by MLX in unified memory; largely **not** included in RSS |
| MLX buffer cache after the runs (`mx.get_cache_memory`) | 2,110.3 MiB | Freed GPU buffers MLX keeps for reuse; not returned to the system until the cache is cleared or limited |
| MLX active memory after the runs | 461.6 MiB | Mostly the loaded model weights |
| Total system unified-memory use | **Not measured** | Requires system-level instrumentation |

The figures are not additive and must not be summed into a single "memory use" value. macOS swap was in use during the run (443 MiB of 1 GiB), but it can't be attributed to this process alone.

## 7. Transcription output observations

**Measured** on the sample: 8 segments and 123 words, language `da`, no temperature fallback, no segments flagged by compression ratio or no-speech thresholds.

### Timestamp anomaly (reported, not corrected)

- **Word before its segment:** in one segment starting at 24.22 s, the first word starts at **24.06 s, 0.16 s before its segment start**.
- **Everything else within bounds:** no other timestamps were negative, out of order, overlapping or beyond the audio duration (tolerance 0.5 s). The last word ends at 59.02 s.
- **Handled in Step 3.4A:** the raw result keeps the original value. The normalization layer expands that segment's start from 24.22 s to 24.06 s and records the action (see [section 8](#8-timestamp-validation-and-normalization)).

### Recognition errors and the absence of a reference transcript

No verified reference transcript exists for the sample, so **word error rate and accuracy were not measured**. A Danish-speaking review of the output found mostly fluent, correct Danish with systematic errors on proper nouns and specialised compound words. Examples, as single words only:

| Output | Probably intended |
| --- | --- |
| Rødekoben Hæggen | Royal Copenhagen (brand name) |
| på salén | porcelæn: one word recognised as two |
| Yersund | Øresund |
| blommaled | blåmalet |
| huff | hof |

The split of one word into two ("på" + "salén") also creates a false word boundary with its own timestamps, which affects word-level highlighting. These errors are recorded as observed and are **not** corrected.

### Word probability is not accuracy

`probability` is the model's own token confidence for a word, not a measurement of correctness:

- The median word probability was 0.94; 12 of 123 words were below 0.5, mostly the misrecognised terms above.
- Wrong words can have high probability and correct words low probability.
- Probabilities are useful for flagging words to review, but they must not be presented as accuracy or used as a substitute for evaluation against reference transcripts (Step 3.9).

### Decoding-window metrics are not sentence confidence

`avg_logprob`, `no_speech_probability` and `compression_ratio` are calculated by Whisper **per 30-second decoding window**, then copied onto every segment produced from that window. In the sample:

- the first three segments have identical values;
- the next four segments have identical values.

These fields are therefore window-level diagnostics. They must **not** be interpreted or displayed as independent per-sentence confidence. The public transcript format omits them (see [Transcript data contract](transcript-data-contract.md#4-public-contract-versus-internal-details)).

## 8. Timestamp validation and normalization

Implemented in Step 3.4A (`timestamps.py`, `transcript.py`). The layer is backend-independent: it operates on the typed `BackendTranscription` and never imports MLX.

### Two layers of invariants

| Layer | Where | Invariants | Violation |
| --- | --- | --- | --- |
| Per-value | `transcript.py` (Pydantic types) | Every timestamp is finite (no NaN, +inf or -inf) and not negative; `end >= start`; word probability and `no_speech_probability` are finite and within [0, 1] | Backend output cannot be parsed: `TranscriptionOutputError` naming each invalid field (for example `segments.0.words.0.end: Input should be a finite number`) |
| Relational | `timestamps.py` | Ordering, overlaps, word containment in its segment, processed-audio duration, silence and missing words | A structured `TimestampIssue` with code, severity, positions and size. Data is never changed |

Values that violate a per-value invariant (for example NaN) cannot be represented in the typed result, so they are reported through the error message rather than preserved.

### Issue codes and severities

| Code | Severity | Condition | Effect on playback |
| --- | --- | --- | --- |
| `no_speech` | info | No segments and no text | Valid silence: an empty, playable transcript |
| `text_without_segments` | error | Text but no segments | Malformed output: nothing can be synchronized |
| `segment_out_of_order`, `word_out_of_order` | error | Starts before the previous item's start | Malformed: the playback position cannot be mapped deterministically. Items are never reordered |
| `segment_overlap`, `word_overlap` | error | Overlaps the previous item by more than the overlap tolerance | Two items would be active at once for a noticeable time |
| `minor_segment_overlap`, `minor_word_overlap` | warning | Overlap greater than 0 and within the tolerance | Kept unchanged. A player should treat the item that started most recently as active, so the overlap is resolved at render time |
| `word_outside_segment` | error | A word starts before or ends after its segment | Sentence repetition would cut the word. Normalization may resolve it (below) |
| `segment_missing_words` | error | Segment text contains letters or digits but there are no words | Word timestamps were requested but are missing. Nothing is fabricated |
| `non_speech_segment` | warning | No words and no letters or digits in the text (for example `♪` or empty) | Displayable but not highlighted word by word |
| `zero_duration_word`, `zero_duration_segment` | warning | `end == start` | Kept unchanged. The item is active for an instant; a player may apply a minimum display time when rendering, without changing the data |
| `beyond_audio_duration` | error | Ends more than the duration tolerance after the processed audio ends | The timing cannot refer to this audio |
| `minor_beyond_audio_duration` | warning | Ends after the audio, within the tolerance | Kept unchanged. A player reaches the end of the media first |

**Rationale.** An error means a playback invariant is violated and the data cannot be used safely without guessing. A warning means the data is usable with documented player behaviour. Info records a valid state that needs no action. Errors are therefore blocking and warnings are not.

### Normalization policy

`normalize_timestamps()` validates the raw transcription, applies only the permitted change, and validates the result again. The **only** permitted change is to expand a segment's start or end to contain its own words, and only when all of these hold:

1. The word lies outside the segment by at most `boundary_tolerance_seconds`.
2. The expanded segment would not overlap the previous segment (using its already-normalized end) or the next segment.
3. The expanded segment would not end after the processed audio.

Every expansion that is considered is recorded as a `NormalizationAction` with `applied`, `reason`, original and proposed values, and the discrepancy. Reasons are `within_boundary_tolerance` when applied, and `exceeds_boundary_tolerance`, `would_overlap_previous_segment`, `would_overlap_next_segment` or `would_exceed_audio_duration` when declined.

Guarantees:

- **Word timestamps are preferred.** They are never changed, because they drive highlighting and are the more precise signal; segment boundaries adapt to them.
- **Never silently modified:** nothing is clamped, reordered, discarded or invented. Warnings stay in the data.
- **The input is not mutated.** The models are immutable and the normalized result is a new object.
- **Deterministic and idempotent:** normalizing a normalized result records no actions (**verified** by tests).
- **Fail closed for playback:** if any error remains after normalization, no normalized result is produced.

### Tolerances

| `TimestampPolicy` field | Default | Justification |
| --- | --- | --- |
| `boundary_tolerance_seconds` | 1.0 s | Covers the alignment differences between Whisper's segment and word timing on real podcasts: up to 0.62 s across 25 episodes (3.9 h), where 0.25 s rejected 9 of them. The expansion only ever includes the segment's own words and is still declined if it would overlap a neighbouring segment or pass the end of the audio. Transcripts that passed at 0.25 s are unchanged, so the profile fingerprint is unchanged |
| `duration_tolerance_seconds` | 0.5 s | Whisper aligns to padded 30 s windows; a small overshoot does not affect playback |
| `overlap_tolerance_seconds` | 0.05 s | 2.5 × Whisper's 0.02 s timestamp resolution: about one frame of a highlight animation, imperceptible to a learner |

All tolerances must be finite and non-negative, and are configurable per call (`transcribe_audio(..., timestamp_policy=...)`). The boundary tolerance was raised from 0.25 s to 1.0 s after the first real podcast batch; the other defaults are still based on the initial samples.

### Raw versus normalized results

| Accessor | Content |
| --- | --- |
| `result.segments`, `result.words` | Raw AI-generated output, unchanged, for diagnostics |
| `result.timestamps.raw_report` | Issues found in the raw output |
| `result.timestamps.actions` | Every applied and declined normalization action |
| `result.timestamps.normalized_report` | Issues remaining after normalization (warnings only, or errors) |
| `result.timestamps.status` | `valid`, `valid_with_warnings`, `no_speech` or `invalid` |
| `result.normalized_segments` | Normalized segments, or `None` if errors remain |
| `result.playback_segments()` | Normalized segments for synchronized playback; raises `TimestampValidationError` if errors remain |

`transcribe_audio()` does not raise for timestamp errors, so the raw output and diagnostics are always available. Code that drives playback must use `playback_segments()`, which refuses unusable timestamps. Timestamps are validated against the duration of the **processed** 16 kHz audio, which is what the model received.

### Real inference result (Step 3.4A, measured)

The same pinned model and the same 59.536 s sample were run again through the full pipeline, with the network blocked and `HF_HUB_OFFLINE` unset:

| Check | Result |
| --- | --- |
| Raw report | One error: `word_outside_segment`, segment 3, word 0, 0.160 s |
| Normalization | One applied action: `expand_segment_start` on segment 3, 24.22 s → 24.06 s |
| Normalized report | No issues; status `valid` |
| Other segments | Boundaries unchanged |
| Text, word timestamps, word probabilities, window metrics | Identical to the raw output and to Step 3.3B |
| Safety | Zero network attempts; audio and model cache unchanged; temporary files removed |

## 9. Step 3.3C review findings

No Critical or High findings. No code changes were needed in Step 3.3C; the findings below were scheduled rather than fixed. L1–L3 were resolved in Step 3.4A, M2 in Step 3.5A, and M1, L4, L5 and L6 in Step 3.6A. Step 3.9.2 added benchmark-level tooling for M3 and M4, and Step 3.9.6E.2 resolved both in production.

| ID | Severity | Finding | Evidence | Planned handling |
| --- | --- | --- | --- | --- |
| M1 | Medium | A directory named like the repository ID relative to the working directory (for example `./mlx-community/whisper-small-mlx`) takes priority over the Hugging Face cache, so the **pinned revision is bypassed**. The result labels the model `local:whisper-small-mlx`, so it is not fully silent | Verified with a test directory | **Resolved (Step 3.6A):** separate repository (`model`, `revision`) and local (`model_path`) modes; repository IDs never consult the filesystem; regression test with a shadowing directory |
| M2 | Medium | Decoding-window metrics are stored per segment and can be mistaken for sentence confidence | Measured in Step 3.3B | **Resolved (Step 3.5A):** excluded from the public transcript format; internal diagnostics only |
| M3 | Medium | Weights are hash-verified at download but not at load time | Design review | **Resolved for registered models (Step 3.9.6E.2):** production verifies SHA-256 of `config.json` and weights against the shared registry before loading and fails closed, as benchmark workers have since Step 3.9.2 ([section 3](#3-model-revision-and-integrity)). Custom models are reported as `unverified`. Remaining: the verification-to-load race ([evaluation, section 17](whisper-benchmark-evaluation.md#17-prioritized-technical-debt)) |
| M4 | Medium | MLX keeps about 2.1 GiB of freed GPU buffers cached; long batches may hold large amounts of unified memory | Measured | **Resolved (Step 3.9.6E.2):** benchmarks showed retained cache growing to 5–7 GiB without a limit and staying near 1 GiB with 1024 MiB on 56.8-minute audio ([evaluation](whisper-benchmark-evaluation.md#10-bounded-cache-experiments)); production now applies a 1024 MiB limit and restores the previous value. Total memory is still unguarded (see section 11) |
| L1 | Low | A non-finite end time (`inf`) passes validation; `NaN` is rejected | Verified | **Resolved (Step 3.4A):** timestamps and probabilities must be finite (type invariant) |
| L2 | Low | Segments without words are accepted even though word timestamps are requested | Verified | **Resolved (Step 3.4A):** `segment_missing_words` error for speech text, `non_speech_segment` warning otherwise |
| L3 | Low | Words outside their segment's time range are not detected (observed once in real output) | Measured | **Resolved (Step 3.4A):** `word_outside_segment` error, normalized within tolerance; the real case is handled |
| L4 | Low | An optional import that fails with something other than `ImportError` (for example a broken native library) is not wrapped in `BackendUnavailableError`, so a raw exception reaches the caller | Verified with a simulated broken module | **Resolved (Step 3.6A):** `ImportError` and `OSError` are wrapped with path-free, actionable messages; programming defects, `KeyboardInterrupt` and `SystemExit` still propagate (tested) |
| L5 | Low | A `revision` passed together with a local model directory is ignored without a warning | Design review | **Resolved (Step 3.6A):** rejected with `BackendConfigurationError` (CLI exit code 2) |
| L6 | Low | The suggested download command always names `weights.npz`, which is wrong for custom models that only provide `weights.safetensors` | Design review | **Resolved (Step 3.6A):** exact files only for the pinned default; custom models get a repository download command and the list of required files, without guessing |

Verified as correct: offline-only loading during inference, use of the pinned revision when no local override exists, preservation of the original audio, removal of temporary audio on success and failure, rejection of malformed backend output, redaction of local paths from errors, and base-package isolation from optional dependencies.

## 10. Security and privacy summary

- **Local only:** all processing is local. No audio, transcript or metadata is uploaded; no paid AI APIs; no cloud resources.
- **Network:** only the explicit, user-initiated model download.
- **No model code:** no code from the model repository is executed.
- **Paths:** error messages and model identifiers contain file names, not full local paths.
- **Private data stays out of Git:** audio and diagnostic transcripts live in git-ignored `data/`, and model weights in the user's Hugging Face cache outside the repository.

## 11. Limitations

- **Limited samples:** sections 5–6 come from one 59.5 s clean, read-speech sample. The later benchmarks added a 6.6-minute episode and a 56.8-minute radio programme, on one Mac ([evaluation](whisper-benchmark-evaluation.md)). Noise, accents and other hardware are untested.
- **Limited accuracy measurement:** word error rates rest on 233 words of human-reviewed (not fully verified) reference; the 56.8-minute recording has no reference.
- **No memory or swap guard:** the cache limit does not cap total memory. A production smoke test of Medium coincided with 1,386 MiB of system swap growth (cause unverified). Resource protection is a prerequisite for batch ingestion ([evaluation, section 13](whisper-benchmark-evaluation.md#13-prerequisite-production-resource-protection)).
- **Whole-file memory use:** the entire preprocessed file is held in memory as float32 (about 230 MB per hour of audio, an estimate), and nothing is chunked or streamed.
- **Upstream package:** `mlx-whisper` 0.4.3 was released in August 2025 and depends on PyTorch, which is not used during transcription.
- **Linux:** transcription is unavailable on Linux. Since Step 3.8, CI runs the Python test suite on Linux with mocked backends; the real `mlx` test is skipped there.
- **Tolerances from one sample:** the timestamp tolerances are initial values informed by one real sample; the overlap tolerance has not been observed in real output at all.
- **Structural checks only:** timestamp validation checks structure (ordering, containment, duration), not whether a word was actually spoken at that time. A misrecognised word with plausible timing passes.
- **Text not checked against words:** segment text is not compared with its words; for example, a word split into two keeps both timings.
- **No partial normalized result:** any remaining error withholds the whole normalized result, even if only one segment is affected.
- **Simple speech heuristic:** the speech/non-speech distinction for segments without words checks only for letters or digits.

## 12. Planned improvements

| Step | Work |
| --- | --- |
| 3.4 | Done in Step 3.4A: timestamp validation and normalization (L1–L3) |
| 3.5 | Done in Step 3.5A: public transcript JSON schema (M2) |
| 3.6 | Done in Step 3.6A: production CLI with `transcribe` and `validate` (M1, L4–L6) |
| 3.8 | Done in Step 3.8: Linux CI validation of the Python package ([CI governance](ci-governance.md#3-python-quality-job)) |
| 3.9 | Step 3.9.2 done: benchmark harness (pinned, hash-verified models; timing, memory, timestamp and consistency metrics; WER/CER against human-verified references; MLX cache-limit experiment). Steps 3.9.3–3.9.6: benchmarks run ([evaluation](whisper-benchmark-evaluation.md)); Step 3.9.6E.2: Medium default, load-time verification (M3) and the 1024 MiB cache limit (M4) in production ([ADR 0006](adr/0006-whisper-model-selection-bounded-mlx-cache.md)). Next: production resource protection before batch ingestion |
