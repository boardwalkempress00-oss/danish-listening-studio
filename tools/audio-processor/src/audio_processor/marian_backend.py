"""Local Danish-to-English translation with an OPUS-MT Marian model (Transformers, PyTorch).

Model: ``Helsinki-NLP/opus-mt-tc-big-gmq-en`` (transformer-big, North Germanic to English,
CC-BY-4.0), pinned to an immutable revision. Its model card reports BLEU 65.9 / chrF 0.783
on Tatoeba dan-eng and BLEU 49.3 / chrF 0.723 on FLORES-101 dan-eng. See ADR 0007.

Safety properties, mirroring the Whisper backend:

- **Never downloads.** The model is read from the local Hugging Face cache snapshot of the
  pinned revision (or an explicit local directory); Transformers is called with
  ``local_files_only=True``.
- **Verified before loading.** Every file the loader reads is hashed (SHA-256) and compared
  with the pinned size and hash; any mismatch fails closed.
- **No pickle.** Weights are loaded only from ``model.safetensors`` (``use_safetensors=True``);
  ``pytorch_model.bin`` is never read.
- **Optional dependencies** (``torch``, ``transformers``, ``sentencepiece``) are imported only
  in :meth:`MarianTranslationBackend.prepare`, so the base package works without them.
"""

import importlib
import logging
import os
import platform
import sys
import time
import warnings
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    ModelIntegrityError,
    ModelNotAvailableError,
    TranslationError,
)
from audio_processor.model_registry import REPO_ID_PATTERN, hub_cache_dir, sha256_file
from audio_processor.translation import SOURCE_LANGUAGE, TARGET_LANGUAGE

logger = logging.getLogger(__name__)

BACKEND_NAME = "transformers-marian"
_INSTALL_HINT = "Install the translation extra with: uv sync --locked --extra translate"
Device = Literal["auto", "cpu", "mps"]


class TranslationFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: PositiveInt


