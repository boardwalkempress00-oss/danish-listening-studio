"""MLX Whisper transcription backend for Apple Silicon.

Requires the optional ``mlx`` extra (``uv sync --extra mlx``) on macOS arm64. All
Apple-specific modules (``mlx_whisper``, ``huggingface_hub``, ``numpy``) are imported
lazily, so importing this module never requires them.

Model selection is explicit and never ambiguous:

- **Repository mode** (``model``, ``revision``): a Hugging Face repository ID resolved from
  the local Hugging Face cache with ``local_files_only=True``. A local directory with the
  same name is never consulted. The default is the pinned Whisper Small revision.
- **Local mode** (``model_path``): a local model directory, selected explicitly. It cannot
  be combined with ``model`` or ``revision``.

There is no fallback between modes or to another model, and nothing is ever downloaded.
The resolved *local directory* is passed to MLX Whisper, which would otherwise download a
repository itself. Only ``config.json`` and ``weights.safetensors``/``weights.npz`` are
read; no repository code is executed.
"""

import importlib
import json
import platform
import re
import wave
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic import ValidationError

from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    InferenceError,
    ModelNotAvailableError,
    TranscriptionError,
    TranscriptionOutputError,
)
from audio_processor.models import TARGET_CHANNELS, TARGET_SAMPLE_RATE
from audio_processor.transcript import BackendTranscription, TranscriptionOptions

#: Multilingual Whisper Small converted to MLX (float16, ~481 MB ``weights.npz``).
DEFAULT_MODEL_REPO = "mlx-community/whisper-small-mlx"
#: Pinned commit of :data:`DEFAULT_MODEL_REPO`, so a changed upload is never used silently.
DEFAULT_MODEL_REVISION = "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e"
#: Files of the pinned default model (verified in the repository at that revision).
DEFAULT_MODEL_FILES = ("config.json", "weights.npz")

CONFIG_FILE = "config.json"
WEIGHT_FILES = ("weights.safetensors", "weights.npz")
#: Whisper vocabulary size of multilingual models; English-only (.en) models use 51864.
MULTILINGUAL_MIN_VOCAB = 51865

#: Hugging Face repository ID: ``owner/name``, ASCII only.
REPO_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
#: Commit hash, branch or tag. No whitespace or leading punctuation.
REVISION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_INSTALL_HINT = "Reinstall the optional backend with: uv sync --locked --extra mlx"


def is_supported_platform() -> bool:
    """MLX Whisper runs on Apple Silicon macOS only."""
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def download_command(repo_id: str = DEFAULT_MODEL_REPO, revision: str | None = None) -> str:
    """Explicit download guidance for a repository model (never run by this package).

    For the pinned default model the exact files are known and listed. For any other
    repository the files are not guessed: the whole repository (at ``revision``, if given)
    is downloaded, and the message states which files the backend requires.
    """
    revision_option = f" --revision {revision}" if revision else ""
    command = f"uv run --extra mlx hf download {repo_id}{revision_option}"
    if repo_id == DEFAULT_MODEL_REPO and revision == DEFAULT_MODEL_REVISION:
        return f"{command} {' '.join(DEFAULT_MODEL_FILES)}"
    return (
        f"{command} (the model must provide {CONFIG_FILE} and "
        f"{' or '.join(WEIGHT_FILES)} in MLX Whisper format)"
    )


