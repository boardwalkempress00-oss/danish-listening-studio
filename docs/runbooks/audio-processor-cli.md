# Audio Processor CLI Runbook

How to install, run and troubleshoot the `audio-processor` command line tool, which turns Danish audio into validated public transcript JSON entirely on the local machine.

Related documentation: [Transcription engine](../architecture/transcription-engine.md), [Transcript data contract](../architecture/transcript-data-contract.md), [audio-processor README](../../tools/audio-processor/README.md).

## 1. Installation

Run all commands from `tools/audio-processor/`.

| Need | Command |
| --- | --- |
| Base tool (inspect, preprocess, validate) on macOS or Linux | `uv sync --locked` |
| Transcription on Apple Silicon (macOS arm64, native Python) | `uv sync --locked --extra mlx` |
| FFmpeg (required for inspect, preprocess, transcribe) | `brew install ffmpeg` (macOS) or `sudo apt-get install ffmpeg` |

The `mlx` extra adds about 1.1 GB to the virtual environment. It installs nothing on Linux, where transcription is unavailable.

## 2. Explicit model download (once)

Models are **never downloaded automatically**. Download the default pinned model (Whisper Medium) explicitly; this is the only step that uses the network:

```bash
uv run --extra mlx hf download mlx-community/whisper-medium-mlx \
  --revision 7fc08c4eac4c316526498f147dfdee6f6303f975 config.json weights.npz
```

It needs about 1.42 GiB in the Hugging Face cache (`~/.cache/huggingface/hub`, configurable with `HF_HOME` or `HF_HUB_CACHE`). The fallback model, Whisper Small (about 460 MiB), is optional and is used only with `--model small`:

```bash
uv run --extra mlx hf download mlx-community/whisper-small-mlx \
  --revision 45f3915923c7a79a5a5b5a7d909d39aeb0e5630e config.json weights.npz
```

After this, transcription runs fully offline.

## 3. Commands

| Command | Purpose |
| --- | --- |
| `audio-processor inspect INPUT [--json]` | Show audio metadata |
| `audio-processor preprocess INPUT -o OUTPUT.wav` | Convert to 16 kHz mono 16-bit PCM WAV |
| `audio-processor transcribe INPUT -o OUTPUT.json [options]` | Transcribe Danish audio to a public transcript |
| `audio-processor validate INPUT.json [--json] [--quiet]` | Validate a transcript file |
| `audio-processor --help`, `--version` | Help and version |

### Examples

```bash
# Transcribe with the pinned, verified default model (Medium) and the 1024 MiB cache limit
uv run --locked --extra mlx audio-processor transcribe "../../data/audio/lesson 01.mp3" \
  --output "../../data/transcripts/lesson 01.json"

# Use the fallback model explicitly (it is never chosen automatically)
uv run --locked --extra mlx audio-processor transcribe lesson.wav -o lesson.json --model small

# Another cache limit, or leave the existing MLX setting unchanged
uv run --locked --extra mlx audio-processor transcribe lesson.wav -o lesson.json \
  --mlx-cache-limit-mib 2048
uv run --locked --extra mlx audio-processor transcribe lesson.wav -o lesson.json \
  --no-mlx-cache-limit

# Machine-readable summary for automation; progress and errors go to stderr
uv run --locked --extra mlx audio-processor transcribe lesson.wav -o lesson.json --json --quiet

# Supply your own transcript identifier (for example the lesson ID)
uv run --locked --extra mlx audio-processor transcribe lesson.wav -o lesson.json \
  --transcript-id 7c9e6679-7425-40de-944b-e07fc1f90ae7

# Validate a transcript file (no MLX needed)
uv run --locked audio-processor validate ../../data/transcripts/lesson.json --json
```

### `transcribe` options

| Option | Default | Meaning |
| --- | --- | --- |
| `INPUT` | required | Audio file: MP3, WAV, M4A, AAC or FLAC |
| `--output`, `-o` | required | New `.json` file; its directory must exist |
| `--backend` | `mlx-whisper` | Transcription backend (currently the only one) |
| `--model` | `medium` | Production alias (`medium`, `small`) at its pinned, verified revision, or a Hugging Face repository ID (`owner/name`) in the local cache. Never treated as a path |
| `--model-revision` | pinned commit for registered repositories; cached `main` for other repositories | Commit, branch or tag of the repository. Without `--model` it applies to the default model. Not combinable with an alias |
| `--model-path` | none | Explicit local model directory (contains `config.json` and `weights.safetensors` or `weights.npz`) |
| `--mlx-cache-limit-mib` | `1024` | MLX buffer-cache limit during inference, 1 to 65536 MiB. The previous limit is restored afterwards |
| `--no-mlx-cache-limit` | off | Leave the existing MLX cache setting unchanged (not a guarantee of an unlimited cache). Not combinable with `--mlx-cache-limit-mib` |
| `--transcript-id` | derived from the content (UUID version 5) | Your own UUID; normalized to lowercase |
| `--quiet`, `-q` | off | Suppress progress and the human-readable summary |
| `--json` | off | Print a JSON execution summary to stdout |

