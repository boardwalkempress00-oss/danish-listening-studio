# Danish Audio Processor

Local Python pipeline for Danish Listening Studio. It normalizes Danish audio with FFmpeg and, in later steps, will transcribe it with word-level timestamps, translate sentences to English and upload the results through the Workers API. See [ADR 0002](../../docs/architecture/adr/0002-local-ai-processing.md) and the [architecture overview](../../docs/architecture/overview.md).

> **Status:** audio inspection and preprocessing are implemented. Transcription and translation are **not implemented yet**, and no AI frameworks or models are installed. All processing is local: audio and metadata are never uploaded.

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
- macOS ARM64 or Linux.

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

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | Processing error (message printed to stderr as `Error: ...`) |
| `2` | Invalid command-line usage, or no command given (help is shown) |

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

Tests that need FFmpeg generate short synthetic sine-tone audio in pytest's temporary directories and are skipped automatically when FFmpeg is not installed. Failure scenarios use mocked subprocess responses and run without FFmpeg. No audio fixtures are stored in the repository.

## Dependencies

- **Runtime** (`[project.dependencies]`): Pydantic, Typer.
- **Development** (`[dependency-groups].dev`, installed by `uv sync` by default): pytest, pytest-cov, Ruff, mypy.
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
│   ├── cli.py             # Typer application: inspect, preprocess
│   ├── errors.py          # exception hierarchy
│   ├── ffmpeg.py          # safe FFmpeg/FFprobe invocation, path redaction
│   ├── models.py          # Pydantic metadata models
│   ├── preprocessing.py   # probe_audio(), preprocess_audio()
│   └── py.typed           # PEP 561 typing marker
└── tests/
    ├── conftest.py                       # synthetic audio fixtures, mocked FFprobe output
    ├── test_cli.py
    ├── test_cli_commands.py
    ├── test_ffmpeg_and_models.py
    ├── test_preprocessing_failures.py    # mocked subprocess failure scenarios
    └── test_preprocessing_integration.py # real FFmpeg with synthetic audio
```

Local audio and generated transcripts belong in the repository's git-ignored `data/` directory and must never be committed.
