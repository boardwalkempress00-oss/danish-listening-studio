"""Shared registry of pinned MLX Whisper models and SHA-256 integrity verification.

Production transcription (:mod:`audio_processor.mlx_backend`) and the benchmark harness
(:mod:`audio_processor.benchmark`) use this one registry, so each model revision and file
checksum is defined exactly once.

Every registered model is listed in :data:`TRUSTED_MODELS` with the SHA-256 and size of its
``config.json`` and weights file at an immutable revision. Before a registered model is
loaded, :func:`verify_model` hashes the **contents** of the files the loader will read and
fails closed on any missing file, size or hash mismatch, ambiguous weights or invalid
metadata.

Production use is restricted by alias: only models with ``production=True`` (the default
``medium`` and the explicit fallback ``small``) can be selected by alias in production. The
other aliases are reserved for benchmarking. This restriction applies to aliases only:
custom repositories and local model directories stay supported by the production backend,
and are reported as unverified because no trusted checksums exist for them.

Trust basis (recorded 2026-12-02): weight hashes are the Git LFS SHA-256 values that Hugging
Face reports for the pinned commit; config hashes were computed from the file at that commit,
whose Git blob ID matched the commit tree. These pins detect corruption or substitution after
they were recorded; they do not prove who built the conversion.

Cache file names are never used as evidence: huggingface-hub 2.x stores contents in a shared
blob store under names that are not the file's SHA-256. Nothing here downloads models or
imports optional dependencies.
"""

import hashlib
import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, PositiveInt

from audio_processor.errors import (
    ModelIntegrityError,
    ModelNotAvailableError,
    UntrustedModelError,
)

CONFIG_FILE = "config.json"
#: Weight files MLX Whisper can load; it prefers ``weights.safetensors`` when both exist.
WEIGHT_FILES = ("weights.safetensors", "weights.npz")
#: Whisper vocabulary size of multilingual models; English-only (.en) models use 51864.
MULTILINGUAL_MIN_VOCAB = 51865
#: Hugging Face repository ID: ``owner/name``, ASCII only.
REPO_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")

#: Production default model alias.
DEFAULT_MODEL_ALIAS = "medium"
#: Production fallback, used only when selected explicitly (never automatically).
FALLBACK_MODEL_ALIAS = "small"

_CHUNK_BYTES = 1024 * 1024
_CONFIG_DIMENSIONS = (
    "n_mels",
    "n_audio_ctx",
    "n_audio_state",
    "n_audio_head",
    "n_audio_layer",
    "n_vocab",
    "n_text_ctx",
    "n_text_state",
    "n_text_head",
    "n_text_layer",
)
_PROVENANCE = (
    "Weights: Hugging Face Git LFS SHA-256 at the pinned commit. Config: SHA-256 of the file at "
    "the pinned commit, Git blob ID cross-checked. Recorded 2026-12-02."
)


class TrustedFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Literal["config.json", "weights.npz", "weights.safetensors"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: PositiveInt


class TrustedModel(BaseModel):
    """Expected files of one immutable model revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    alias: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,40}$")
    repo: str = Field(pattern=REPO_ID_PATTERN.pattern)
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    config: TrustedFile
    weights: TrustedFile
    precision: str
    #: Whether the alias may be selected in production (otherwise benchmark-only).
    production: bool = False
    provenance: str = _PROVENANCE

    @property
    def files(self) -> tuple[TrustedFile, TrustedFile]:
        return (self.config, self.weights)

    @property
    def model_id(self) -> str:
        return f"{self.repo}@{self.revision}"


TRUSTED_MODELS: tuple[TrustedModel, ...] = (
    TrustedModel(
        alias="small",
        repo="mlx-community/whisper-small-mlx",
        revision="45f3915923c7a79a5a5b5a7d909d39aeb0e5630e",
        config=TrustedFile(
            name="config.json",
            sha256="e8f58e638208af66d5d5d67801259dc7a12d199e971967a9f9d33a8e3635668e",
            size_bytes=266,
        ),
        weights=TrustedFile(
            name="weights.npz",
            sha256="55b6674c9b339702d486e2b1573839a66f8ec8f821ed2886993ef717a86b09f5",
            size_bytes=481_307_592,
        ),
        precision="float16",
        production=True,
    ),
    TrustedModel(
        alias="medium",
        repo="mlx-community/whisper-medium-mlx",
        revision="7fc08c4eac4c316526498f147dfdee6f6303f975",
        config=TrustedFile(
            name="config.json",
            sha256="3ff0b3f17a5a3a614327ffd835a3c8f6c78f39cbd39e84dbff4b0ae267c4d2e4",
            size_bytes=268,
        ),
        weights=TrustedFile(
            name="weights.npz",
            sha256="10b597c2bcb1bcc38b2d3d24cd4f0885f461a7cd70e8444d6ad5a763ece549ea",
            size_bytes=1_524_924_912,
        ),
        precision="float16",
        production=True,
    ),
    TrustedModel(
        alias="large-v3-turbo",
        repo="mlx-community/whisper-large-v3-turbo",
        revision="a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb",
        config=TrustedFile(
            name="config.json",
            sha256="b34fc29e4e11e0a25e812775dd67f4dd16fc2c8eb43d28ae25ff7d660ecb6379",
            size_bytes=268,
        ),
        weights=TrustedFile(
            name="weights.safetensors",
            sha256="951ed3fc1203e6a62467abb2144a96ce7eafca8fa77e3704fdb8635ff3e7f8a6",
            size_bytes=1_613_977_612,
        ),
        precision="float16",
    ),
    TrustedModel(
        alias="large-v3",
        repo="mlx-community/whisper-large-v3-mlx",
        revision="49e6aa286ad60c14352c404340ded53710378a11",
        config=TrustedFile(
            name="config.json",
            sha256="34982ce6ae286095000f82ae9583b3431639e8b092bf60c961f203745e6500e3",
            size_bytes=269,
        ),
        weights=TrustedFile(
            name="weights.npz",
            sha256="05ff791ce3630fae47e7c51004e9666204d786246ec07cac6110af768099b40d",
            size_bytes=3_083_520_416,
        ),
        precision="float16",
    ),
)


def find_trusted_model(
    selector: str, registry: Sequence[TrustedModel] = TRUSTED_MODELS
) -> TrustedModel:
    """Look up a model by alias (``small``) or ``owner/name@revision``. Fails closed."""
    for model in registry:
        if selector in (model.alias, model.model_id):
            return model
    known = ", ".join(model.alias for model in registry)
    raise UntrustedModelError(
        f"No trusted hashes are registered for model '{selector[:120]}'. Use one of: {known}, "
        "or owner/name@revision with a registered full commit revision."
    )


def production_aliases(registry: Sequence[TrustedModel] = TRUSTED_MODELS) -> tuple[str, ...]:
    """Aliases that may be selected in production, in registry order."""
    return tuple(model.alias for model in registry if model.production)


def find_production_model(
    alias: str, registry: Sequence[TrustedModel] = TRUSTED_MODELS
) -> TrustedModel:
    """Look up a production model by alias. Fails closed.

    Raises:
        UntrustedModelError: The alias is unknown, or reserved for benchmarking.
    """
    allowed = ", ".join(production_aliases(registry))
    for model in registry:
        if model.alias == alias:
            if model.production:
                return model
            raise UntrustedModelError(
                f"Model alias '{alias}' is reserved for benchmarking; production aliases are: "
                f"{allowed}. Custom models can still be selected by repository ID (owner/name) "
                "or local model path.",
                parameter="model",
            )
    raise UntrustedModelError(
        f"'{alias[:40]}' is not a Hugging Face repository ID of the form 'owner/name', nor a "
        f"production model alias ({allowed}).",
        parameter="model",
    )


def find_registered_repository(
    repo: str, registry: Sequence[TrustedModel] = TRUSTED_MODELS
) -> TrustedModel | None:
    """The registry entry for a repository ID, or ``None`` for a custom repository."""
    return next((model for model in registry if model.repo == repo), None)


def find_registered_revision(
    revision: str, registry: Sequence[TrustedModel] = TRUSTED_MODELS
) -> TrustedModel | None:
    """The registry entry pinned to ``revision``, or ``None``."""
    return next((model for model in registry if model.revision == revision), None)


def hub_cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    """The Hugging Face hub cache: ``HF_HUB_CACHE``, else ``HF_HOME/hub``, else the default."""
    environment = os.environ if environ is None else environ
    if cache := environment.get("HF_HUB_CACHE"):
        return Path(cache).expanduser()
    if home := environment.get("HF_HOME"):
        return Path(home).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def snapshot_dir(cache_dir: Path, model: TrustedModel) -> Path:
    """Snapshot directory of ``model`` in a Hugging Face hub cache (layout only, no I/O)."""
    owner, name = model.repo.split("/", 1)
    return cache_dir / f"models--{owner}--{name}" / "snapshots" / model.revision


class VerifiedFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    sha256: str
    size_bytes: NonNegativeInt


class VerifiedModel(BaseModel):
    """Result of a successful verification. Paths are kept out of reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    revision: str
    files: tuple[VerifiedFile, ...]
    storage_bytes: NonNegativeInt
    verification_seconds: NonNegativeFloat


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def verify_model(directory: Path, model: TrustedModel) -> VerifiedModel:
    """Verify the files in ``directory`` against ``model`` before loading. Fails closed.

    Raises:
        ModelNotAvailableError: The directory or an expected file is missing.
        ModelIntegrityError: A size or hash differs, another weights file is present (MLX
            Whisper would load ``weights.safetensors`` in preference to ``weights.npz``),
            or ``config.json`` is not a valid multilingual Whisper configuration.
    """
    started = time.perf_counter()
    if not directory.is_dir():
        raise ModelNotAvailableError(
            f"Model {model.model_id} is not in the local Hugging Face cache. Models are never "
            "downloaded automatically. After approval, download exactly these files: "
            f"uv run --extra mlx hf download {model.repo} --revision {model.revision} "
            f"{model.config.name} {model.weights.name}"
        )
    for name in WEIGHT_FILES:
        if name != model.weights.name and (directory / name).exists():
            raise ModelIntegrityError(
                f"Model {model.model_id} has an unexpected {name}; MLX Whisper could load it "
                f"instead of the verified {model.weights.name}. Remove the snapshot and "
                "download the pinned files again."
            )
    verified: list[VerifiedFile] = []
    for expected in model.files:
        path = directory / expected.name
        if not path.is_file():
            raise ModelNotAvailableError(f"Model {model.model_id} is missing {expected.name}.")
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
        verified.append(VerifiedFile(name=expected.name, sha256=actual, size_bytes=size))
    _check_config(directory / model.config.name, model)
    return VerifiedModel(
        repo=model.repo,
        revision=model.revision,
        files=tuple(verified),
        storage_bytes=sum(file.size_bytes for file in verified),
        verification_seconds=time.perf_counter() - started,
    )


def _check_config(path: Path, model: TrustedModel) -> None:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ModelIntegrityError(f"config.json of {model.model_id} is not valid JSON.") from error
    if not isinstance(config, dict) or config.get("model_type") != "whisper":
        raise ModelIntegrityError(f"config.json of {model.model_id} is not a Whisper config.")
    for key in _CONFIG_DIMENSIONS:
        value = config.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ModelIntegrityError(
                f"config.json of {model.model_id} has an invalid or missing '{key}'."
            )
    if config["n_vocab"] < MULTILINGUAL_MIN_VOCAB:
        raise ModelIntegrityError(
            f"{model.model_id} is English-only (n_vocab={config['n_vocab']})."
        )