## 4. Model selection and revision pinning

Model revisions and checksums are defined once, in the shared registry (`tools/audio-processor/src/audio_processor/model_registry.py`).

| Invocation | Model used | Integrity |
| --- | --- | --- |
| no model options | `mlx-community/whisper-medium-mlx` at the pinned commit `7fc08c4e…` | `verified` |
| `--model medium` | the same | `verified` |
| `--model small` | `mlx-community/whisper-small-mlx` at the pinned commit `45f39159…` | `verified` |
| `--model mlx-community/whisper-medium-mlx` (any registered repository, no revision) | its pinned commit | `verified` |
| `--model-revision R` | the default repository (Medium) at revision `R` | `verified` only if `R` is the pinned commit |
| `--model owner/name` | `owner/name` at its cached `main`; the transcript records the resolved commit | `unverified` |
| `--model owner/name --model-revision R` | `owner/name` at `R` (for a registered repository: `verified` only at its pinned commit) | `unverified` |
| `--model-path DIR` | the local directory `DIR`; recorded as `local:<directory name>` | `unverified` |

Rules:

- **Verification before loading:** a registered model at its pinned revision is checked by SHA-256 and size before it is loaded. Any missing file, unexpected weights file or mismatch stops the run with exit code 1 (`ModelIntegrityError` or `ModelNotAvailableError`); nothing is loaded and nothing is published.
- **Aliases versus repositories:** only `medium` and `small` are accepted as aliases. The registry's `large-v3-turbo` and `large-v3` aliases are for benchmarking and are rejected here (exit code 2). Repository IDs are a separate, still-supported route; a custom repository is reported as `unverified`, with a warning on stderr (suppressed by `--quiet`).
- **Compatibility:** the default changed from Small to Medium. `--model mlx-community/<registered model>` without a revision now uses the pinned commit instead of the cached `main` (pass `--model-revision main` for the old behaviour, reported as `unverified`). `--model-revision R` alone still means "the default repository at `R`"; the default repository is now Medium. Giving Small's pinned commit that way is rejected with a hint to use `--model small`.

- **Two separate modes.** Repository IDs and local paths are never confused. A local directory that happens to have the same name as a repository (for example `./mlx-community/whisper-small-mlx`) is **never** used instead of the cached repository.
- **Invalid combinations exit with code 2:** `--model-path` together with `--model` or `--model-revision` is rejected, never ignored. So is a `--model` value that is not `owner/name` (for example `/path/to/model` or `./model`).
- **No silent fallback:** there is no fallback between modes, to another model or to a download. If Medium is missing or fails verification, Small is **not** used instead.
- **Local directory names** must use ASCII letters, digits, `.`, `_` and `-`, because the name appears in the transcript. Other names are rejected before transcription starts.

## 5. Exit codes

| Code | Meaning | stdout in `--json` mode |
| --- | --- | --- |
| 0 | Success | One JSON summary, `status` `succeeded` (transcribe) or `valid` (validate) |
| 1 | Processing or validation failure | One JSON summary, `status` `failed` or `invalid`, with `error` |
| 2 | Invalid arguments (unknown option, incompatible model or cache options, unknown or benchmark-only alias, malformed UUID, model ID, revision or cache limit) | Empty; the usage error is on stderr |
| 130 | Interrupted with Ctrl-C during transcription | One JSON summary, `status` `interrupted`. Temporary files are removed and normally nothing is published. `output` is set only if this run recorded its own publication. If the destination exists without that record, the message says publication was not confirmed (another process may have created the file); verify it with `audio-processor validate` |

An unexpected internal error (a bug) prints a Python traceback and exits with code 1, without a JSON summary.

## 6. Machine-readable output

With `--json`, stdout contains **exactly one JSON document on one line**. Progress messages and errors are written to stderr. `--quiet` suppresses progress and the human-readable summary, but **never** the JSON summary or error messages.

Execution summary, version 1:

