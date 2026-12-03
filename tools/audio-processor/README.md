# Danish Audio Processor

Local Python pipeline for Danish Listening Studio. It normalizes Danish audio with FFmpeg, transcribes it with word-level timestamps, translates each segment to English and, in a later milestone, will upload the results through the Workers API. See [ADR 0002](../../docs/architecture/adr/0002-local-ai-processing.md) and the [architecture overview](../../docs/architecture/overview.md).

> **Status:** audio inspection and preprocessing are implemented. A transcription engine with an optional MLX Whisper backend is integrated. By default it uses Whisper Medium at a pinned, hash-verified revision with a 1024 MiB MLX cache limit, chosen from local benchmarks ([evaluation](../../docs/architecture/whisper-benchmark-evaluation.md), [ADR 0006](../../docs/architecture/adr/0006-whisper-model-selection-bounded-mlx-cache.md)). **No model is bundled**: it must be downloaded explicitly. Accuracy has been measured on 233 human-reviewed words only. The `transcribe` command produces versioned public transcript JSON, and `validate` checks transcript files ([CLI runbook](../../docs/runbooks/audio-processor-cli.md)). `translate` adds English translations with the pinned, hash-verified OPUS-MT model, and `batch` turns folders of audio into bilingual lessons under memory and swap protection, idempotently and resumably ([bilingual batch runbook](../../docs/runbooks/bilingual-batch.md), [ADR 0007](../../docs/architecture/adr/0007-local-translation-and-guarded-batch.md)). All processing is local. Audio and transcripts leave the machine only through the explicit `upload` command, which sends completed lessons to the project's own private, Access-protected API ([deployment runbook](../../docs/runbooks/cloudflare-deployment.md#6-upload-processed-lessons)).

| Item | Value |
| --- | --- |
| Distribution name | `danish-audio-processor` |
| Import package | `audio_processor` |
| Console command | `audio-processor` |
| Python | 3.12 (`>=3.12,<3.13`; patch version pinned in `.python-version`) |
| Build backend | Hatchling |
| Environment and lockfile | uv (`uv.lock`) |

## Requirements

