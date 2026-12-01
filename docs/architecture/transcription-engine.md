# Transcription Engine

This document describes the local speech recognition engine in `tools/audio-processor`: its architecture, model handling, the results of the first real inference (Step 3.3B) and the review findings (Step 3.3C).

> **Status:** implemented and validated on one short real recording. Accuracy, long-audio behaviour and memory scaling have **not** been benchmarked. Timestamp validation, the public transcript schema and a transcription CLI are planned (see [Planned improvements](#11-planned-improvements)). Related decisions: [ADR 0002 — Local AI processing](adr/0002-local-ai-processing.md). Usage details: [audio-processor README](../../tools/audio-processor/README.md#transcription).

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
    result["TranscriptionResult<br/>internal model"]
    cleanup["Temporary directory removed<br/>on success and failure"]

    input --> prepare --> preprocess --> backend --> validate --> result
    backend --> cleanup
```

| Component | Module | Responsibility |
| --- | --- | --- |
| `TranscriptionBackend` | `transcription.py` | `typing.Protocol`: `name`, `model_id`, `prepare()`, `transcribe(wav_path, options)` |
| `TranscriptionOptions` | `transcription.py` | Fixed by type to `language="da"`, `task="transcribe"`, `word_timestamps=True` |
| `transcribe_audio()` | `transcription.py` | Pipeline: prepare, preprocess, transcribe, wrap and redact errors, check language |
| `TranscriptionResult` | `transcription.py` | Internal result: segments (timing, text, decoding metrics) and words (text, start, end, probability). **Not** the public transcript schema |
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

| Property | Value |
| --- | --- |
| Repository | `mlx-community/whisper-small-mlx` (multilingual Whisper Small, float16) |
| Pinned revision | `45f3915923c7a79a5a5b5a7d909d39aeb0e5630e` |
| `config.json` | 266 bytes; git blob `df4c65c442a30e50034ee63422b31bde60c3d407`; `n_vocab` 51865 (multilingual) |
| `weights.npz` | 481,307,592 bytes; SHA-256 `55b6674c9b339702d486e2b1573839a66f8ec8f821ed2886993ef717a86b09f5` |

- **Pinning:** the default model always resolves to the pinned commit. A changed upload to the repository is never used silently (**verified**: the resolved snapshot directory equals the pinned revision).
- **Download check (verified):** after the Step 3.3B download, both files matched the hashes published by Hugging Face for that revision.
- **Not re-verified at runtime:** the backend checks that `config.json` and a weights file exist and that the model is multilingual, but does **not** re-hash the weights on each load. Integrity at load time relies on the local cache not being modified. See finding M3.
- **No code is executed from the model repository.** MLX Whisper reads only `config.json` and the weights file; there is no `trust_remote_code`, pickle or `torch.load` in its loading path (reviewed in the 0.4.3 source).

## 4. Explicit download and offline inference

Models are **never downloaded implicitly**:

1. Download once, explicitly (the only network step):

   ```bash
   uv sync --locked --extra mlx
   uv run --extra mlx hf download mlx-community/whisper-small-mlx \
     --revision 45f3915923c7a79a5a5b5a7d909d39aeb0e5630e config.json weights.npz
   ```

2. At run time the backend resolves the model with `snapshot_download(..., local_files_only=True)` and passes MLX Whisper a **local directory**. Given a repository ID instead, MLX Whisper would download the repository itself.
3. If the model is missing, `ModelNotAvailableError` states the exact download command. There is no fallback to another model.

**Verified offline behaviour:** in Step 3.3C a real transcription was run with `HF_HUB_OFFLINE` **unset** and every socket connection blocked and recorded. It made **zero network attempts**, used the pinned snapshot, left the Hugging Face cache unchanged, and reproduced the Step 3.3B output exactly. Deleting the model directory between `prepare()` and transcription produced `ModelNotAvailableError`, also without network access. No audio, transcript or metadata leaves the machine, and no paid API is used.

The model occupies about 460 MiB in the Hugging Face cache (**measured** free-space change). huggingface_hub 2.5 records the file in both its shared blob store and the repository folder, but on APFS the second entry is a copy-on-write clone, not a second physical copy.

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
- **Kept as is:** the anomaly is preserved in the result. Normalization and validation rules are planned for Step 3.4.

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

These fields are therefore window-level diagnostics. They must **not** be interpreted or displayed as independent per-sentence confidence. The public schema (Step 3.5) must either omit them or label them as window-level.

## 8. Step 3.3C review findings

No Critical or High findings. No code changes were needed; the findings below are scheduled rather than fixed.

| ID | Severity | Finding | Evidence | Planned handling |
| --- | --- | --- | --- | --- |
| M1 | Medium | A directory named like the repository ID relative to the working directory (for example `./mlx-community/whisper-small-mlx`) takes priority over the Hugging Face cache, so the **pinned revision is bypassed**. The result labels the model `local:whisper-small-mlx`, so it is not fully silent | Verified with a test directory | Separate local paths from repository IDs explicitly, e.g. a distinct parameter or a `./` prefix (Step 3.6 CLI design) |
| M2 | Medium | Decoding-window metrics are stored per segment and can be mistaken for sentence confidence | Measured in Step 3.3B | Omit or relabel in the public schema (Step 3.5) |
| M3 | Medium | Weights are hash-verified at download but not at load time | Design review | Optional integrity check against the pinned SHA-256 (Step 3.9 or later) |
| M4 | Medium | MLX keeps about 2.1 GiB of freed GPU buffers cached; long batches may hold large amounts of unified memory | Measured | Measure and set an MLX cache limit if needed (Step 3.9) |
| L1 | Low | A non-finite end time (`inf`) passes validation; `NaN` is rejected | Verified | Timestamp validation (Step 3.4) |
| L2 | Low | Segments without words are accepted even though word timestamps are requested | Verified | Timestamp validation (Step 3.4) |
| L3 | Low | Words outside their segment's time range are not detected (observed once in real output) | Measured | Timestamp validation (Step 3.4) |
| L4 | Low | An optional import that fails with something other than `ImportError` (for example a broken native library) is not wrapped in `BackendUnavailableError`, so a raw exception reaches the caller | Verified with a simulated broken module | Wrap in the transcription CLI (Step 3.6) |
| L5 | Low | A `revision` passed together with a local model directory is ignored without a warning | Design review | Reject or warn (Step 3.6) |
| L6 | Low | The suggested download command always names `weights.npz`, which is wrong for custom models that only provide `weights.safetensors` | Design review | Adjust with the CLI (Step 3.6) |

Verified as correct: offline-only loading during inference, use of the pinned revision when no local override exists, preservation of the original audio, removal of temporary audio on success and failure, rejection of malformed backend output, redaction of local paths from errors, and base-package isolation from optional dependencies.

## 9. Security and privacy summary

- **Local only:** all processing is local. No audio, transcript or metadata is uploaded; no paid AI APIs; no cloud resources.
- **Network:** only the explicit, user-initiated model download.
- **No model code:** no code from the model repository is executed.
- **Paths:** error messages and model identifiers contain file names, not full local paths.
- **Private data stays out of Git:** audio and diagnostic transcripts live in git-ignored `data/`, and model weights in the user's Hugging Face cache outside the repository.

## 10. Limitations

- **One short sample:** results come from one 59.5 s clean, read-speech sample. Conversational speech, noise, multiple speakers and long recordings are untested.
- **No accuracy measurement:** no reference transcripts, no word error rate.
- **Whole-file memory use:** the entire preprocessed file is held in memory as float32 (about 230 MB per hour of audio, an estimate), and nothing is chunked or streamed.
- **Upstream package:** `mlx-whisper` 0.4.3 was released in August 2025 and depends on PyTorch, which is not used during transcription.
- **Linux:** transcription is unavailable on Linux. CI does not yet run the Python test suite (Step 3.8).

## 11. Planned improvements

| Step | Work |
| --- | --- |
| 3.4 | Timestamp normalization and validation rules (L1–L3), with anomalies reported, not silently corrected |
| 3.5 | Public transcript JSON schema (M2) |
| 3.6 | Production transcription CLI (M1, L4–L6) |
| 3.8 | Linux CI validation of the Python package |
| 3.9 | Accuracy comparison against reference transcripts, long-audio performance, memory benchmarking and MLX cache limits (M3, M4) |