| Field | Type | Meaning |
| --- | --- | --- |
| `summary_version` | `1` | Version of this summary structure |
| `command` | `"transcribe"` or `"validate"` | |
| `status` | `"succeeded"`, `"failed"`, `"interrupted"` (transcribe); `"valid"`, `"invalid"` (validate) | |
| `input`, `output` | string or null | File names only, never directories |
| `processing_seconds` | number or null | Wall-clock processing time (transcribe) |
| `transcript` | object or null | `schema_version`, `transcript_id`, `language`, `duration_ms`, `segment_count`, `word_count` |
| `model` | object or null | `backend`, `model`, `model_revision`, and since Step 3.9.6E.2 the optional `alias`, `integrity`, `mlx_cache_limit_mib` and `mlx_cache_setting` (below) |
| `timestamps` | object or null | `status`, `warnings`, `normalization_actions_applied` (transcribe) |
| `error` | object or null | `type` (exception class name) and `message` |

Optional `model` fields (added without changing `summary_version` 1; existing fields are unchanged, and consumers should ignore fields they do not know):

| Field | Values |
| --- | --- |
| `alias` | `"medium"`, `"small"` (the registered model that was selected), or null for custom models |
| `integrity` | `"verified"` (checksums matched before loading), `"unverified"` (custom repository, revision or local path), `"pending"` (registered model not verified because the run stopped first, for example because it is not downloaded), `"failed"` (checksum or file mismatch) |
| `mlx_cache_limit_mib` | The cache limit in MiB, or null when the MLX setting was left unchanged |
| `mlx_cache_setting` | `"limited"` or `"unchanged"` |

All four are null if a backend does not report provenance.

Real example from the end-to-end validation (Step 3.6A, recorded with the earlier Small default, before the optional fields existed):

```json
{"command": "transcribe", "error": null, "input": "sample.wav", "model": {"backend": "mlx-whisper", "model": "mlx-community/whisper-small-mlx", "model_revision": "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e"}, "output": "sample.json", "processing_seconds": 19.599, "status": "succeeded", "summary_version": 1, "timestamps": {"normalization_actions_applied": 1, "status": "valid", "warnings": 0}, "transcript": {"duration_ms": 59536, "language": "da", "schema_version": "1.0.0", "segment_count": 8, "transcript_id": "2deb9787-1339-568e-9343-dcc21a2f5778", "word_count": 123}}
```

The summary never contains transcript text, directory paths or credentials. The human-readable summary reports the schema version, transcript ID, segment and word counts, audio duration, timestamp status, model and processing time. It does not report accuracy, because accuracy has not been measured; word probabilities are model confidence.

## 7. Safe output publication

`transcribe` (like `preprocess`) never overwrites anything:

1. Before any processing, the destination must end in `.json`, its directory must exist, nothing may exist at the path (including a symbolic link), and it may not be the same file as the input.
2. The transcript is serialized, written to a hidden temporary file in the destination directory (`.<name>.<random>.partial.json`) and flushed to disk. It is then **read back and validated** against the contract, and must equal the exported transcript.
3. It is published with an atomic hard link, which the operating system refuses if anything appeared at the destination in the meantime. There is no `--force` option.
4. On file systems without hard links (FAT32, exFAT, some network or cloud-synced folders), the command **fails closed** with `OutputPublicationError` and publishes nothing. Write to a local folder instead and copy the result.
5. Temporary files and the temporary preprocessed audio are removed on success, failure and Ctrl-C. A forced kill (SIGKILL, power loss) can leave a hidden `.partial` file; it is never the final output.

## 8. Offline inference and privacy

- **Local only:** transcription is local and no paid APIs are used. Audio and transcripts are uploaded only by the explicit `upload` command, to the project's own private API ([deployment runbook](cloudflare-deployment.md#6-upload-processed-lessons)).
- **Offline model loading:** models are resolved from the local cache only; the backend makes no network requests (verified with all connections blocked). `HF_HUB_OFFLINE=1` may be set as extra protection. Integrity verification reads local files only.
- **Diagnostics:** logs and summaries name models by repository and revision (or `local:<directory name>`); they never contain local paths or transcript text.
- **Original audio:** it is only read.

## 9. Troubleshooting

