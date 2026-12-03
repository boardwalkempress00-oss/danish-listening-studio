"""Production model selection, integrity verification and the MLX cache limit.

Uses a synthetic registry (small files with real SHA-256 values in a temporary Hugging Face
cache layout) and fake ``mlx_whisper``, ``mlx.core``, ``huggingface_hub`` and ``numpy``
modules, so it runs on Linux CI without MLX, model weights or network access.
"""

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from audio_processor import mlx_backend, model_registry
from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    InferenceError,
    ModelIntegrityError,
    ModelNotAvailableError,
    UntrustedModelError,
)
from audio_processor.mlx_backend import MlxWhisperBackend, validate_cache_limit
from audio_processor.transcription import TranscriptionOptions
from tests.mlx_support import (
    INITIAL_MLX_CACHE_LIMIT,
    MIB,
    FakeHub,
    FakeMlxCore,
    FakeMlxWhisper,
    RegistryHub,
    SyntheticRegistry,
    make_model_dir,
    write_wav,
)

OPTIONS = TranscriptionOptions()


def selection(backend: MlxWhisperBackend) -> tuple[str, str | None, str, str]:
    provenance = backend.provenance
    return (
        backend.model_id,
        provenance.alias,
        provenance.integrity,
        provenance.integrity_basis,
    )


# --- Resolution (configuration only: nothing is imported or read) ------------------------


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({}, ("medium", "registered-pin")),
        ({"model": "medium"}, ("medium", "registered-pin")),
        ({"model": "small"}, ("small", "registered-pin")),
        ({"model": "<medium.repo>"}, ("medium", "registered-pin")),
        ({"model": "<small.repo>"}, ("small", "registered-pin")),
        ({"model": "<medium.repo>", "revision": "<medium.revision>"}, ("medium", "registered-pin")),
        ({"revision": "<medium.revision>"}, ("medium", "registered-pin")),
        # Alias restrictions do not apply to repository IDs: a registered benchmark-only
        # repository is still verified against its pin.
        ({"model": "<large.repo>"}, ("large-v3", "registered-pin")),
    ],
    ids=[
        "default",
        "alias-medium",
        "alias-small",
        "registered-repo-without-revision",
        "fallback-repo-without-revision",
        "registered-repo-at-pin",
        "revision-only-at-default-pin",
        "benchmark-repo-by-id",
    ],
)
def test_registered_selections_use_the_pinned_revision(
    registry: SyntheticRegistry, arguments: dict[str, str], expected: tuple[str, str]
) -> None:
    models = {"medium": registry.medium, "small": registry.small, "large": registry.large}
    resolved: dict[str, Any] = {
        key: _substitute(value, models) for key, value in arguments.items()
    }  # placeholders such as <medium.repo>
    alias, basis = expected
    model = next(m for m in registry.models if m.alias == alias)

    backend = MlxWhisperBackend(**resolved)

    assert selection(backend) == (model.model_id, alias, "pending", basis)


def _substitute(value: str, models: dict[str, Any]) -> str:
    if value.startswith("<"):
        name, attribute = value.strip("<>").split(".")
        return str(getattr(models[name], attribute))
    return value


@pytest.mark.parametrize(
    ("arguments", "model_id", "basis"),
    [
        ({"model": "someone/whisper-da"}, "someone/whisper-da", "custom-repository"),
        (
            {"model": "someone/whisper-da", "revision": "v2"},
            "someone/whisper-da@v2",
            "custom-repository",
        ),
        ({"model": "<medium.repo>", "revision": "main"}, "<medium.repo>@main", "custom-revision"),
        ({"revision": "refs/pr/1"}, "<medium.repo>@refs/pr/1", "custom-revision"),
    ],
    ids=["custom-repo", "custom-repo-revision", "registered-repo-other-revision", "revision-only"],
)
def test_custom_selections_are_reported_as_unverified(
    registry: SyntheticRegistry, arguments: dict[str, str], model_id: str, basis: str
) -> None:
    models = {"medium": registry.medium}
    resolved: dict[str, Any] = {key: _substitute(value, models) for key, value in arguments.items()}
    expected_id = model_id.replace("<medium.repo>", registry.medium.repo)

    backend = MlxWhisperBackend(**resolved)

    assert selection(backend) == (expected_id, None, "unverified", basis)