class TranslationModel(BaseModel):
    """Expected files of one immutable translation model revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    alias: str
    repo: str = Field(pattern=REPO_ID_PATTERN.pattern)
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    license: str
    files: tuple[TranslationFile, ...]

    @property
    def model_id(self) -> str:
        return f"{self.repo}@{self.revision}"

    @property
    def storage_bytes(self) -> int:
        return sum(file.size_bytes for file in self.files)


#: Pinned 2026-12-03. LFS files: Hugging Face LFS SHA-256 at the commit. Other files: SHA-256
#: of the file at the commit, cross-checked against its Git blob ID in the commit tree.
TRANSLATION_MODEL = TranslationModel(
    alias="opus-mt-gmq-en",
    repo="Helsinki-NLP/opus-mt-tc-big-gmq-en",
    revision="b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380",
    license="CC-BY-4.0",
    files=(
        TranslationFile(
            name="config.json",
            sha256="1db6816a57bbf08c8d70f496d9e4286861c522c04cb522a37beb9914f486bd10",
            size_bytes=1_076,
        ),
        TranslationFile(
            name="generation_config.json",
            sha256="9cb716c5798e3b715b1dbfeb4f26e24b7ada31aa24fd91b60a2af64cde024d53",
            size_bytes=301,
        ),
        TranslationFile(
            name="model.safetensors",
            sha256="1f80a083b4af716e1aa5bb6b278d6626e408874d62a6d4d5b31ab2147db8ee32",
            size_bytes=465_012_530,
        ),
        TranslationFile(
            name="source.spm",
            sha256="20dd2029ff0a4b6dd7b89442035d57fb03e9a9efbbd36543d5aae5e2aa866bad",
            size_bytes=799_747,
        ),
        TranslationFile(
            name="special_tokens_map.json",
            sha256="09059cedc26bc46bc09a52f05b92d4922e11917e87f3b92059bb1a63a59ab2c4",
            size_bytes=65,
        ),
        TranslationFile(
            name="target.spm",
            sha256="c51247265dd2c7773c3be3669b63c5152ce145baeb54a17975145309eb422cf2",
            size_bytes=795_929,
        ),
        TranslationFile(
            name="tokenizer_config.json",
            sha256="cab63c1fcedd42449289eefcd9a597ce76d4cd17bb80ab6fe788893a48cfdf8e",
            size_bytes=339,
        ),
        TranslationFile(
            name="vocab.json",
            sha256="8b7849db4c9ac7c8ba7f2ad83f298a505875ac586f55b75b1a158585fefccd0c",
            size_bytes=1_340_611,
        ),
    ),
)

#: Files a local (unverified) model directory must provide.
REQUIRED_FILES = ("config.json", "model.safetensors", "source.spm", "target.spm", "vocab.json")


def download_command(model: TranslationModel = TRANSLATION_MODEL) -> str:
    files = " ".join(file.name for file in model.files)
    return f"uv run --extra translate hf download {model.repo} --revision {model.revision} {files}"


def is_supported_platform() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def verify_translation_model(directory: Path, model: TranslationModel = TRANSLATION_MODEL) -> None:
    """Hash every pinned file in ``directory``; fail closed on any difference.

    Raises:
        ModelNotAvailableError: The directory or a file is missing.
        ModelIntegrityError: A size or SHA-256 differs.
    """
    if not directory.is_dir():
        raise ModelNotAvailableError(
            f"Translation model {model.model_id} is not in the local Hugging Face cache. "
            "Models are never downloaded automatically. After approval, download exactly "
            f"these files: {download_command(model)}"
        )
    for expected in model.files:
        path = directory / expected.name
        if not path.is_file():
            raise ModelNotAvailableError(
                f"Translation model {model.model_id} is missing {expected.name}. "
                f"Download the pinned files with: {download_command(model)}"
            )
        size = path.stat().st_size
        if size != expected.size_bytes:
            raise ModelIntegrityError(
                f"{expected.name} of {model.model_id} has {size} bytes, expected "
                f"{expected.size_bytes}."
            )
        actual = sha256_file(path)
        if actual != expected.sha256:
            raise ModelIntegrityError(
                f"{expected.name} of {model.model_id} has SHA-256 {actual[:16]}…, expected "
                f"{expected.sha256[:16]}…. Refusing to load it."
            )


#: Decoding defaults. They are part of the batch processing profile (output-affecting).
DEFAULT_NUM_BEAMS = 4
DEFAULT_MAX_NEW_TOKENS = 256


class MarianTranslationBackend:
    """Danish-to-English segment translation with the pinned OPUS-MT model.

    Args:
        model_path: A local model directory instead of the pinned cached model. It is not
            verified (no trusted checksums) and is reported as ``local:<directory name>``.
        device: ``auto`` (Apple GPU through MPS when available, otherwise CPU), ``cpu`` or
            ``mps``.
        num_beams: Beam width (the model's default is 4).
        max_new_tokens: Upper bound on the length of one translation.
    """

    def __init__(
        self,
        *,
        model_path: Path | None = None,
        device: Device = "auto",
        num_beams: int = DEFAULT_NUM_BEAMS,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
        model: TranslationModel = TRANSLATION_MODEL,
    ) -> None:
        if device not in ("auto", "cpu", "mps"):
            raise BackendConfigurationError(f"Unknown device '{device}'.", parameter="device")
        if not 1 <= num_beams <= 16:
            raise BackendConfigurationError(
                "num_beams must be from 1 to 16.", parameter="num_beams"
            )
        if not 1 <= max_new_tokens <= 512:
            raise BackendConfigurationError(
                "max_new_tokens must be from 1 to 512.", parameter="max_new_tokens"
            )
        self._model_path = model_path
        self._device_choice: Device = device
        self._num_beams = num_beams
        self._max_new_tokens = max_new_tokens
        self._model = model
        self._torch: ModuleType | None = None
        self._tokenizer: Any = None  # transformers.MarianTokenizer (optional dependency)
        self._network: Any = None  # transformers.MarianMTModel (optional dependency)
        self._device: str | None = None
        self._integrity: Literal["pending", "verified", "unverified"] = (
            "unverified" if model_path is not None else "pending"
        )

    @property
    def name(self) -> str:
        return BACKEND_NAME

    @property
    def model_id(self) -> str:
        if self._model_path is not None:
            return f"local:{self._model_path.name}"
        return self._model.model_id

    @property
    def model_repo(self) -> str:
        return self.model_id if self._model_path is not None else self._model.repo

    @property
    def model_revision(self) -> str | None:
        return None if self._model_path is not None else self._model.revision

    @property
    def integrity(self) -> str:
        return self._integrity

    @property
    def device(self) -> str | None:
        return self._device

    @property
    def source_language(self) -> str:
        return SOURCE_LANGUAGE

    @property
    def target_language(self) -> str:
        return TARGET_LANGUAGE

    def prepare(self) -> None:
        """Verify and load the model offline.

        Raises:
            BackendUnavailableError: Unsupported platform or missing optional dependencies.
            ModelNotAvailableError: The model is not available locally.
            ModelIntegrityError: The pinned files do not match their checksums.
        """
        if self._network is not None:
            return
        if not is_supported_platform():
            raise BackendUnavailableError(
                "Local translation is supported on macOS with Apple Silicon (arm64); "
                f"this system is {platform.system()}/{platform.machine()}."
            )
        directory = self._resolve_directory()
        torch = _import_optional("torch")
        transformers = _import_optional("transformers")
        _import_optional("sentencepiece")
        device = self._select_device(torch)
        transformers.utils.logging.set_verbosity_error()
        transformers.utils.logging.disable_progress_bar()
        started = time.perf_counter()
        try:
            with warnings.catch_warnings():
                # Optional Moses punctuation normalizer; the model works without it.
                warnings.filterwarnings("ignore", message=".*sacremoses.*")
                tokenizer = transformers.MarianTokenizer.from_pretrained(
                    str(directory), local_files_only=True
                )
            network = transformers.MarianMTModel.from_pretrained(
                str(directory), local_files_only=True, use_safetensors=True
            )
            network.eval()
            network.to(device)
        except Exception as error:
            raise ModelNotAvailableError(
                f"Translation model {self.model_id} could not be loaded ({type(error).__name__})."
            ) from error
        self._torch, self._tokenizer, self._network, self._device = (
            torch,
            tokenizer,
            network,
            device,
        )
        logger.info(
            "translation.model.prepared",
            extra={
                "model": self.model_id,
                "model_integrity": self._integrity,
                "device": device,
                "load_seconds": round(time.perf_counter() - started, 3),
            },
        )

    def translate(self, texts: Sequence[str]) -> list[str]:
        if not texts:
            return []
        if self._network is None or self._torch is None:
            self.prepare()
        torch, tokenizer, network = self._torch, self._tokenizer, self._network
        if torch is None or network is None:
            raise BackendUnavailableError("Translation backend could not be prepared.")
        try:
            with torch.inference_mode():
                batch = tokenizer(
                    list(texts), return_tensors="pt", padding=True, truncation=True
                ).to(self._device)
                generated = network.generate(
                    **batch,
                    num_beams=self._num_beams,
                    max_new_tokens=self._generation_limit(network),
                    do_sample=False,
                )
            decoded = tokenizer.batch_decode(generated, skip_special_tokens=True)
        except Exception as error:
            raise TranslationError(f"Translation failed: {type(error).__name__}.") from error
        return [str(text) for text in decoded]

    def _generation_limit(self, network: Any) -> int:
        """``max_new_tokens``, capped below the model's position-embedding limit."""
        positions = getattr(network.config, "max_position_embeddings", None)
        if isinstance(positions, int) and positions > 1:
            return min(self._max_new_tokens, positions - 1)
        return self._max_new_tokens

    def _resolve_directory(self) -> Path:
        if self._model_path is not None:
            label = self.model_id
            missing = [name for name in REQUIRED_FILES if not (self._model_path / name).is_file()]
            if not self._model_path.is_dir() or missing:
                raise ModelNotAvailableError(
                    f"Local translation model {label} must be a directory containing "
                    f"{', '.join(REQUIRED_FILES)}."
                )
            return self._model_path
        owner, name = self._model.repo.split("/", 1)
        snapshot = hub_cache_dir() / f"models--{owner}--{name}" / "snapshots" / self._model.revision
        verify_translation_model(snapshot, self._model)
        self._integrity = "verified"
        return snapshot

    def _select_device(self, torch: ModuleType) -> str:
        mps = bool(torch.backends.mps.is_available())
        if self._device_choice == "mps" and not mps:
            raise BackendUnavailableError("The Apple GPU (MPS) is not available to PyTorch.")
        if self._device_choice == "cpu" or not mps:
            return "cpu"
        return "mps"


def _import_optional(module_name: str) -> ModuleType:
    """Import an optional dependency; wrap environment problems (type name only, no paths)."""
    try:
        return importlib.import_module(module_name)
    except ImportError as error:
        reason = "is not installed" if isinstance(error, ModuleNotFoundError) else "failed"
        raise BackendUnavailableError(
            f"Optional dependency '{module_name}' {reason} ({type(error).__name__}). "
            f"{_INSTALL_HINT}"
        ) from error
    except OSError as error:
        raise BackendUnavailableError(
            f"Optional dependency '{module_name}' could not load a native library "
            f"({type(error).__name__}). {_INSTALL_HINT}"
        ) from error


#: Variables that keep Hugging Face libraries offline in worker processes.
OFFLINE_ENVIRONMENT = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "TOKENIZERS_PARALLELISM": "false",
}


def offline_environment() -> dict[str, str]:
    return {**os.environ, **OFFLINE_ENVIRONMENT}
