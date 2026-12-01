# Danish Audio Processor

Local Python pipeline for Danish Listening Studio. It will normalize Danish audio with FFmpeg, transcribe it with word-level timestamps, translate sentences to English and upload the results through the Workers API. See [ADR 0002](../../docs/architecture/adr/0002-local-ai-processing.md) and the [architecture overview](../../docs/architecture/overview.md).

> **Status:** project skeleton only. The package installs and provides a command-line interface with `--help` and `--version`. Audio preprocessing, transcription and translation are **not implemented yet**, and no AI frameworks or models are installed.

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
- macOS ARM64 or Linux.

## Setup

Run all commands from `tools/audio-processor/`.

```bash
uv sync --locked          # create .venv with runtime and development dependencies from uv.lock
```

`--locked` fails if `uv.lock` is out of date with `pyproject.toml`, so environments are reproducible.

## Usage

```bash
uv run --locked audio-processor --help
uv run --locked audio-processor --version
uv run --locked python -m audio_processor --help
```

## Development

```bash
uv run --locked ruff check .                 # lint
uv run --locked ruff format --check .        # formatting check (drop --check to format)
uv run --locked mypy src                     # strict type checking
uv run --locked pytest --cov=audio_processor --cov-report=term-missing --cov-fail-under=90
uv build                                     # build sdist and wheel into dist/
```

## Dependencies

- **Runtime** (`[project.dependencies]`): Pydantic, Typer.
- **Development** (`[dependency-groups].dev`, installed by `uv sync` by default): pytest, pytest-cov, Ruff, mypy.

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
│   ├── __init__.py      # version from package metadata
│   ├── __main__.py      # python -m audio_processor
│   ├── cli.py           # Typer application
│   └── py.typed         # PEP 561 typing marker
└── tests/
    └── test_cli.py
```

Local audio and generated transcripts belong in the repository's git-ignored `data/` directory and must never be committed.
