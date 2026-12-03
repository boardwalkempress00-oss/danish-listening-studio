"""MLX Whisper transcription backend for Apple Silicon.

Requires the optional ``mlx`` extra (``uv sync --extra mlx``) on macOS arm64. All
Apple-specific modules (``mlx_whisper``, ``mlx.core``, ``huggingface_hub``, ``numpy``) are
imported lazily, so importing this module never requires them.

Model selection is explicit and never ambiguous (see :mod:`audio_processor.model_registry`):

- **Alias** (``model="medium"`` or ``"small"``): a production model from the shared registry
  at its pinned revision. Aliases never contain ``/``. Benchmark-only aliases are rejected.
- **Repository mode** (``model="owner/name"``, ``revision``): a Hugging Face repository ID
  resolved from the local Hugging Face cache with ``local_files_only=True``. A local
  directory with the same name is never consulted. A registered repository without a
  revision uses its pinned revision; other repositories use the cached ``main``. Without
  ``model``, the default model (Medium) is used; a ``revision`` alone applies to it.
- **Local mode** (``model_path``): a local model directory, selected explicitly. It cannot
  be combined with ``model`` or ``revision``.

**Integrity.** A registered repository at its pinned revision is verified by SHA-256 before
it is loaded, and fails closed (:class:`~audio_processor.errors.ModelIntegrityError`). Other
models have no trusted checksums and are reported as ``unverified`` (see :attr:`provenance`).

There is no fallback between modes or to another model, and nothing is ever downloaded.
The resolved *local directory* is passed to MLX Whisper, which would otherwise download a
repository itself. Only ``config.json`` and ``weights.safetensors``/``weights.npz`` are
read; no repository code is executed.

**MLX cache limit.** By default the MLX buffer-cache limit is set to
:data:`DEFAULT_MLX_CACHE_LIMIT_MIB` immediately before inference and the previous limit is
restored afterwards, including after errors and ``KeyboardInterrupt``. ``None`` leaves the
existing MLX setting unchanged (it does not guarantee an unlimited cache). The limit is
process-global in MLX: production inference calls in one process are serialized by a lock,
but unrelated MLX code running in the same process at the same time is not coordinated and
can observe, or change, the limit while a transcription runs.
"""

import importlib
import json
import logging
import platform
import re
import threading
import time
import wave
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from audio_processor import model_registry
from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    InferenceError,
    ModelIntegrityError,
    ModelNotAvailableError,
    TranscriptionError,
    TranscriptionOutputError,
)
from audio_processor.model_registry import (
    CONFIG_FILE,
    DEFAULT_MODEL_ALIAS,
    MULTILINGUAL_MIN_VOCAB,
    REPO_ID_PATTERN,
    TRUSTED_MODELS,
    WEIGHT_FILES,
    TrustedModel,
    find_production_model,
    find_registered_repository,
    find_registered_revision,
    verify_model,
)
from audio_processor.models import TARGET_CHANNELS, TARGET_SAMPLE_RATE
from audio_processor.transcript import BackendTranscription, TranscriptionOptions

__all__ = [
    "CONFIG_FILE",
    "DEFAULT_MLX_CACHE_LIMIT_MIB",
    "DEFAULT_MODEL_FILES",
    "DEFAULT_MODEL_REPO",
    "DEFAULT_MODEL_REVISION",
    "MAX_MLX_CACHE_LIMIT_MIB",
    "MULTILINGUAL_MIN_VOCAB",
    "REPO_ID_PATTERN",
    "REVISION_PATTERN",
    "WEIGHT_FILES",
    "MlxWhisperBackend",
    "ModelProvenance",
    "download_command",
    "is_supported_platform",
]

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = next(model for model in TRUSTED_MODELS if model.alias == DEFAULT_MODEL_ALIAS)
#: Default production model: multilingual Whisper Medium converted to MLX (float16).
DEFAULT_MODEL_REPO = _DEFAULT_MODEL.repo
#: Pinned commit of :data:`DEFAULT_MODEL_REPO`, so a changed upload is never used silently.
DEFAULT_MODEL_REVISION = _DEFAULT_MODEL.revision
#: Files of the pinned default model.
DEFAULT_MODEL_FILES = tuple(file.name for file in _DEFAULT_MODEL.files)

