"""The shared model registry: preserved pins, production aliases and benchmark compatibility."""

import re
from pathlib import Path

import pytest

from audio_processor import benchmark, errors, mlx_backend, model_registry
from audio_processor.benchmark import integrity
from audio_processor.model_registry import (
    DEFAULT_MODEL_ALIAS,
    FALLBACK_MODEL_ALIAS,
    TRUSTED_MODELS,
    find_production_model,
    find_registered_repository,
    find_registered_revision,
    find_trusted_model,
    production_aliases,
)

pytestmark = pytest.mark.security

SOURCE_ROOT = Path(model_registry.__file__).resolve().parent

#: The pins recorded on 2026-12-02 (Step 3.9.4C). Any change here must be deliberate.
EXPECTED_PINS = {
    "small": (
        "mlx-community/whisper-small-mlx",
        "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e",
        ("e8f58e638208af66d5d5d67801259dc7a12d199e971967a9f9d33a8e3635668e", 266),
        (
            "weights.npz",
            "55b6674c9b339702d486e2b1573839a66f8ec8f821ed2886993ef717a86b09f5",
            481_307_592,
        ),
    ),
    "medium": (
        "mlx-community/whisper-medium-mlx",
        "7fc08c4eac4c316526498f147dfdee6f6303f975",
        ("3ff0b3f17a5a3a614327ffd835a3c8f6c78f39cbd39e84dbff4b0ae267c4d2e4", 268),
        (
            "weights.npz",
            "10b597c2bcb1bcc38b2d3d24cd4f0885f461a7cd70e8444d6ad5a763ece549ea",
            1_524_924_912,
        ),
    ),
    "large-v3-turbo": (
        "mlx-community/whisper-large-v3-turbo",
        "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb",
        ("b34fc29e4e11e0a25e812775dd67f4dd16fc2c8eb43d28ae25ff7d660ecb6379", 268),
        (
            "weights.safetensors",
            "951ed3fc1203e6a62467abb2144a96ce7eafca8fa77e3704fdb8635ff3e7f8a6",
            1_613_977_612,
        ),
    ),
    "large-v3": (
        "mlx-community/whisper-large-v3-mlx",
        "49e6aa286ad60c14352c404340ded53710378a11",
        ("34982ce6ae286095000f82ae9583b3431639e8b092bf60c961f203745e6500e3", 269),
        (
            "weights.npz",
            "05ff791ce3630fae47e7c51004e9666204d786246ec07cac6110af768099b40d",
            3_083_520_416,
        ),
    ),
}


def test_all_existing_pins_are_preserved_exactly() -> None:
    actual = {
        model.alias: (
            model.repo,
            model.revision,
            (model.config.sha256, model.config.size_bytes),
            (model.weights.name, model.weights.sha256, model.weights.size_bytes),
        )
        for model in TRUSTED_MODELS
    }

    assert actual == EXPECTED_PINS
    assert [model.alias for model in TRUSTED_MODELS] == list(EXPECTED_PINS)


def test_medium_is_the_default_and_small_the_explicit_fallback() -> None:
    assert (DEFAULT_MODEL_ALIAS, FALLBACK_MODEL_ALIAS) == ("medium", "small")
    assert production_aliases() == ("small", "medium")
    assert find_production_model(DEFAULT_MODEL_ALIAS).repo == "mlx-community/whisper-medium-mlx"
    assert find_production_model(FALLBACK_MODEL_ALIAS).repo == "mlx-community/whisper-small-mlx"


def test_production_defaults_are_derived_from_the_registry() -> None:
    medium = find_trusted_model("medium")

    assert medium.repo == mlx_backend.DEFAULT_MODEL_REPO
    assert medium.revision == mlx_backend.DEFAULT_MODEL_REVISION
    assert mlx_backend.DEFAULT_MODEL_FILES == ("config.json", "weights.npz")
    assert mlx_backend.DEFAULT_MLX_CACHE_LIMIT_MIB == 1024


@pytest.mark.parametrize("alias", ["large-v3-turbo", "large-v3"])
def test_large_models_are_benchmark_only_aliases(alias: str) -> None:
    assert find_trusted_model(alias).production is False  # still usable by the benchmark

    with pytest.raises(errors.UntrustedModelError, match="reserved for benchmarking") as info:
        find_production_model(alias)

    assert info.value.parameter == "model"
    assert "repository ID (owner/name)" in str(info.value)  # custom repositories remain


@pytest.mark.parametrize("alias", ["tiny", "Medium", "medium ", "small.en"])
def test_unknown_aliases_fail_closed(alias: str) -> None:
    with pytest.raises(
        errors.UntrustedModelError, match="not a Hugging Face repository ID"
    ) as info:
        find_production_model(alias)

    assert "production model alias (small, medium)" in str(info.value)
    assert info.value.parameter == "model"


def test_registered_repositories_and_revisions_are_found() -> None:
    medium = find_trusted_model("medium")

    assert find_registered_repository(medium.repo) == medium
    assert find_registered_repository("someone/whisper-da") is None
    assert find_registered_revision(medium.revision) == medium
    assert find_registered_revision("main") is None


def test_revisions_and_checksums_are_defined_only_in_the_registry() -> None:
    """No production or benchmark module duplicates a pinned revision or checksum."""
    pins = {model.revision for model in TRUSTED_MODELS} | {
        file.sha256 for model in TRUSTED_MODELS for file in model.files
    }
    offenders = {
        str(path.relative_to(SOURCE_ROOT))
        for path in SOURCE_ROOT.rglob("*.py")
        if path.name != "model_registry.py"
        and pins & set(re.findall(r"[0-9a-f]{40,64}", path.read_text(encoding="utf-8")))
    }

    assert offenders == set()


def test_benchmark_imports_are_the_same_objects() -> None:
    """Benchmark code, its tests and stored reports keep working through re-exports."""
    assert integrity.TRUSTED_MODELS is model_registry.TRUSTED_MODELS
    for name in (
        "TrustedFile",
        "TrustedModel",
        "VerifiedFile",
        "VerifiedModel",
        "find_trusted_model",
        "hub_cache_dir",
        "sha256_file",
        "snapshot_dir",
        "verify_model",
    ):
        assert getattr(integrity, name) is getattr(model_registry, name), name
    assert benchmark.ModelIntegrityError is errors.ModelIntegrityError
    assert benchmark.UntrustedModelError is errors.UntrustedModelError


def test_error_hierarchy_keeps_cli_mappings() -> None:
    # Production: an unknown alias is a configuration error (exit 2); an integrity failure
    # is a processing error (exit 1).
    assert issubclass(errors.UntrustedModelError, errors.BackendConfigurationError)
    assert issubclass(errors.ModelIntegrityError, errors.TranscriptionError)
    assert not issubclass(errors.ModelIntegrityError, errors.BackendConfigurationError)
    # The benchmark's own constructor call (without a parameter) still works.
    assert errors.UntrustedModelError("x").parameter is None