def test_local_model_path_is_reported_as_unverified(tmp_path: Path) -> None:
    backend = MlxWhisperBackend(model_path=tmp_path / "my-model")

    assert selection(backend) == ("local:my-model", None, "unverified", "local-path")


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    ("arguments", "error", "parameter", "match"),
    [
        ({"model": "large-v3"}, UntrustedModelError, "model", "reserved for benchmarking"),
        ({"model": "tiny"}, UntrustedModelError, "model", "not a Hugging Face repository ID"),
        ({"model": "medium", "revision": "main"}, BackendConfigurationError, "revision", "alias"),
        ({"model": "small", "revision": "b" * 40}, BackendConfigurationError, "revision", "alias"),
        (
            {"revision": "b" * 40},  # the fallback's pin given without --model
            BackendConfigurationError,
            "revision",
            "pinned revision of test-owner/whisper-small.*--model small",
        ),
    ],
    ids=["benchmark-alias", "unknown-alias", "alias+revision", "alias+pin", "fallback-pin-only"],
)
def test_ambiguous_or_restricted_selections_are_rejected(
    arguments: dict[str, Any], error: type[Exception], parameter: str, match: str
) -> None:
    with pytest.raises(error, match=match) as info:
        MlxWhisperBackend(**arguments)

    assert isinstance(info.value, BackendConfigurationError)
    assert info.value.parameter == parameter


def test_alias_cannot_be_combined_with_a_local_path(tmp_path: Path) -> None:
    with pytest.raises(BackendConfigurationError, match="cannot be combined") as info:
        MlxWhisperBackend("medium", model_path=tmp_path)

    assert info.value.parameter == "model_path"


def test_real_registry_default_and_fallback_selection() -> None:
    medium, small = (model_registry.find_trusted_model(alias) for alias in ("medium", "small"))

    assert MlxWhisperBackend().model_id == medium.model_id
    assert MlxWhisperBackend("small").model_id == small.model_id
    assert MlxWhisperBackend(small.repo).model_id == small.model_id
    # Previously the cached main: now the pinned revision (documented compatibility change).
    assert MlxWhisperBackend("mlx-community/whisper-large-v3-mlx").provenance.alias == "large-v3"


# --- Integrity verification before loading -------------------------------------------------


@pytest.mark.parametrize("alias", ["medium", "small"])
def test_registered_model_is_verified_before_loading(
    fake_mlx: FakeMlxWhisper,
    registry: SyntheticRegistry,
    registry_hub: RegistryHub,
    tmp_path: Path,
    alias: str,
) -> None:
    model = next(m for m in registry.models if m.alias == alias)
    backend = MlxWhisperBackend(alias)

    backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    provenance = backend.provenance
    assert (provenance.alias, provenance.integrity) == (alias, "verified")
    assert provenance.verification_seconds is not None
    [(_, kwargs)] = fake_mlx.calls
    assert kwargs["path_or_hf_repo"] == str(registry.snapshot(model))
    assert [call["repo_id"] for call in registry_hub.calls] == [model.repo]
    assert all(call["local_files_only"] for call in registry_hub.calls)


def _tamper_weights(directory: Path) -> None:
    weights = directory / "weights.npz"
    data = weights.read_bytes()
    blob = weights.resolve()
    blob.write_bytes(bytes([data[0] ^ 1]) + data[1:])  # same size, different content