class MlxWhisperBackend:
    """Transcription backend using ``mlx_whisper.transcribe``."""

    def __init__(
        self,
        model: str | None = None,
        *,
        revision: str | None = None,
        model_path: Path | None = None,
    ) -> None:
        """Configure the backend. Nothing is imported or loaded until :meth:`prepare`.

        Args:
            model: Hugging Face repository ID (``owner/name``) in the local cache.
                Defaults to :data:`DEFAULT_MODEL_REPO`. Never interpreted as a path.
            revision: Repository revision. Defaults to :data:`DEFAULT_MODEL_REVISION` for
                the default repository; for other repositories, to the cached ``main``.
            model_path: Explicit local model directory. Mutually exclusive with ``model``
                and ``revision``.

        Raises:
            BackendConfigurationError: Incompatible or malformed arguments.
        """
        self._model_path = model_path
        self._repo: str | None = None
        self._revision: str | None = None
        self._resolved_revision: str | None = None
        if model_path is not None:
            if model is not None or revision is not None:
                raise BackendConfigurationError(
                    "A local model path cannot be combined with a repository model or "
                    "revision; choose either a repository model or a local model path.",
                    parameter="model_path",
                )
        else:
            repo = DEFAULT_MODEL_REPO if model is None else model
            if REPO_ID_PATTERN.fullmatch(repo) is None:
                raise BackendConfigurationError(
                    f"'{Path(repo).name}' is not a Hugging Face repository ID of the form "
                    "'owner/name'. Use a local model path for model directories.",
                    parameter="model",
                )
            if revision is not None and REVISION_PATTERN.fullmatch(revision) is None:
                raise BackendConfigurationError(
                    f"Invalid model revision '{revision[:40]}'.", parameter="revision"
                )
            self._repo = repo
            self._revision = revision or (
                DEFAULT_MODEL_REVISION if repo == DEFAULT_MODEL_REPO else None
            )
        self._model_dir: Path | None = None
        self._mlx_whisper: ModuleType | None = None
        self._numpy: ModuleType | None = None

    @property
    def name(self) -> str:
        return "mlx-whisper"

    @property
    def model_id(self) -> str:
        """Model identifier safe for logs and results (no full local paths).

        ``owner/name@revision`` in repository mode (the resolved commit when a branch was
        resolved from the cache), ``local:<directory name>`` in local mode.
        """
        if self._model_path is not None:
            return f"local:{self._model_path.name}"
        revision = self._resolved_revision or self._revision
        return f"{self._repo}@{revision}" if revision else f"{self._repo}"

    def prepare(self) -> None:
        """Check platform, optional dependencies and local model files. Downloads nothing.

        Raises:
            BackendUnavailableError: Unsupported platform, or an optional dependency is
                missing or fails to load (including native library errors).
            ModelNotAvailableError: The model is not available locally or is invalid.
        """
        if not is_supported_platform():
            raise BackendUnavailableError(
                "MLX Whisper requires macOS on Apple Silicon (arm64); "
                f"this system is {platform.system()}/{platform.machine()}."
            )
        self._mlx_whisper = _import_optional("mlx_whisper")
        self._numpy = _import_optional("numpy")
        self._model_dir = self._resolve_model_dir()

    def transcribe(self, audio_path: Path, options: TranscriptionOptions) -> BackendTranscription:
        """Transcribe a mono 16 kHz signed 16-bit PCM WAV file."""
        mlx_whisper, numpy, model_dir = self._ensure_prepared()
        audio = _read_pcm16_wav(audio_path, numpy)
        try:
            raw = mlx_whisper.transcribe(
                audio,
                path_or_hf_repo=str(model_dir),
                verbose=None,  # no console output or progress bar
                word_timestamps=options.word_timestamps,
                language=options.language,
                task=options.task,
            )
        except Exception as error:
            raise InferenceError(
                f"MLX Whisper inference failed: {type(error).__name__}."
            ) from error
        return _to_backend_transcription(raw)

    def _ensure_prepared(self) -> tuple[ModuleType, ModuleType, Path]:
        if self._mlx_whisper is None or self._numpy is None or self._model_dir is None:
            self.prepare()
        if self._mlx_whisper is None or self._numpy is None or self._model_dir is None:
            raise BackendUnavailableError("MLX Whisper backend could not be prepared.")
        return self._mlx_whisper, self._numpy, self._model_dir

    # --- Model resolution ------------------------------------------------------------------

    def _resolve_model_dir(self) -> Path:
        if self._model_path is not None:
            return self._resolve_local_model(self._model_path)
        return self._resolve_repository_model(self._repo or DEFAULT_MODEL_REPO)

    def _resolve_local_model(self, model_path: Path) -> Path:
        label = f"local:{model_path.name}"
        if not model_path.is_dir():
            raise ModelNotAvailableError(
                f"Local model directory {label} does not exist. It must contain "
                f"{CONFIG_FILE} and {' or '.join(WEIGHT_FILES)}."
            )
        return _validate_model_dir(model_path, label)

    def _resolve_repository_model(self, repo: str) -> Path:
        hub = _import_optional("huggingface_hub")
        try:
            snapshot = Path(
                hub.snapshot_download(
                    repo_id=repo,
                    revision=self._revision,
                    local_files_only=True,  # never download
                    allow_patterns=[CONFIG_FILE, *WEIGHT_FILES],
                )
            )
        except Exception as error:
            raise ModelNotAvailableError(
                f"Model {self.model_id} is not available in the local Hugging Face cache. "
                "Models are never downloaded automatically. Download it explicitly with: "
                f"{download_command(repo, self._revision)}"
            ) from error
        if self._revision is None and _COMMIT.fullmatch(snapshot.name):
            self._resolved_revision = snapshot.name  # the commit the cached branch points to
        return _validate_model_dir(snapshot, self.model_id)