- [uv](https://docs.astral.sh/uv/). uv installs the pinned Python version automatically if it is missing.
- **FFmpeg**, which provides both `ffmpeg` and `ffprobe`, on `PATH`. For example `brew install ffmpeg` on macOS or `sudo apt-get install ffmpeg` on Debian/Ubuntu. FFmpeg is an external system tool, not a Python dependency.
- macOS ARM64 or Linux for the base package (inspection and preprocessing).
- **Optional, for transcription:** macOS on Apple Silicon (arm64) with the `mlx` extra and a locally downloaded Whisper model. See [Transcription](#transcription).

## Setup

Run all commands from `tools/audio-processor/`.

```bash
uv sync --locked          # create .venv with runtime and development dependencies from uv.lock
ffmpeg -version && ffprobe -version   # confirm FFmpeg is available
```

`--locked` fails if `uv.lock` is out of date with `pyproject.toml`, so environments are reproducible.

## Usage

```bash
uv run --locked audio-processor --help
uv run --locked audio-processor --version
```

### Inspect audio metadata

```bash
uv run --locked audio-processor inspect "../../data/audio/episode 01.mp3"
uv run --locked audio-processor inspect --json ../../data/audio/episode-01.m4a
```

Example output:

```text
File: episode 01.mp3
Format:        mp3
Codec:         mp3
Duration:      2.000 s
Sample rate:   44100 Hz
Channels:      2
Sample format: fltp
Bit rate:      128000 bit/s
Audio streams: 1
```

### Preprocess for speech recognition

```bash
uv run --locked audio-processor preprocess "../../data/audio/episode 01.mp3" \
  --output "../../data/audio/episode 01.16k.wav"
```

```text
Converted episode 01.mp3 -> ../../data/audio/episode 01.16k.wav (16000 Hz, 1 channel, pcm_s16le, 2.000 s)
```

### Transcribe and validate

Transcription needs Apple Silicon, the `mlx` extra and a downloaded model (see [Transcription](#transcription)):

```bash
uv run --locked --extra mlx audio-processor transcribe "../../data/audio/episode 01.mp3" \
  --output "../../data/transcripts/episode 01.json"
uv run --locked --extra mlx audio-processor transcribe episode.wav -o episode.json --json --quiet
uv run --locked audio-processor validate "../../data/transcripts/episode 01.json"
```

Output format (values vary by recording):

```text
Transcribed episode 01.mp3 -> episode 01.json
  Schema version:   1.0.0
  Transcript ID:    <uuid>
  Segments / words: <segments> / <words>
  Audio duration:   <seconds> s
  Timestamps:       valid (<n> boundary adjustment(s), <n> warning(s))
  Model:            mlx-whisper, mlx-community/whisper-medium-mlx @ 7fc08c4eac4c
  Model integrity:  verified (medium)
  MLX cache limit:  1024 MiB
  Processing time:  <seconds> s
Word probabilities are model confidence, not measured accuracy.
```

- **`transcribe`:**
  - Model options: `--model medium|small|owner/name`, `--model-revision REV`, `--model-path DIR` (exclusive with the other two). See [Model configuration](#model-configuration).
  - Cache options: `--mlx-cache-limit-mib MIB` (default 1024) or `--no-mlx-cache-limit` (not both).
  - Other options: `--transcript-id UUID`, `--backend mlx-whisper`, `--quiet` and `--json`.
  - Output: the output file is published atomically and never overwritten.
  - `--json`: stdout carries exactly one JSON summary; progress and errors go to stderr.
- **`validate`:** checks a transcript with the Python contract implementation, including timestamp relationships. The contract tests keep that implementation consistent with the canonical JSON Schema.

Full option reference, summary format and troubleshooting: [Audio processor CLI runbook](../../docs/runbooks/audio-processor-cli.md).

### Translate and batch

Translation needs the `translate` extra and the explicitly downloaded OPUS-MT model ([runbook, section 2](../../docs/runbooks/bilingual-batch.md#2-explicit-model-downloads-once)):

```bash
uv sync --locked --extra mlx --extra translate
uv run --locked --extra translate audio-processor translate lesson.da.json -o lesson.json
uv run --locked --extra mlx --extra translate audio-processor batch ../../data/audio \
  -o ../../data/transcripts
```

- **`translate`:** adds `translations.en` to every speech segment. Danish text, timestamps and words are unchanged.
- **`batch`:**
  - Writes `lessons/<lesson_id>/<profile fingerprint>/` (Danish transcript, bilingual transcript, manifest) and a report in `reports/`. A different model or configuration gets its own profile and never reuses old outputs.
  - Lessons are keyed by the audio's SHA-256, so completed lessons are skipped and an interrupted batch resumes.
  - Each stage runs in a supervised, offline child process. Memory pressure, swap growth, disk space and a timeout are checked.
  - The manifest records quality warnings: long gaps, sparse segments and zero-duration words.
  - Exit codes: 0 completed, 1 failures or resource stop, 130 interrupted.

Details: [Bilingual batch runbook](../../docs/runbooks/bilingual-batch.md).

### Upload to the API

```bash
export DLS_API_URL=https://<app hostname>
export DLS_ACCESS_CLIENT_ID=… DLS_ACCESS_CLIENT_SECRET=…   # Access service token, never in files
uv run --locked audio-processor upload ../../data/audio -o ../../data/transcripts --podcast "Name"
```

- Uploads only lessons that `batch` completed for the selected processing profile (same `--model` and `--translation-model-path`) and that still match their manifest hashes.
- Protocol: health check, register, audio, transcript, complete. Every step is idempotent, so a rerun resumes and skips finished lessons.
- Retries network errors, 408, 425, 429 and 5xx up to 4 attempts with backoff; never follows redirects (an Access login redirect is a credential error).
- Requires HTTPS except for loopback addresses. Uses the standard library only. Writes `reports/upload-<time>-<id>.json`; exit 1 if any file failed or was not processed, 130 if interrupted.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | Processing or validation error (message printed to stderr as `Error: ...`) |
| `2` | Invalid command-line usage (including incompatible model options), or no command given (help is shown) |
| `130` | `transcribe` interrupted with Ctrl-C; temporary files removed, nothing published |

### Python interface

```python
from pathlib import Path

from audio_processor.preprocessing import preprocess_audio, probe_audio

metadata = probe_audio(Path("episode.mp3"))
result = preprocess_audio(Path("episode.mp3"), Path("episode.16k.wav"))
assert result.output.is_speech_recognition_ready
# result.output_path is ready to pass to the transcription step.
```

All errors derive from `audio_processor.errors.AudioProcessingError`.

## Supported formats

| Extension | Typical content | Container reported by FFprobe |
| --- | --- | --- |
| `.mp3` | MPEG Layer III | `mp3` |
| `.wav` | PCM WAV | `wav` |
| `.m4a` | AAC (or ALAC) in MP4 | `mov,mp4,m4a,3gp,3g2,mj2` |
| `.aac` | Raw AAC (ADTS) | `aac` |
| `.flac` | FLAC | `flac` |

Extensions are matched case-insensitively. Both the extension and the actual container detected by FFprobe must be supported. The first audio stream is used; any other streams are ignored.

## Preprocessing requirements

The output always has this format, which is the input expected by Whisper-style speech recognition:

| Property | Value |
| --- | --- |
| Container | WAV |
| Encoding | Signed 16-bit little-endian PCM (`pcm_s16le`) |
| Sample rate | 16 000 Hz |
| Channels | 1 (mono; stereo is downmixed) |
| Metadata tags | Not copied |

Rules:

- **The input file is never modified.** It is only read.
- **The output must end in `.wav`, its directory must exist, and the file must not exist.** Delete or rename an old output first.
- FFmpeg writes to a temporary hidden file (`.<name>.<random>.partial.wav`) in the output directory. The file is checked with FFprobe for format, codec, sample rate, channels and duration.
- **Publication uses an atomic hard link.** The validated file is then published by creating a hard link at the output path. The operating system refuses to create the link if anything already exists there, even a file created by another process during conversion, or a symbolic link. So an existing file at the output path is never overwritten.
- **File system requirement:** the output directory must be on a file system that supports hard links, such as APFS, HFS+, ext4, XFS or Btrfs. Some file systems do not: FAT32 and exFAT (common on USB drives and SD cards), and some network shares and cloud-synced folders. There, preprocessing **fails closed** with `Output file could not be published safely`. No output file is created, nothing at the output path is changed, and the temporary file is removed. There is deliberately no fallback to rename or copy, because those operations could replace a file created at the output path in the meantime.
- Temporary files are removed on every failure.
- **Duration check:** the output duration must match the input within 0.5 s or 2%, whichever is larger. For raw AAC (`.aac`), FFprobe can only estimate the input duration from the bit rate, so this comparison is skipped and `inspect` labels the duration as estimated.
- **Timeouts:** FFprobe 30 s per call; FFmpeg conversion `max(120 s, audio duration)`.

## Transcription

Design, model integrity, measured performance from the first real Danish inference, and review findings are documented in [Transcription engine](../../docs/architecture/transcription-engine.md).

### Architecture

```text
input audio ──► preprocess_audio() ──► temporary 16 kHz mono PCM WAV ──► TranscriptionBackend ──► TranscriptionResult
                (FFmpeg, validated)     (private temp dir, always removed)   (e.g. MlxWhisperBackend)   (typed, validated)
```

- `audio_processor.transcription` is backend-independent:
  - `TranscriptionBackend` is a `typing.Protocol` with `name`, `model_id`, `prepare()` and `transcribe()`.
  - `TranscriptionOptions` is fixed to `language="da"`, `task="transcribe"` (never translate) and `word_timestamps=True`.
  - `transcribe_audio()` runs the pipeline and returns the result models.
- `audio_processor.mlx_backend.MlxWhisperBackend` adapts [MLX Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper). It imports `mlx_whisper`, `huggingface_hub` and `numpy` lazily, so the base package never needs them.
- **Pipeline order:**
  1. `prepare()` checks the platform, dependencies and local model files *before* any audio is converted.
  2. Audio is preprocessed into a private temporary directory, which is removed after success or failure.
  3. The backend receives the validated WAV as samples, so MLX Whisper never runs FFmpeg on the original file.
- **Result:** `TranscriptionResult` keeps segment timing, text and quality fields (`avg_logprob`, `no_speech_probability`, `compression_ratio`, `temperature`) and word-level `text`, `start`, `end` and `probability`. It is an *internal* model; the public transcript JSON schema is defined in a later step.

```python
from pathlib import Path

from audio_processor.mlx_backend import MlxWhisperBackend
from audio_processor.transcription import transcribe_audio

result = transcribe_audio(Path("episode.mp3"), MlxWhisperBackend())
print(result.timestamps.status)  # valid, valid_with_warnings, no_speech or invalid
for segment in result.playback_segments():  # raises TimestampValidationError if unusable
    for word in segment.words:
        print(f"{word.start:6.2f}-{word.end:6.2f} {word.text}")
```

From the command line, use `audio-processor transcribe` (above).

### Timestamp validation and normalization

Every transcription is checked by a backend-independent timestamp layer (`audio_processor.timestamps`) before it is returned. The full policy is in [Transcription engine, section 8](../../docs/architecture/transcription-engine.md#8-timestamp-validation-and-normalization).

- **Invariants:**
  - Every timestamp and probability must be finite. Timestamps must not be negative; `end >= start`; probabilities must be in [0, 1]. Backend output that breaks these is rejected as `TranscriptionOutputError`.
  - Segments and words must be in order, without significant overlap, inside the processed audio duration, and every word must lie inside its segment.
- **Errors versus warnings:**
  - Errors violate a playback invariant: out-of-order items, overlaps above tolerance, a word outside its segment, a speech segment without words, text without segments, or a timestamp well beyond the audio. If any remain after normalization, `result.playback_segments()` raises `TimestampValidationError` and `result.normalized_segments` is `None`.
  - Warnings are usable as-is with documented player behaviour: minor overlaps, zero-duration words or segments, non-speech segments, a small overshoot of the audio end.
- **Silence:** an empty transcript with no text is valid silence (`no_speech`). Text without timed segments, or a speech segment without words, is malformed. Missing words or timestamps are never invented.
- **Normalization:** the only change ever made is expanding a segment boundary to include one of its own words that lies outside it by at most 0.25 s, when that creates no new overlap and stays within the audio. Word timestamps are never changed; nothing is clamped, reordered or dropped. Every applied or declined action is recorded in `result.timestamps.actions`.
- **Raw versus normalized:**
  - `result.segments` is the unchanged raw output, kept for diagnostics.
  - `result.timestamps` holds the raw report, the actions and the normalized report.
  - `result.playback_segments()` returns the normalized segments.
- **Tolerances** (`TimestampPolicy`, configurable via `transcribe_audio(..., timestamp_policy=...)`): boundary 0.25 s, audio duration 0.5 s, overlap 0.05 s.

### Public transcript export

`audio_processor.public_transcript` converts a result into the versioned public JSON format defined by the canonical schema [packages/shared/schemas/transcript.v1.schema.json](../../packages/shared/schemas/transcript.v1.schema.json). See [Transcript data contract](../../docs/architecture/transcript-data-contract.md).

```python
from audio_processor.public_transcript import dumps, export_transcript, loads

transcript = export_transcript(result)  # fails if timestamps are unusable for playback
text = dumps(transcript)  # deterministic JSON
same = loads(text)  # parses and fully validates; rejects unsupported versions and NaN
```

- **What's exported:** only normalized playback segments, as integer milliseconds (half-up rounding of the decimal value), with text and word probabilities preserved exactly.
- **What's not:** paths, file names, timestamp diagnostics and Whisper decoding-window metrics (`avg_logprob`, `no_speech_probability`, `compression_ratio`, `temperature`).
- **`transcript_id`:** is supplied by the caller, or derived from the content (UUID version 5), so it is stable across repeated exports.
- **Probability:** word `probability` is model confidence, not measured accuracy.

### Supported platforms

| Platform | Inspection and preprocessing | MLX Whisper transcription |
| --- | --- | --- |
| macOS, Apple Silicon (arm64) | Yes | Yes, with the `mlx` extra and a local model |
| macOS, Intel or Rosetta Python | Yes | No (`BackendUnavailableError`) |
| Linux (x86_64, aarch64), including CI | Yes | No. The `mlx` extra installs nothing on Linux because of platform markers |

### Installing the optional backend

```bash
uv sync --locked --extra mlx      # Apple Silicon only; adds about 1.1 GB to .venv
```

The extra pins `mlx-whisper>=0.4.3,<0.5`, plus `huggingface-hub` and `numpy`, all limited to `sys_platform == 'darwin' and platform_machine == 'arm64'`. `mlx-whisper` itself requires PyTorch (571 MB installed), numba, llvmlite and scipy. PyTorch is installed but not imported during transcription. A plain `uv sync --locked` removes the extra again.

### Model configuration

Production models are defined once, with their pinned revisions and SHA-256 checksums, in the shared registry `src/audio_processor/model_registry.py`, which the benchmark harness also uses.

| Alias | Role | Repository and pinned revision | Files used |
| --- | --- | --- | --- |
| `medium` | **Default** | [`mlx-community/whisper-medium-mlx`](https://huggingface.co/mlx-community/whisper-medium-mlx) @ `7fc08c4eac4c316526498f147dfdee6f6303f975` | `config.json` (268 bytes), `weights.npz` (1,524,924,912 bytes, about 1.42 GiB) |
| `small` | Fallback, only when selected explicitly | [`mlx-community/whisper-small-mlx`](https://huggingface.co/mlx-community/whisper-small-mlx) @ `45f3915923c7a79a5a5b5a7d909d39aeb0e5630e` | `config.json` (266 bytes), `weights.npz` (481,307,592 bytes, about 459 MiB) |

Both are multilingual Whisper models (`n_vocab` 51865) in float16. The registry's `large-v3-turbo` and `large-v3` aliases are reserved for benchmarking and are rejected by `transcribe`.

| Selection (CLI) | Model used | Integrity |
| --- | --- | --- |
| no model options | `medium` at its pinned revision | `verified` |
| `--model medium` or `--model small` | that model at its pinned revision | `verified` |
| `--model <registered repository>` | its pinned revision | `verified` |
| `--model <registered repository> --model-revision <pinned commit>` | the pinned revision | `verified` |
| `--model <registered repository> --model-revision R` (other `R`) | revision `R` | `unverified` |
| `--model-revision R` alone | the default model (`medium`) at `R` | `verified` if `R` is its pinned commit, otherwise `unverified` |
| `--model owner/name [--model-revision R]` | a custom repository at `R`, or its cached `main` | `unverified` |
| `--model-path DIR` | the local directory | `unverified` |

- **Integrity verification:** a registered model at its pinned revision is verified by SHA-256 (contents of `config.json` and the weights file, plus sizes and the Whisper configuration) **before it is loaded**. A missing file, an unexpected second weights file, or a size or checksum mismatch fails closed with `ModelNotAvailableError` or `ModelIntegrityError`. Verification reads the whole weights file (about 0.6 s for Medium when it is in the operating system's file cache).
- **Custom models** have no trusted checksums. They remain supported and are reported as `unverified` in the JSON summary, the human-readable summary and a stderr warning (suppressed by `--quiet`).
- **Repository mode** (`--model owner/name`, `--model-revision`): resolved only from the local Hugging Face cache; a local directory with the same name is never used instead. For a cached `main`, the resolved commit is recorded in the transcript.
- **Local mode** (`--model-path`): the directory must contain `config.json` and `weights.safetensors` or `weights.npz`. Combining it with `--model` or `--model-revision` is rejected (exit code 2), never ignored.
- **Rejected combinations (exit code 2):** an unknown or benchmark-only alias; an alias together with `--model-revision`; `--model-revision` alone with the pinned revision of another registered model (for example Small's commit; use `--model small`).
- **English-only models** (`.en`, `n_vocab` 51864) are rejected because Danish needs a multilingual model.
- **No fallback:** if the requested model is unavailable or fails verification, the run fails. Small is **never** used automatically when Medium fails.
- **Python API:** `MlxWhisperBackend(model=..., revision=..., model_path=..., mlx_cache_limit_mib=...)` follows the same rules; `backend.provenance` reports the alias, integrity status and cache configuration without local paths.

**Compatibility with earlier versions:**

- The default changed from Small to Medium. Download Medium (below), or pass `--model small` to keep using Small.
- A registered repository given without a revision (for example `--model mlx-community/whisper-medium-mlx`) now uses its pinned revision instead of the cached `main`. Pass `--model-revision main` for the previous behaviour; the run is then reported as `unverified`.
- `--model-revision R` alone still applies to the default model, which is now Medium.

### MLX cache limit

During inference the MLX buffer-cache limit is set to **1024 MiB** by default. Benchmarks on a 16 GiB M3 showed that this keeps retained cache near 1 GiB on 57-minute audio without swap growth. For Small on 6.6-minute audio it added 0.7% (warm) to 5.2% (cold) to the run time ([evaluation, section 10](../../docs/architecture/whisper-benchmark-evaluation.md#10-bounded-cache-experiments)). The limit bounds only the retained cache, **not** total process memory: peak MLX memory still grows with audio length.

- `--mlx-cache-limit-mib MIB` sets another limit (1 to 65536). `--no-mlx-cache-limit` leaves the existing MLX setting unchanged. That is MLX's own default (about the device memory limit) unless other code in the process changed it, so it does **not** guarantee an unlimited cache. The two options cannot be combined (exit code 2).
- The limit is applied immediately before inference, and the previous limit is restored afterwards: after success, after errors and after Ctrl-C.
- **Process-global setting:** MLX has one cache limit per process. Production transcriptions in one process are serialized by a lock, so concurrent calls cannot change each other's limit. Unrelated MLX code running in the same process at the same time is not coordinated: it can see the configured limit, or change it, while a transcription runs.

### Model download and cache management

Models are **never downloaded automatically**. The backend resolves models with `local_files_only=True` and passes MLX Whisper a local directory, because given a repository ID MLX Whisper would otherwise download it itself. Download the default model once, explicitly, and the fallback if you want it:

```bash
uv sync --locked --extra mlx
# Default: Medium (about 1.42 GiB)
uv run --extra mlx hf download mlx-community/whisper-medium-mlx \
  --revision 7fc08c4eac4c316526498f147dfdee6f6303f975 config.json weights.npz
# Optional fallback: Small (about 460 MiB)
uv run --extra mlx hf download mlx-community/whisper-small-mlx \
  --revision 45f3915923c7a79a5a5b5a7d909d39aeb0e5630e config.json weights.npz
```

- **Cache location:** the Hugging Face cache, `~/.cache/huggingface/hub` by default. Override it with `HF_HOME` or `HF_HUB_CACHE`.
- **Inspect and remove cached models:** `uv run --extra mlx hf cache ls` and `uv run --extra mlx hf cache rm <repo>`, or delete the `models--mlx-community--whisper-<name>-mlx` directory.
- **No code is run from the model:** only `config.json` and the weights file are read. No repository code is executed and there is no `trust_remote_code`.

### Offline processing

After the one-time model download, transcription works fully offline. Setting `HF_HUB_OFFLINE=1` is optional extra protection; the backend already never contacts the network. No audio, metadata or transcript leaves the machine, and no paid AI APIs are used.

### Transcription errors

| Error | Cause | Fix |
| --- | --- | --- |
| `BackendUnavailableError: MLX Whisper requires macOS on Apple Silicon` | Linux, Intel Mac or Rosetta Python | Run on Apple Silicon with a native arm64 Python |
| `BackendUnavailableError: Optional dependency 'mlx_whisper' is not installed` | The `mlx` extra is not installed | `uv sync --locked --extra mlx` |
| `ModelNotAvailableError: ... not available in the local Hugging Face cache` | The model was never downloaded, or a different revision is cached | Run the download command printed in the message |
| `ModelNotAvailableError: ... has no config.json / weights file / invalid config.json` | Incomplete or corrupted model directory | Delete the cached model and download it again |
| `ModelNotAvailableError: ... is English-only` | A `.en` model was configured | Use a multilingual model |
| `ModelIntegrityError: ... has SHA-256 ..., expected ... Refusing to load it` / `has N bytes, expected M` / `has an unexpected weights.safetensors` | A registered model's cached files are corrupted, replaced or incomplete | Delete the cached model and download the pinned files again (command above). Nothing was loaded and no other model was used |
| `UntrustedModelError` (CLI: `Invalid value for --model`) | Unknown alias, or a benchmark-only alias (`large-v3`, `large-v3-turbo`) | Use `medium` or `small`, or a repository ID (reported as unverified) |
| `BackendUnavailableError: Could not apply the MLX cache limit` / `does not provide set_cache_limit` | The installed MLX is broken or does not match `uv.lock` | `uv sync --locked --extra mlx`; `--no-mlx-cache-limit` skips the setting |
| `InferenceError` | MLX Whisper failed, for example due to insufficient memory | Close other memory-heavy apps; retry; report if it persists |
| `TranscriptionOutputError` | The backend returned an unexpected structure or language, or a non-finite or negative timestamp (the message names the field) | Check the installed `mlx-whisper` version matches `uv.lock`; report the named field |
| `TimestampValidationError` (from `playback_segments()`) | Timestamps violate playback invariants that normalization may not fix | Inspect `result.timestamps.normalized_report.errors` and `result.timestamps.actions`; the raw output stays in `result.segments` |

### Known limitations

- **Limited real validation:** real inference has been benchmarked on one Mac with three recordings (59.5 s to 56.8 min), and accuracy rests on 233 human-reviewed words ([Whisper benchmark evaluation](../../docs/architecture/whisper-benchmark-evaluation.md)). Automated tests use mocked backends and never load model weights.
- **Open transcript-quality risks:** a suspected, unverified omission of about 25 s by Medium in the 56.8-minute recording; about 3.6% zero-duration words in long audio; and outputs that can differ between processes ([evaluation, section 17](../../docs/architecture/whisper-benchmark-evaluation.md#17-prioritized-technical-debt)).
- **Window-level metrics:** `avg_logprob`, `no_speech_probability` and `compression_ratio` are per 30-second decoding window and repeat across segments; they are not per-sentence confidence. Word `probability` is model confidence, not accuracy.
- **Whole-file processing:** the entire preprocessed file is loaded into memory as float32 samples (about 230 MB per hour of audio, plus short-lived conversion copies and the model itself), and nothing is streamed or chunked.
- **Machine-generated timing:** word timestamps come from Whisper's alignment and can be imprecise; `probability` values are model confidences, not accuracy guarantees.
- **Timestamp tolerances:** the defaults are initial values based on one real sample. Validation checks timing structure, not whether a word was actually spoken at that time.
- **Fixed options:** decoding settings such as temperature fallback and beam size use MLX Whisper's defaults and are not configurable yet.
- **Process-global MLX cache limit:** see [MLX cache limit](#mlx-cache-limit). Unrelated MLX code in the same process is not coordinated with transcription.
- **Verification on every run:** registered models are hashed each time a backend is prepared. There is no cached verification result yet.
- **Memory and swap guard in `batch` only:** `batch` runs every model stage in a supervised process with preflight, memory-pressure, swap-growth, disk and timeout limits ([runbook, section 5](../../docs/runbooks/bilingual-batch.md#5-resource-protection)). The single-file `transcribe` and `translate` commands are not guarded.
- **Translation:** segment-level only (no word alignment between languages). Quality on this project's audio has been checked only on a small sample. Translations must be attributed to OPUS-MT (CC-BY-4.0).
- **Large dependency set:** `mlx-whisper` 0.4.3 was released in August 2025 and depends on PyTorch, which makes the extra large.

### Benchmarking

`python -m audio_processor.benchmark` compares pinned, hash-verified MLX Whisper models on one audio file: timing, real-time factor, memory, timestamp validity, output consistency, and WER/CER against an optional human-verified reference. It runs offline and sequentially, never downloads models, enforces disk, memory-pressure and timeout limits, and writes private JSON reports to the git-ignored `data/benchmarks/`. It does not change production transcription. See the [Whisper benchmark runbook](../../docs/runbooks/whisper-benchmark.md) for usage and the [Whisper benchmark evaluation](../../docs/architecture/whisper-benchmark-evaluation.md) for the results.

```bash
uv sync --locked --extra mlx
uv run python -m audio_processor.benchmark verify --model small
uv run python -m audio_processor.benchmark run --audio ../../data/audio/sample.m4a \
  --model small --output-dir ../../data/benchmarks
```

## Troubleshooting

| Error message | Cause | Fix |
| --- | --- | --- |
| `ffmpeg was not found on PATH` / `ffprobe was not found on PATH` | FFmpeg is not installed, or not on `PATH` for this shell | Install FFmpeg and confirm with `ffmpeg -version` and `ffprobe -version` |
| `Input file not found` / `Input is not a regular file` | Wrong path, or the path is a directory | Check the path; quote paths containing spaces |
| `unsupported file type. Supported extensions: ...` | The extension is not in the supported list | Convert the file to a supported format first |
| `container format '...' is not supported` | The content does not match a supported format, for example an Ogg file renamed to `.mp3` | Use the correct extension or convert the file |
| `could not read audio (...)` | The file is corrupted, truncated, empty or not audio | Re-download or re-export the audio; try `ffprobe <file>` for details |
| `no audio stream found` | The file contains no audio track | Use a file that contains audio |
| `audio metadata is missing or invalid (...)` | FFprobe could not determine the duration, sample rate, channels or codec | Re-encode the file, for example `ffmpeg -i in.ext -c:a flac out.flac` |
| `Output file already exists and will not be overwritten` | The output path is already taken | Choose a new name or remove the old file |
| `Output directory does not exist` | The output's parent folder is missing | Create the directory first |
| `Output file could not be published safely: ... does not support hard links` | The output directory is on a file system without hard links (for example exFAT, FAT32, some network or cloud-synced folders) | Write the output to a local folder on APFS, ext4 or similar (for example the repository's `data/audio/`), then copy it elsewhere if needed |
| `Output file could not be published safely: ... (EACCES)` or another code | The hard link could not be created for another reason, such as permissions | Check write permission on the output directory; no output was created |
| `did not finish within ... seconds` | FFmpeg/FFprobe hung or the file is very large | Check the file with `ffprobe`; retry; report if it persists |
| `FFmpeg could not convert ...` / `Converted output ... is invalid` | Decoding failed part-way, or the output failed validation | Check the input with `ffprobe`; re-encode the input |

Error messages include file names only, never full local paths.

## Development

```bash
uv run --locked ruff check .                 # lint
uv run --locked ruff format --check .        # formatting check (drop --check to format)
uv run --locked mypy src tests               # strict type checking
uv run --locked pytest --cov=audio_processor --cov-report=term-missing --cov-fail-under=90
uv build                                     # build sdist and wheel into dist/
```

Test selection with markers (a plain `pytest` run always selects everything):

```bash
uv run --locked pytest -m "not ffmpeg and not subprocess and not mlx and not translate"  # fast unit tests
uv run --locked pytest -m "ffmpeg or subprocess or contract"            # integration and contract
uv run --locked pytest -m security                                      # security regressions
AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 uv run --locked pytest                 # fail if FFmpeg is missing (CI)
```

- **No stored fixtures:** tests that need FFmpeg (marker `ffmpeg`) generate short synthetic sine-tone audio in pytest's temporary directories. They are skipped when FFmpeg is missing, unless `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1` is set, which turns that into an error. No audio fixtures are stored in the repository.
- **Mocked failure scenarios:** they use mocked subprocess responses and run without FFmpeg.
- **Transcription tests:** they use mocked backends and fake `mlx_whisper`, `huggingface_hub` and `numpy` modules, so they need no model weights, GPU or network access, and run on Linux. One test (marker `mlx`) imports the real MLX Whisper package; it runs only when the `mlx` extra is installed on Apple Silicon. Translation tests use fake `torch`, `transformers` and `sentencepiece` modules. Two tests (marker `translate`) build and run a tiny, randomly initialized Marian model with the real libraries; they need the `translate` extra on Apple Silicon. Batch tests run a scripted fake worker as a real child process.
- **Session safeguards:**
  - Hugging Face access is offline and redirected to an empty temporary cache.
  - In-process network access is blocked.
  - Writes into the repository, and leaked environment or working-directory changes, fail the run.

Markers, isolation guarantees and mutation-testing results: [Testing strategy](../../docs/architecture/testing-strategy.md).

### Continuous integration

Every pull request to `main` and every push to `main` runs the **Python Quality** job in GitHub Actions on `ubuntu-24.04`. It is a dependency of the required `CI Quality Gate`, so a failure blocks merging. The job runs the commands above with `--locked`, in this order:

1. `uv lock --check`, `uv sync --locked`
2. `ruff check .`, `ruff format --check .`, `mypy src tests`
3. `pytest` with `AUDIO_PROCESSOR_REQUIRE_FFMPEG=1`, coverage ≥ 90%, and JUnit and coverage XML in `test-results/`
4. `uv build`, then `audio-processor --version` and `audio-processor validate` from the installed wheel

Differences from a local run:

- CI uses Python 3.12.13 and a **pinned, SHA-256-verified static FFmpeg 9.1** build, not a Homebrew or APT FFmpeg.
- The `mlx` test, the two `translate` tests and two macOS-only system-probe tests are skipped on Linux (5 expected skips).
- The JUnit and coverage reports are uploaded as the `python-test-reports` artifact for 7 days, including when tests fail.

Typical duration is 30–35 s. Details: [CI governance](../../docs/architecture/ci-governance.md#3-python-quality-job). Troubleshooting: [CI runbook, section 10](../../docs/runbooks/ci-troubleshooting.md#10-python-quality-failures).

## Dependencies

- **Runtime** (`[project.dependencies]`): Pydantic, Typer.
- **Development** (`[dependency-groups].dev`, installed by `uv sync` by default): pytest, pytest-cov, Ruff, mypy, and `jsonschema` with `types-jsonschema` (a standards-compliant Draft 2020-12 validator, used only by the contract tests).
- **Optional** (`[project.optional-dependencies].mlx`, Apple Silicon only): `mlx-whisper`, `huggingface-hub`, `numpy`.
- **Optional** (`[project.optional-dependencies].translate`, Apple Silicon only): `transformers` (Marian model and tokenizer), `sentencepiece` (the model's tokenizer) and `torch` (inference on MPS or CPU, already required by `mlx-whisper`).
- **System:** FFmpeg (`ffmpeg`, `ffprobe`).

`pyproject.toml` declares compatible version ranges; `uv.lock` records the exact resolved versions for all supported platforms. To change dependencies:

```bash
uv add "<package>>=X.Y,<X+1"            # runtime dependency
uv add --group dev "<package>>=X.Y,<X+1" # development dependency
uv lock --check                          # verify the lockfile is current
```

New dependencies must be justified in the pull request (see [CONTRIBUTING.md](../../CONTRIBUTING.md#dependency-management)).

## Layout

```text
tools/audio-processor/
├── pyproject.toml
├── uv.lock
├── .python-version
├── src/audio_processor/
│   ├── __init__.py        # version from package metadata
│   ├── __main__.py        # python -m audio_processor
│   ├── cli.py             # Typer application: inspect, preprocess, transcribe, validate, translate, batch, upload
│   ├── errors.py          # exception hierarchy
│   ├── ffmpeg.py          # safe FFmpeg/FFprobe invocation, path redaction
│   ├── models.py          # Pydantic metadata models
│   ├── preprocessing.py   # probe_audio(), preprocess_audio()
│   ├── transcript.py      # transcript models with per-value timestamp invariants
│   ├── timestamps.py      # timestamp validation and normalization (backend-independent)
│   ├── transcription.py   # backend protocol, result model, transcribe_audio()
│   ├── public_transcript.py # public transcript contract: export, dumps, loads
│   ├── pipeline.py        # transcribe_to_file(): end-to-end pipeline
│   ├── safe_output.py     # atomic, non-overwriting output publication
│   ├── mlx_backend.py     # MLX Whisper adapter (optional, Apple Silicon), MLX cache limit
│   ├── model_registry.py  # trusted model pins, SHA-256 checksums, production aliases, verification
│   ├── translation.py     # translation protocol, translate_transcript() (backend-independent)
│   ├── marian_backend.py  # pinned OPUS-MT adapter (optional, Apple Silicon), offline loading
│   ├── resources.py       # resource guard: preflight, monitoring, supervised stage processes
│   ├── batch.py           # batch runner: lesson identity, idempotency, retries, manifests, reports
│   ├── batch_worker.py    # child process for one transcribe or translate stage
│   ├── upload.py          # authenticated, idempotent upload of completed lessons to the API
│   ├── benchmark/         # Whisper benchmark harness (python -m audio_processor.benchmark)
│   │   ├── cli.py         # run, models, verify commands
│   │   ├── runner.py      # preflight, sequential supervision, termination, reports
│   │   ├── worker.py      # child process: integrity gate, offline guard, timed runs
│   │   ├── integrity.py   # re-exports the shared model registry
│   │   ├── system.py      # macOS memory pressure, swap, disk, environment
│   │   ├── text_metrics.py # Danish normalization, WER and CER
│   │   ├── metrics.py     # measured / estimated / unavailable metric values
│   │   ├── provenance.py  # Git commit, clean/dirty source and source fingerprint
│   │   └── report.py      # JSON report schema
│   └── py.typed           # PEP 561 typing marker
└── tests/
    ├── conftest.py                       # synthetic audio fixtures, mocked FFprobe output
    ├── benchmark_support.py              # synthetic model snapshots, fake backends and probes
    ├── mlx_support.py                    # fake MLX Whisper and mlx.core, synthetic model registry
    ├── test_benchmark_*.py               # benchmark harness (7 files)
    ├── test_model_registry.py            # pins, production aliases, single source of checksums
    ├── test_model_selection.py           # model resolution, verification, cache limit, lock
    ├── test_cli.py
    ├── test_cli_commands.py
    ├── test_cli_transcribe.py            # transcribe command (mocked backend)
    ├── test_cli_validate.py              # validate command
    ├── test_cli_bilingual.py             # translate and batch commands
    ├── test_translation.py               # translation domain logic
    ├── test_marian_backend.py            # OPUS-MT adapter with fake modules; tiny real model (translate marker)
    ├── test_resources.py                 # resource guard and supervised processes
    ├── test_batch.py                     # batch runner with a scripted fake worker
    ├── test_batch_worker.py              # stage worker
    ├── test_pipeline.py
    ├── test_safe_output.py
    ├── test_ffmpeg_and_models.py
    ├── test_mlx_backend.py               # MLX adapter with fake modules
    ├── test_preprocessing_failures.py    # mocked subprocess failure scenarios
    ├── test_preprocessing_integration.py # real FFmpeg with synthetic audio
    ├── test_timestamps.py                # timestamp validation and normalization
    ├── test_public_transcript.py         # export, rounding, identifiers, serialization
    ├── test_transcript_contract.py       # JSON Schema and Python model parity
    └── test_transcription.py             # engine with a mocked backend
```

Local audio and generated transcripts belong in the repository's git-ignored `data/` directory and must never be committed.