| Symptom (stderr) | Exit | Fix |
| --- | --- | --- |
| `Invalid value for --model-path: cannot be combined with --model or --model-revision` | 2 | Choose either repository mode or `--model-path` |
| `Invalid value for --model: ... is not a Hugging Face repository ID of the form 'owner/name'` | 2 | For a local directory, use `--model-path`; for a production model, use `medium` or `small` |
| `Invalid value for --model: Model alias '...' is reserved for benchmarking` | 2 | Use `medium` or `small`, or the repository ID (reported as unverified) |
| `Invalid value for --model-revision: The model alias '...' selects a pinned revision` | 2 | Drop `--model-revision`, or use the repository ID with the revision |
| `Invalid value for --model-revision: Revision ... is the pinned revision of ...` | 2 | Select that model explicitly, for example `--model small` |
| `Invalid value for --no-mlx-cache-limit: cannot be combined with --mlx-cache-limit-mib` / `Invalid value for '--mlx-cache-limit-mib'` | 2 | Use one cache option, with a whole number from 1 to 65536 |
| `ModelIntegrityError: ... Refusing to load it` / `has N bytes, expected M` / `has an unexpected weights.safetensors` | 1 | The cached model is corrupted or was replaced. Delete it and download the pinned files again (section 2). Nothing was loaded |
| `Could not apply the MLX cache limit` / `does not provide set_cache_limit` | 1 | Reinstall with `uv sync --locked --extra mlx`; `--no-mlx-cache-limit` skips the setting |
| `Invalid value for --transcript-id: must be a UUID` | 2 | Pass a UUID such as `7c9e6679-7425-40de-944b-e07fc1f90ae7` |
| `Invalid value for --model-revision: Invalid model revision ...` | 2 | Use a commit hash, branch or tag (letters, digits, `.`, `_`, `/`, `-`) |
| `MLX Whisper requires macOS on Apple Silicon` | 1 | Run on an Apple Silicon Mac with a native arm64 Python |
| `Optional dependency 'mlx_whisper' is not installed` / `failed to import` / `could not load a native library` | 1 | `uv sync --locked --extra mlx`; check that Python is native arm64 (not Rosetta) and macOS is supported |
| `Model ... is not available in the local Hugging Face cache` | 1 | Run the download command in the message (section 2 for the default model). For custom repositories, download the repository; it must provide `config.json` and `weights.safetensors` or `weights.npz` |
| `Local model directory local:<name> does not exist` / `has no config.json` / `is English-only` | 1 | Point `--model-path` at a complete multilingual MLX Whisper model |
| `Backend or model identifier cannot be used in a transcript` | 1 | Rename the local model directory using ASCII letters, digits, `.`, `_`, `-` |
| `Output file already exists and will not be overwritten` | 1 | Choose a new output name, or delete the old file yourself |
| `Output file could not be published safely ... does not support hard links` | 1 | Write to a local folder (APFS, ext4) |
| `Timestamps are not usable for synchronized playback` | 1 | The model produced timestamps that violate playback invariants; the audio is likely unusual. See the [timestamp policy](../architecture/transcription-engine.md#8-timestamp-validation-and-normalization) |
| `Transcript schema_version ... is not supported` (validate) | 1 | The file was written by a newer or incompatible version; upgrade the tool |
| `Transcript is not valid standard JSON` (validate) | 1 | The file is damaged or contains `NaN` or `Infinity` |

For audio errors (unsupported format, corrupted audio, FFmpeg missing), see the troubleshooting table in the [audio-processor README](../../tools/audio-processor/README.md#troubleshooting).

## 10. Measured behaviour (Step 3.6A, real CLI)

The actual `audio-processor` command was run on the 59.5 s reference sample, with the pinned model of that time (Whisper Small, the default before Step 3.9.6E.2), on an Apple M3:

| Run | Processing time | Note |
| --- | --- | --- |
| First run (`--json`) | 19.6 s | Fresh process, MLX libraries and the 481 MB weights loaded from disk for the first time since earlier runs |
| Second run (human output) | 4.5 s | Same conditions, files already in the operating system cache |

Both runs produced byte-identical transcripts (8 segments, 123 words, the same `transcript_id`), identical to the earlier library-level export. They made zero network connection attempts and left the audio and the model cache unchanged. These are single measurements on one short sample, not benchmarks.

## 11. Current limitations

- **One file per run:** there is no batch processing.
- **Danish only:** only Danish transcription; translation is not implemented.
- **One backend:** MLX Whisper, on Apple Silicon only.
- **Whole-file processing:** each recording is transcribed in one piece and held in memory.
- **Process-global MLX cache limit:** transcriptions in one process are serialized, but unrelated MLX code running in the same process is not coordinated with the limit.
- **No memory or swap guard:** memory pressure and swap are not monitored during transcription yet.
- **No progress percentage:** long recordings show no progress indication.
- **No JSON on argument errors:** exit-code-2 errors print no JSON (the arguments are rejected before the command runs).