#: Default MLX buffer-cache limit in MiB (benchmark evidence: Step 3.9.6C).
DEFAULT_MLX_CACHE_LIMIT_MIB = 1024
#: Largest accepted cache limit in MiB (64 GiB).
MAX_MLX_CACHE_LIMIT_MIB = 65_536
_MIB = 1024 * 1024

#: Commit hash, branch or tag. No whitespace or leading punctuation.
REVISION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_INSTALL_HINT = "Reinstall the optional backend with: uv sync --locked --extra mlx"

#: Serializes production inference in this process, because the MLX cache limit is
#: process-global (and MLX Whisper keeps one loaded model per process).
_INFERENCE_LOCK = threading.Lock()

IntegrityStatus = Literal["pending", "verified", "unverified", "failed"]
IntegrityBasis = Literal["registered-pin", "custom-repository", "custom-revision", "local-path"]


class ModelProvenance(BaseModel):
    """How the model was selected and checked. Contains no local paths.

    ``integrity`` is ``pending`` for a registered pinned model until :meth:`prepare` has
    verified it (then ``verified``, or ``failed`` on a checksum or file mismatch), and
    ``unverified`` for models without trusted checksums. ``mlx_cache_limit_mib`` is ``None``
    when the existing MLX cache setting is left unchanged.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    alias: str | None
    integrity: IntegrityStatus
    integrity_basis: IntegrityBasis
    verification_seconds: float | None
    mlx_cache_limit_mib: int | None


def is_supported_platform() -> bool:
    """MLX Whisper runs on Apple Silicon macOS only."""
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def download_command(
    repo_id: str = DEFAULT_MODEL_REPO,
    revision: str | None = None,
    registry: Sequence[TrustedModel] | None = None,
) -> str:
    """Explicit download guidance for a repository model (never run by this package).

    For a registered model at its pinned revision the exact files are known and listed. For
    any other repository the files are not guessed: the whole repository (at ``revision``,
    if given) is downloaded, and the message states which files the backend requires.
    """
    revision_option = f" --revision {revision}" if revision else ""
    command = f"uv run --extra mlx hf download {repo_id}{revision_option}"
    models = model_registry.TRUSTED_MODELS if registry is None else registry
    registered = find_registered_repository(repo_id, models)
    if registered is not None and revision == registered.revision:
        return f"{command} {' '.join(file.name for file in registered.files)}"
    return (
        f"{command} (the model must provide {CONFIG_FILE} and "
        f"{' or '.join(WEIGHT_FILES)} in MLX Whisper format)"
    )


def validate_cache_limit(limit_mib: int | None) -> int | None:
    """Check an MLX cache limit in MiB. ``None`` leaves the MLX setting unchanged.

    Raises:
        BackendConfigurationError: Not a whole number from 1 to :data:`MAX_MLX_CACHE_LIMIT_MIB`.
    """
    if limit_mib is None:
        return None
    if (
        not isinstance(limit_mib, int)
        or isinstance(limit_mib, bool)
        or not 1 <= limit_mib <= MAX_MLX_CACHE_LIMIT_MIB
    ):
        raise BackendConfigurationError(
            f"The MLX cache limit must be a whole number of MiB from 1 to "
            f"{MAX_MLX_CACHE_LIMIT_MIB}; use None to leave the MLX setting unchanged.",
            parameter="mlx_cache_limit_mib",
        )
    return limit_mib


class MlxWhisperBackend:
    """Transcription backend using ``mlx_whisper.transcribe``."""

    def __init__(
        self,
        model: str | None = None,
        *,
        revision: str | None = None,
        model_path: Path | None = None,
        mlx_cache_limit_mib: int | None = DEFAULT_MLX_CACHE_LIMIT_MIB,
        registry: Sequence[TrustedModel] | None = None,
    ) -> None:
        """Configure the backend. Nothing is imported or loaded until :meth:`prepare`.

        Args:
            model: A production alias (``medium``, ``small``) or a Hugging Face repository
                ID (``owner/name``) in the local cache. Defaults to the ``medium`` alias.
                Never interpreted as a path.
            revision: Repository revision. Defaults to the pinned revision for registered
                repositories and to the cached ``main`` for other repositories. Without
                ``model`` it applies to the default model. Cannot be combined with an alias.
            model_path: Explicit local model directory. Mutually exclusive with ``model``
                and ``revision``.
            mlx_cache_limit_mib: MLX buffer-cache limit applied during inference, or
                ``None`` to leave the existing MLX setting unchanged.
            registry: Registered models (default: :data:`~audio_processor.model_registry.
                TRUSTED_MODELS`); for tests.

        Raises:
            BackendConfigurationError: Incompatible or malformed arguments, including an
                unknown or benchmark-only alias (:class:`~audio_processor.errors.
                UntrustedModelError`).
        """
        self._registry = tuple(model_registry.TRUSTED_MODELS if registry is None else registry)
        self._cache_limit_mib = validate_cache_limit(mlx_cache_limit_mib)
        self._model_path = model_path
        self._repo: str | None = None
        self._revision: str | None = None
        self._resolved_revision: str | None = None
        self._trusted: TrustedModel | None = None
        self._integrity: IntegrityStatus = "unverified"
        self._basis: IntegrityBasis = "local-path"
        self._verification_seconds: float | None = None
        if model_path is not None:
            if model is not None or revision is not None:
                raise BackendConfigurationError(
                    "A local model path cannot be combined with a repository model or "
                    "revision; choose either a repository model or a local model path.",
                    parameter="model_path",
                )
        elif model is not None and "/" not in model:
            self._configure_alias(model, revision)
        else:
            self._configure_repository(model, revision)
        self._model_dir: Path | None = None
        self._mlx_whisper: ModuleType | None = None
        self._mlx_core: ModuleType | None = None
        self._numpy: ModuleType | None = None

    def _configure_alias(self, alias: str, revision: str | None) -> None:
        if revision is not None:
            raise BackendConfigurationError(
                f"The model alias '{alias[:40]}' selects a pinned revision and cannot be "
                "combined with a revision. Use the repository ID (owner/name) to select "
                "another revision.",
                parameter="revision",
            )
        self._pin(find_production_model(alias, self._registry))

    def _configure_repository(self, model: str | None, revision: str | None) -> None:
        default = find_production_model(DEFAULT_MODEL_ALIAS, self._registry)
        repo = default.repo if model is None else model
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
        registered = find_registered_repository(repo, self._registry)
        if revision is None and registered is not None:
            self._pin(registered)
            return
        if revision is not None and registered is not None and revision == registered.revision:
            self._pin(registered)
            return
        if model is None and revision is not None:
            owner = find_registered_revision(revision, self._registry)
            if owner is not None and owner.repo != repo:
                raise BackendConfigurationError(
                    f"Revision {revision[:12]}… is the pinned revision of {owner.repo}, not of "
                    f"the default model {repo}. Select that model explicitly, for example with "
                    f"--model {owner.alias}.",
                    parameter="revision",
                )
        self._repo = repo
        self._revision = revision
        self._basis = "custom-revision" if registered is not None else "custom-repository"

    def _pin(self, trusted: TrustedModel) -> None:
        self._trusted = trusted
        self._repo = trusted.repo
        self._revision = trusted.revision
        self._integrity = "pending"
        self._basis = "registered-pin"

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

    @property
    def provenance(self) -> ModelProvenance:
        """Alias, integrity status and cache configuration (no local paths)."""
        return ModelProvenance(
            alias=None if self._trusted is None else self._trusted.alias,
            integrity=self._integrity,
            integrity_basis=self._basis,
            verification_seconds=self._verification_seconds,
            mlx_cache_limit_mib=self._cache_limit_mib,
        )

    def prepare(self) -> None:
        """Check platform, optional dependencies and local model files. Downloads nothing.

        A registered pinned model is verified by SHA-256 here, before it can be loaded.

        Raises:
            BackendUnavailableError: Unsupported platform, or an optional dependency is
                missing or fails to load (including native library errors).
            ModelNotAvailableError: The model is not available locally or is invalid.
            ModelIntegrityError: A registered model's files do not match its checksums.
        """
        if not is_supported_platform():
            raise BackendUnavailableError(
                "MLX Whisper requires macOS on Apple Silicon (arm64); "
                f"this system is {platform.system()}/{platform.machine()}."
            )
        mlx_whisper = _import_optional("mlx_whisper")
        numpy = _import_optional("numpy")
        model_dir = self._resolve_model_dir()
        core = None if self._cache_limit_mib is None else _import_mlx_core()
        self._mlx_whisper, self._numpy, self._model_dir, self._mlx_core = (
            mlx_whisper,
            numpy,
            model_dir,
            core,
        )
        logger.info(
            "audio.model.prepared",
            extra={
                "model": self.model_id,
                "model_alias": self.provenance.alias,
                "model_integrity": self._integrity,
                "model_integrity_basis": self._basis,
                "mlx_cache_limit_mib": self._cache_limit_mib,
            },
        )

    def transcribe(self, audio_path: Path, options: TranscriptionOptions) -> BackendTranscription:
        """Transcribe a mono 16 kHz signed 16-bit PCM WAV file.

        Inference runs under a process-wide lock with the configured MLX cache limit, and
        the previous limit is restored afterwards (also after errors and interrupts).
        """
        mlx_whisper, numpy, model_dir = self._ensure_prepared()
        audio = _read_pcm16_wav(audio_path, numpy)
        with _INFERENCE_LOCK, _mlx_cache_limit(self._mlx_core, self._cache_limit_mib):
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
        if (
            self._mlx_whisper is None
            or self._numpy is None
            or self._model_dir is None
            or (self._cache_limit_mib is not None and self._mlx_core is None)
        ):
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
                f"{download_command(repo, self._revision, self._registry)}"
            ) from error
        if self._revision is None and _COMMIT.fullmatch(snapshot.name):
            self._resolved_revision = snapshot.name  # the commit the cached branch points to
        if self._trusted is not None:
            self._verify(snapshot, self._trusted)
        return _validate_model_dir(snapshot, self.model_id)

    def _verify(self, snapshot: Path, trusted: TrustedModel) -> None:
        """Hash the files the loader will read; fail closed. Never falls back."""
        started = time.perf_counter()
        try:
            verify_model(snapshot, trusted)
        except ModelIntegrityError:
            self._integrity = "failed"
            logger.warning(
                "audio.model.integrity_failed",
                extra={"model": self.model_id, "model_alias": trusted.alias},
            )
            raise
        self._integrity = "verified"
        self._verification_seconds = round(time.perf_counter() - started, 3)


def _import_mlx_core() -> ModuleType:
    """Import ``mlx.core`` (installed with ``mlx-whisper``) and check the cache-limit API."""
    core = _import_optional("mlx.core")
    if not callable(getattr(core, "set_cache_limit", None)):
        raise BackendUnavailableError(
            f"The installed MLX does not provide set_cache_limit. {_INSTALL_HINT}"
        )
    return core


@contextmanager
def _mlx_cache_limit(core: ModuleType | None, limit_mib: int | None) -> Iterator[None]:
    """Apply ``limit_mib`` around the block and restore the previous MLX limit afterwards.

    ``None`` leaves the MLX setting untouched. The previous limit is restored after success,
    exceptions and ``KeyboardInterrupt``. A failure to restore it is logged, and raised
    only when the block itself succeeded, so it never hides the original error.
    """
    if core is None or limit_mib is None:
        yield
        return
    try:
        previous = int(core.set_cache_limit(limit_mib * _MIB))
    except Exception as error:
        raise BackendUnavailableError(
            f"Could not apply the MLX cache limit ({type(error).__name__})."
        ) from error
    try:
        yield
    except BaseException:
        _restore_cache_limit(core, previous, raise_errors=False)
        raise
    _restore_cache_limit(core, previous, raise_errors=True)


def _restore_cache_limit(core: ModuleType, previous: int, *, raise_errors: bool) -> None:
    try:
        core.set_cache_limit(previous)
    except Exception as error:
        logger.warning("mlx.cache_limit.restore_failed", extra={"error_type": type(error).__name__})
        if raise_errors:
            raise BackendUnavailableError(
                f"Could not restore the previous MLX cache limit ({type(error).__name__})."
            ) from error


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