def _import_optional(module_name: str) -> ModuleType:
    """Import an optional dependency, reporting environment problems actionably.

    ``ImportError`` (not installed, or a broken installation) and ``OSError`` (a native
    library could not be loaded) are wrapped. Other exceptions, including programming
    defects, ``KeyboardInterrupt`` and ``SystemExit``, propagate unchanged. Messages contain
    the exception type only, because native loader messages include local library paths.
    """
    try:
        return importlib.import_module(module_name)
    except ImportError as error:
        missing = isinstance(error, ModuleNotFoundError)
        reason = "is not installed" if missing else "failed to import"
        raise BackendUnavailableError(
            f"Optional dependency '{module_name}' {reason} ({type(error).__name__}). "
            f"{_INSTALL_HINT}"
        ) from error
    except OSError as error:
        raise BackendUnavailableError(
            f"Optional dependency '{module_name}' could not load a native library "
            f"({type(error).__name__}). Check that you use a native arm64 Python on a "
            f"supported macOS version. {_INSTALL_HINT}"
        ) from error


def _validate_model_dir(model_dir: Path, label: str) -> Path:
    config_path = model_dir / CONFIG_FILE
    if not config_path.is_file():
        raise ModelNotAvailableError(f"Model {label} has no {CONFIG_FILE}.")
    if not any((model_dir / name).is_file() for name in WEIGHT_FILES):
        raise ModelNotAvailableError(
            f"Model {label} has no weights file ({' or '.join(WEIGHT_FILES)})."
        )
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        vocabulary = int(config["n_vocab"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ModelNotAvailableError(f"Model {label} has an invalid {CONFIG_FILE}.") from error
    if vocabulary < MULTILINGUAL_MIN_VOCAB:
        raise ModelNotAvailableError(
            f"Model {label} is English-only (n_vocab={vocabulary}); Danish requires a "
            "multilingual Whisper model."
        )
    return model_dir


def _read_pcm16_wav(path: Path, numpy: ModuleType) -> Any:
    """Read the preprocessed WAV into a float32 array in [-1, 1) without spawning FFmpeg."""
    try:
        with wave.open(str(path), "rb") as wav:
            layout = (wav.getnchannels(), wav.getframerate(), wav.getsampwidth())
            if layout != (TARGET_CHANNELS, TARGET_SAMPLE_RATE, 2):
                raise TranscriptionError(
                    f"Expected mono {TARGET_SAMPLE_RATE} Hz 16-bit PCM audio, got "
                    f"{layout[0]} channel(s), {layout[1]} Hz, {8 * layout[2]}-bit."
                )
            frames = wav.readframes(wav.getnframes())
    except (OSError, EOFError, wave.Error) as error:
        raise TranscriptionError(f"Could not read preprocessed audio {path.name}.") from error
    samples = numpy.frombuffer(frames, dtype="<i2").astype(numpy.float32)
    return samples / 32768.0


def _to_backend_transcription(raw: Any) -> BackendTranscription:
    """Convert MLX Whisper's result dictionary into the typed internal model."""
    try:
        segments = [
            {
                "index": segment["id"],
                "start": segment["start"],
                "end": segment["end"],
                "text": segment["text"].strip(),
                "words": [
                    {
                        "text": word["word"].strip(),
                        "start": word["start"],
                        "end": word["end"],
                        "probability": word["probability"],
                    }
                    for word in segment.get("words", [])
                ],
                "avg_logprob": segment.get("avg_logprob"),
                "no_speech_probability": segment.get("no_speech_prob"),
                "compression_ratio": segment.get("compression_ratio"),
                "temperature": segment.get("temperature"),
            }
            for segment in raw["segments"]
        ]
        return BackendTranscription.model_validate(
            {"language": raw["language"], "text": raw["text"].strip(), "segments": segments}
        )
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()[:5]
        )
        raise TranscriptionOutputError(
            f"MLX Whisper returned an unexpected result structure (ValidationError: {problems})."
        ) from error
    except (KeyError, TypeError, AttributeError) as error:
        raise TranscriptionOutputError(
            f"MLX Whisper returned an unexpected result structure ({type(error).__name__})."
        ) from error
