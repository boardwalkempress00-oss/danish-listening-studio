"""Benchmark-level model integrity verification (M3) on synthetic snapshots."""

import json
import re
from pathlib import Path

import pytest

from audio_processor.benchmark import ModelIntegrityError, UntrustedModelError
from audio_processor.benchmark.integrity import (
    TRUSTED_MODELS,
    find_trusted_model,
    hub_cache_dir,
    snapshot_dir,
    verify_model,
)
from audio_processor.errors import ModelNotAvailableError
from audio_processor.mlx_backend import DEFAULT_MODEL_REPO, DEFAULT_MODEL_REVISION, WEIGHT_FILES
from tests.benchmark_support import VALID_CONFIG, make_snapshot

pytestmark = pytest.mark.security


def test_registry_pins_immutable_revisions_with_full_hashes() -> None:
    aliases = [model.alias for model in TRUSTED_MODELS]
    assert aliases == ["small", "medium", "large-v3-turbo", "large-v3"]
    for model in TRUSTED_MODELS:
        assert re.fullmatch(r"[0-9a-f]{40}", model.revision)
        assert model.config.name == "config.json"
        assert model.weights.name in WEIGHT_FILES
        assert model.precision == "float16"
        for file in model.files:
            assert re.fullmatch(r"[0-9a-f]{64}", file.sha256)
            assert file.size_bytes > 0
    assert len({model.model_id for model in TRUSTED_MODELS}) == len(TRUSTED_MODELS)


def test_registry_medium_matches_the_production_default_pin() -> None:
    medium = find_trusted_model("medium")

    assert (medium.repo, medium.revision) == (DEFAULT_MODEL_REPO, DEFAULT_MODEL_REVISION)
    assert medium.weights.name == "weights.npz"


def test_models_are_found_by_alias_or_pinned_id() -> None:
    turbo = find_trusted_model("large-v3-turbo")

    assert find_trusted_model(turbo.model_id) == turbo
    assert turbo.weights.name == "weights.safetensors"


@pytest.mark.parametrize(
    "selector",
    [
        "tiny",
        "mlx-community/whisper-small-mlx",  # no revision
        "mlx-community/whisper-small-mlx@main",  # mutable branch
        "mlx-community/whisper-small-mlx@" + "0" * 40,  # unregistered commit
    ],
)
def test_unregistered_models_fail_closed(selector: str) -> None:
    with pytest.raises(UntrustedModelError, match="No trusted hashes"):
        find_trusted_model(selector)


def test_hub_cache_location_follows_hugging_face_precedence(tmp_path: Path) -> None:
    assert hub_cache_dir({"HF_HUB_CACHE": str(tmp_path / "c"), "HF_HOME": "x"}) == tmp_path / "c"
    assert hub_cache_dir({"HF_HOME": str(tmp_path)}) == tmp_path / "hub"
    assert hub_cache_dir({}) == Path.home() / ".cache" / "huggingface" / "hub"


def test_snapshot_path_uses_the_cache_layout(tmp_path: Path) -> None:
    small = find_trusted_model("small")

    assert snapshot_dir(tmp_path, small) == (
        tmp_path / "models--mlx-community--whisper-small-mlx" / "snapshots" / small.revision
    )


def test_verification_hashes_contents_not_cache_file_names(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)
    directory = snapshot_dir(tmp_path, model)
    assert (directory / "weights.npz").is_symlink()  # blob name is not a hash

    verified = verify_model(directory, model)

    assert [file.name for file in verified.files] == ["config.json", "weights.npz"]
    assert [file.sha256 for file in verified.files] == [model.config.sha256, model.weights.sha256]
    assert verified.storage_bytes == model.config.size_bytes + model.weights.size_bytes
    assert verified.verification_seconds >= 0


def test_changed_weights_with_the_same_size_are_rejected(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path, weights=b"AAAA")
    blob = (snapshot_dir(tmp_path, model) / "weights.npz").resolve()
    blob.write_bytes(b"AAAB")

    with pytest.raises(ModelIntegrityError, match="SHA-256") as caught:
        verify_model(snapshot_dir(tmp_path, model), model)
    assert str(tmp_path) not in str(caught.value)


def test_changed_size_is_rejected_before_hashing(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)
    (snapshot_dir(tmp_path, model) / "config.json").resolve().write_text("{}")

    with pytest.raises(ModelIntegrityError, match="bytes, expected"):
        verify_model(snapshot_dir(tmp_path, model), model)


def test_missing_snapshot_is_reported_without_downloading(tmp_path: Path) -> None:
    small = find_trusted_model("small")

    with pytest.raises(ModelNotAvailableError, match="never downloaded") as caught:
        verify_model(snapshot_dir(tmp_path, small), small)
    assert f"--revision {small.revision} config.json weights.npz" in str(caught.value)
    assert not (tmp_path / "models--mlx-community--whisper-small-mlx").exists()


def test_missing_weights_file_is_reported(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)
    (snapshot_dir(tmp_path, model) / "weights.npz").unlink()

    with pytest.raises(ModelNotAvailableError, match=r"missing weights\.npz"):
        verify_model(snapshot_dir(tmp_path, model), model)


def test_an_unexpected_weights_file_is_rejected(tmp_path: Path) -> None:
    # MLX Whisper loads weights.safetensors in preference to weights.npz.
    model = make_snapshot(tmp_path)
    (snapshot_dir(tmp_path, model) / "weights.safetensors").write_bytes(b"other weights")

    with pytest.raises(ModelIntegrityError, match=r"unexpected weights\.safetensors"):
        verify_model(snapshot_dir(tmp_path, model), model)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (b"not json", "not valid JSON"),
        (b"\xff\xfe", "not valid JSON"),
        (b"[1, 2]", "not a Whisper config"),
        ({**VALID_CONFIG, "model_type": "bert"}, "not a Whisper config"),
        ({k: v for k, v in VALID_CONFIG.items() if k != "n_mels"}, "'n_mels'"),
        ({**VALID_CONFIG, "n_text_layer": True}, "'n_text_layer'"),
        ({**VALID_CONFIG, "n_audio_head": 0}, "'n_audio_head'"),
        ({**VALID_CONFIG, "n_vocab": 51864}, "English-only"),
    ],
)
def test_invalid_metadata_fails_closed_even_with_matching_hashes(
    tmp_path: Path, config: object, message: str
) -> None:
    model = make_snapshot(tmp_path, config=config)

    with pytest.raises(ModelIntegrityError, match=message):
        verify_model(snapshot_dir(tmp_path, model), model)


def test_trust_entries_reject_malformed_hashes() -> None:
    small = find_trusted_model("small")
    data = json.loads(small.model_dump_json())
    data["weights"]["sha256"] = "ABC"

    with pytest.raises(ValueError, match="sha256"):
        type(small).model_validate(data)
