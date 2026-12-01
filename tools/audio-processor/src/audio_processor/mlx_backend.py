"""MLX Whisper transcription backend for Apple Silicon.

Requires the optional ``mlx`` extra (``uv sync --extra mlx``) on macOS arm64. All
Apple-specific modules (``mlx_whisper``, ``huggingface_hub``, ``numpy``) are imported
lazily, so importing this module never requires them.

Model handling is strictly offline:

- A model is either a local directory or a Hugging Face repository ID that has already
  been downloaded to the local Hugging Face cache. It is resolved with
  ``local_files_only=True``, so this backend never downloads anything.
- The resolved *local directory* is passed to MLX Whisper. Given a non-existent path,
  MLX Whisper would otherwise download the repository itself.
- Only ``config.json`` and a ``weights.safetensors``/``weights.npz`` file are used; no
  repository code is executed.
- There is no fallback to another model.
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

CONFIG_FILE = "config.json"
WEIGHT_FILES = ("weights.safetensors", "weights.npz")
#: Whisper vocabulary size of multilingual models; English-only (.en) models use 51864.
MULTILINGUAL_MIN_VOCAB = 51865

_REPO_ID = re.compile(r"^[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*$")
_INSTALL_HINT = "Install the optional backend with: uv sync --extra mlx"


def is_supported_platform() -> bool:
    """MLX Whisper runs on Apple Silicon macOS only."""
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def download_command(repo_id: str = DEFAULT_MODEL_REPO, revision: str | None = None) -> str:
    """Shell command a user can run to download a model explicitly (never run here)."""
    revision_option = f" --revision {revision}" if revision else ""
    return f"uv run --extra mlx hf download {repo_id}{revision_option} {CONFIG_FILE} weights.npz"


class MlxWhisperBackend:
    """Transcription backend using ``mlx_whisper.transcribe``."""

    def __init__(self, model: str = DEFAULT_MODEL_REPO, *, revision: str | None = None) -> None:
        """Configure the backend. Nothing is imported or loaded until :meth:`prepare`.

        Args:
            model: A local model directory, or a Hugging Face repository ID available in
                the local Hugging Face cache.
            revision: Repository commit/branch to use. Defaults to the pinned commit for
                :data:`DEFAULT_MODEL_REPO`, otherwise to the cached ``main``.
        """
        self._model = model
        self._revision = revision or (
            DEFAULT_MODEL_REVISION if model == DEFAULT_MODEL_REPO else None
        )
        self._model_dir: Path | None = None
        self._mlx_whisper: ModuleType | None = None
        self._numpy: ModuleType | None = None

    @property
    def name(self) -> str:
        return "mlx-whisper"

    @property
    def model_id(self) -> str:
        """Model identifier safe for logs and results (no full local paths)."""
        local = Path(self._model).expanduser()
        if local.is_dir():
            return f"local:{local.name}"
        return f"{self._model}@{self._revision}" if self._revision else self._model

    def prepare(self) -> None:
        """Check platform, optional dependencies and local model files. Downloads nothing.

        Raises:
            BackendUnavailableError: Unsupported platform or missing optional dependency.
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
        local = Path(self._model).expanduser()
        if local.is_dir():
            return _validate_model_dir(local, f"local:{local.name}")
        if not _REPO_ID.fullmatch(self._model):
            raise ModelNotAvailableError(
                f"Model '{Path(self._model).name}' is neither an existing local directory nor a "
                "Hugging Face repository ID of the form 'owner/name'."
            )
        hub = _import_optional("huggingface_hub")
        try:
            snapshot = hub.snapshot_download(
                repo_id=self._model,
                revision=self._revision,
                local_files_only=True,  # never download
                allow_patterns=[CONFIG_FILE, *WEIGHT_FILES],
            )
        except Exception as error:
            raise ModelNotAvailableError(
                f"Model {self.model_id} is not available in the local Hugging Face cache. "
                "Models are never downloaded automatically. Download it explicitly with: "
                f"{download_command(self._model, self._revision)}"
            ) from error
        return _validate_model_dir(Path(snapshot), self.model_id)


def _import_optional(module_name: str) -> ModuleType:
    try:
        return importlib.import_module(module_name)
    except ImportError as error:
        raise BackendUnavailableError(
            f"Optional dependency '{module_name}' is not installed. {_INSTALL_HINT}"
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