@pytest.mark.parametrize(
    ("tamper", "error", "match"),
    [
        (_tamper_weights, ModelIntegrityError, "SHA-256 .* Refusing to load it"),
        (lambda d: (d / "weights.npz").resolve().write_bytes(b"x"), ModelIntegrityError, "bytes"),
        (
            lambda d: (d / "weights.safetensors").write_bytes(b"unexpected"),
            ModelIntegrityError,
            "unexpected weights.safetensors",
        ),
        (lambda d: (d / "weights.npz").unlink(), ModelNotAvailableError, "missing weights.npz"),
        (lambda d: (d / "config.json").unlink(), ModelNotAvailableError, "missing config.json"),
    ],
    ids=["checksum-mismatch", "size-mismatch", "unexpected-weights", "no-weights", "no-config"],
)
@pytest.mark.security
def test_integrity_failures_fail_closed_without_loading_or_fallback(
    fake_mlx: FakeMlxWhisper,
    registry: SyntheticRegistry,
    registry_hub: RegistryHub,
    tmp_path: Path,
    tamper: Any,
    error: type[Exception],
    match: str,
) -> None:
    tamper(registry.snapshot(registry.medium))
    backend = MlxWhisperBackend()
    audio = write_wav(tmp_path / "a.wav")

    with pytest.raises(error, match=match):
        backend.prepare()
    with pytest.raises(error):  # a later call cannot use the model either
        backend.transcribe(audio, OPTIONS)

    assert fake_mlx.calls == []
    assert {call["repo_id"] for call in registry_hub.calls} == {registry.medium.repo}
    expected = "failed" if error is ModelIntegrityError else "pending"
    assert backend.provenance.integrity == expected


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_missing_default_never_falls_back_to_small(
    registry: SyntheticRegistry, registry_hub: RegistryHub
) -> None:
    import shutil

    shutil.rmtree(registry.snapshot(registry.medium))

    with pytest.raises(ModelNotAvailableError, match="never downloaded automatically") as info:
        MlxWhisperBackend().prepare()

    assert f"--revision {registry.medium.revision} config.json weights.npz" in str(info.value)
    assert [call["repo_id"] for call in registry_hub.calls] == [registry.medium.repo]


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_custom_models_are_never_hashed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def must_not_verify(*args: object) -> None:
        raise AssertionError("verify_model called for a custom model")

    monkeypatch.setattr(mlx_backend, "verify_model", must_not_verify)
    monkeypatch.setitem(sys.modules, "huggingface_hub", FakeHub(make_model_dir(tmp_path)))
    custom = MlxWhisperBackend("someone/whisper-da")
    local = MlxWhisperBackend(model_path=make_model_dir(tmp_path / "local"))

    custom.prepare()
    local.prepare()

    assert custom.provenance.integrity == "unverified"
    assert local.provenance.integrity == "unverified"


@pytest.mark.usefixtures("fake_mlx", "registry_hub")
@pytest.mark.security
def test_preparation_logs_provenance_without_paths(
    caplog: pytest.LogCaptureFixture, registry: SyntheticRegistry, tmp_path: Path
) -> None:
    with caplog.at_level(logging.INFO, logger="audio_processor.mlx_backend"):
        MlxWhisperBackend().prepare()

    [record] = [r for r in caplog.records if r.getMessage() == "audio.model.prepared"]
    assert record.__dict__["model"] == registry.medium.model_id
    assert record.__dict__["model_alias"] == "medium"
    assert record.__dict__["model_integrity"] == "verified"
    assert record.__dict__["mlx_cache_limit_mib"] == 1024
    assert all(str(tmp_path) not in str(value) for value in record.__dict__.values())


@pytest.mark.usefixtures("fake_mlx", "registry_hub")
@pytest.mark.security
def test_integrity_failure_is_logged_without_paths(
    caplog: pytest.LogCaptureFixture, registry: SyntheticRegistry, tmp_path: Path
) -> None:
    _tamper_weights(registry.snapshot(registry.medium))

    with caplog.at_level(logging.WARNING), pytest.raises(ModelIntegrityError):
        MlxWhisperBackend().prepare()

    [record] = [r for r in caplog.records if r.getMessage() == "audio.model.integrity_failed"]
    assert record.__dict__["model_alias"] == "medium"
    assert all(str(tmp_path) not in str(value) for value in record.__dict__.values())


# --- Cache limit configuration ---------------------------------------------------------------


@pytest.mark.parametrize("value", [1, 1024, 65_536, None])
def test_valid_cache_limits_are_accepted(value: int | None) -> None:
    assert validate_cache_limit(value) == value
    assert MlxWhisperBackend(mlx_cache_limit_mib=value).provenance.mlx_cache_limit_mib == value


@pytest.mark.parametrize("value", [0, -1, 65_537, True, 1.5, "1024"])
def test_invalid_cache_limits_are_rejected(value: Any) -> None:
    with pytest.raises(BackendConfigurationError, match="whole number of MiB") as info:
        MlxWhisperBackend(mlx_cache_limit_mib=value)

    assert info.value.parameter == "mlx_cache_limit_mib"


def test_default_cache_limit_is_1024_mib() -> None:
    assert MlxWhisperBackend().provenance.mlx_cache_limit_mib == 1024


# --- Cache limit application and restoration -------------------------------------------------


def test_limit_is_applied_before_inference_and_restored_after(
    fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    during: list[int] = []
    fake_mlx.on_call = lambda: during.append(fake_core.limit)
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))
    backend.prepare()
    assert fake_core.calls == []  # nothing changes before inference

    backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert during == [1024 * MIB]
    assert fake_core.calls == [1024 * MIB, INITIAL_MLX_CACHE_LIMIT]
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT


def test_configured_limit_is_used(
    fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    during: list[int] = []
    fake_mlx.on_call = lambda: during.append(fake_core.limit)
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path), mlx_cache_limit_mib=2048)

    backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert during == [2048 * MIB]
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT


@pytest.mark.usefixtures("fake_mlx")
def test_none_leaves_the_mlx_setting_unchanged_and_needs_no_mlx_core(
    monkeypatch: pytest.MonkeyPatch, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "mlx.core", None)  # importing it would fail
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path), mlx_cache_limit_mib=None)

    backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert fake_core.calls == []
    assert backend.provenance.mlx_cache_limit_mib is None


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("[metal] out of memory"), KeyboardInterrupt()],
    ids=["inference-error", "keyboard-interrupt"],
)
def test_limit_is_restored_after_failures_and_interrupts(
    fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore, tmp_path: Path, failure: BaseException
) -> None:
    fake_mlx.error = failure
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))
    expected = InferenceError if isinstance(failure, Exception) else KeyboardInterrupt

    with pytest.raises(expected):
        backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert fake_core.calls == [1024 * MIB, INITIAL_MLX_CACHE_LIMIT]
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT
    assert not mlx_backend._INFERENCE_LOCK.locked()


def test_failure_to_apply_the_limit_stops_before_inference(
    fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    fake_core.fail_on_call = 1
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(
        BackendUnavailableError, match=r"apply the MLX cache limit \(RuntimeError\)"
    ):
        backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert fake_mlx.calls == []
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT
    assert not mlx_backend._INFERENCE_LOCK.locked()


@pytest.mark.usefixtures("fake_mlx")
def test_failure_to_restore_after_success_is_reported(
    caplog: pytest.LogCaptureFixture, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    fake_core.fail_on_call = 2
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(BackendUnavailableError, match="restore the previous MLX cache limit"):
        backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert "mlx.cache_limit.restore_failed" in caplog.messages


def test_failure_to_restore_never_hides_the_original_error(
    caplog: pytest.LogCaptureFixture,
    fake_mlx: FakeMlxWhisper,
    fake_core: FakeMlxCore,
    tmp_path: Path,
) -> None:
    fake_mlx.error = RuntimeError("inference failed")
    fake_core.fail_on_call = 2
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(InferenceError):
        backend.transcribe(write_wav(tmp_path / "a.wav"), OPTIONS)

    assert "mlx.cache_limit.restore_failed" in caplog.messages


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.parametrize("core", [ModuleNotFoundError, "without-api"])
def test_unusable_mlx_core_is_reported_at_preparation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core: object
) -> None:
    if core is ModuleNotFoundError:
        monkeypatch.setitem(sys.modules, "mlx.core", None)
        match = "'mlx.core' is not installed"
    else:
        monkeypatch.setitem(sys.modules, "mlx.core", FakeMlxWhisper())  # no set_cache_limit
        match = "does not provide set_cache_limit"

    with pytest.raises(BackendUnavailableError, match=match):
        MlxWhisperBackend(model_path=make_model_dir(tmp_path)).prepare()


# --- Concurrent production calls -------------------------------------------------------------


def test_concurrent_transcriptions_are_serialized_with_their_own_limits(
    fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore, tmp_path: Path
) -> None:
    """Each call sees its own limit during inference; calls never overlap."""
    state = {"active": 0, "max_active": 0}
    seen: dict[str, int] = {}
    guard = threading.Lock()

    def observe() -> None:
        with guard:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            seen[threading.current_thread().name] = fake_core.limit
        time.sleep(0.02)  # widen the window in which an unserialized call would overlap
        with guard:
            state["active"] -= 1

    fake_mlx.on_call = observe
    audio = write_wav(tmp_path / "a.wav")
    limits = {"t512": 512, "t1024": 1024, "t2048": 2048, "tnone": None}
    backends = {
        name: MlxWhisperBackend(
            model_path=make_model_dir(tmp_path / name), mlx_cache_limit_mib=limit
        )
        for name, limit in limits.items()
    }
    for backend in backends.values():
        backend.prepare()
    errors: list[BaseException] = []

    def run(name: str) -> None:
        try:
            backends[name].transcribe(audio, OPTIONS)
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(name,), name=name) for name in limits]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert state["max_active"] == 1
    assert seen == {
        "t512": 512 * MIB,
        "t1024": 1024 * MIB,
        "t2048": 2048 * MIB,
        "tnone": INITIAL_MLX_CACHE_LIMIT,  # unchanged: no other call's limit leaks into it
    }
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT
    assert not mlx_backend._INFERENCE_LOCK.locked()
