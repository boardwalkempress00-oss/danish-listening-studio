"""The OPUS-MT Marian translation adapter: pinning, verification, offline loading, inference.

Fake ``torch``, ``transformers`` and ``sentencepiece`` modules keep these tests independent
of the optional dependencies and of model weights. One platform-specific test
(``translate`` marker) runs the real libraries on a tiny model generated locally.
"""

import contextlib
import hashlib
import importlib
import importlib.util
import json
import platform
import sys
import types
from pathlib import Path
from typing import Any, ClassVar

import pytest

from audio_processor import marian_backend
from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    ModelIntegrityError,
    ModelNotAvailableError,
    TranslationError,
)
from audio_processor.marian_backend import (
    TRANSLATION_MODEL,
    MarianTranslationBackend,
    TranslationFile,
    TranslationModel,
    download_command,
    verify_translation_model,
)

# --- Fakes ----------------------------------------------------------------------------------


class FakeBatch(dict[str, Any]):
    def __init__(self, texts: list[str]) -> None:
        super().__init__(input_ids=texts)
        self.device: str | None = None

    def to(self, device: str) -> "FakeBatch":
        self.device = device
        return self


class FakeTokenizer:
    loaded_from: ClassVar[list[tuple[str, bool]]] = []

    @classmethod
    def from_pretrained(cls, directory: str, *, local_files_only: bool) -> "FakeTokenizer":
        cls.loaded_from.append((directory, local_files_only))
        return cls()

    def __call__(self, texts: list[str], **kwargs: Any) -> FakeBatch:
        assert kwargs == {"return_tensors": "pt", "padding": True, "truncation": True}
        return FakeBatch(texts)

    def batch_decode(self, generated: list[str], *, skip_special_tokens: bool) -> list[str]:
        assert skip_special_tokens
        return [f"EN({text})" for text in generated]


class FakeNetwork:
    loaded_from: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    fail_generate = False

    def __init__(self) -> None:
        self.config = types.SimpleNamespace(max_position_embeddings=1024)
        self.device: str | None = None
        self.evaluated = False
        self.generate_kwargs: list[dict[str, Any]] = []

    @classmethod
    def from_pretrained(cls, directory: str, **kwargs: Any) -> "FakeNetwork":
        cls.loaded_from.append((directory, kwargs))
        if directory.endswith("broken"):
            raise RuntimeError("cannot load")
        return cls()

    def eval(self) -> None:
        self.evaluated = True

    def to(self, device: str) -> None:
        self.device = device

    def generate(self, **kwargs: Any) -> list[str]:
        if FakeNetwork.fail_generate:
            raise RuntimeError("accelerator error")
        self.generate_kwargs.append(kwargs)
        return list(kwargs["input_ids"])


def _fake_torch(mps: bool) -> types.ModuleType:
    torch = types.ModuleType("torch")
    torch.backends = types.SimpleNamespace(  # type: ignore[attr-defined]
        mps=types.SimpleNamespace(is_available=lambda: mps)
    )
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    return torch


def _fake_transformers() -> types.ModuleType:
    module = types.ModuleType("transformers")
    calls: list[str] = []
    module.calls = calls  # type: ignore[attr-defined]
    module.MarianTokenizer = FakeTokenizer  # type: ignore[attr-defined]
    module.MarianMTModel = FakeNetwork  # type: ignore[attr-defined]
    module.utils = types.SimpleNamespace(  # type: ignore[attr-defined]
        logging=types.SimpleNamespace(
            set_verbosity_error=lambda: calls.append("quiet"),
            disable_progress_bar=lambda: calls.append("no-progress"),
        )
    )
    return module


@pytest.fixture
def fake_libraries(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    FakeTokenizer.loaded_from = []
    FakeNetwork.loaded_from = []
    FakeNetwork.fail_generate = False
    transformers = _fake_transformers()
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(mps=True))
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    monkeypatch.setitem(sys.modules, "sentencepiece", types.ModuleType("sentencepiece"))
    monkeypatch.setattr(marian_backend, "is_supported_platform", lambda: True)
    return transformers


def _write_model(directory: Path) -> TranslationModel:
    """A synthetic pinned model: real files whose hashes are recorded like the real pin."""
    directory.mkdir(parents=True)
    files = []
    for name in ("config.json", "model.safetensors", "source.spm", "target.spm", "vocab.json"):
        content = json.dumps({"file": name}).encode()
        (directory / name).write_bytes(content)
        files.append(
            TranslationFile(
                name=name, sha256=hashlib.sha256(content).hexdigest(), size_bytes=len(content)
            )
        )
    return TranslationModel(
        alias="synthetic",
        repo="example/opus-mt-test",
        revision="a" * 40,
        license="CC-BY-4.0",
        files=tuple(files),
    )


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[TranslationModel, Path]:
    cache = tmp_path / "hub"
    snapshot = cache / "models--example--opus-mt-test" / "snapshots" / ("a" * 40)
    model = _write_model(snapshot)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    return model, snapshot


# --- Pin and verification ----------------------------------------------------------------------


def test_pinned_model_is_the_reviewed_revision() -> None:
    assert TRANSLATION_MODEL.repo == "Helsinki-NLP/opus-mt-tc-big-gmq-en"
    assert TRANSLATION_MODEL.revision == "b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380"
    assert TRANSLATION_MODEL.license == "CC-BY-4.0"
    names = [file.name for file in TRANSLATION_MODEL.files]
    assert "model.safetensors" in names
    assert "pytorch_model.bin" not in names  # never load pickled weights
    assert TRANSLATION_MODEL.storage_bytes == 467_950_598
    assert TRANSLATION_MODEL.model_id.endswith("@b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380")


def test_download_command_names_exactly_the_pinned_files() -> None:
    command = download_command()

    assert command.startswith("uv run --extra translate hf download Helsinki-NLP/")
    assert "--revision b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380" in command
    assert all(file.name in command for file in TRANSLATION_MODEL.files)


def test_verification_accepts_the_pinned_files(pinned: tuple[TranslationModel, Path]) -> None:
    model, snapshot = pinned

    verify_translation_model(snapshot, model)


def test_missing_model_names_the_download_command(tmp_path: Path) -> None:
    with pytest.raises(ModelNotAvailableError, match="never downloaded automatically") as info:
        verify_translation_model(tmp_path / "absent")

    assert download_command() in str(info.value)


def test_missing_file_fails(pinned: tuple[TranslationModel, Path]) -> None:
    model, snapshot = pinned
    (snapshot / "vocab.json").unlink()

    with pytest.raises(ModelNotAvailableError, match=r"missing vocab\.json"):
        verify_translation_model(snapshot, model)


@pytest.mark.security
def test_changed_size_fails_closed(pinned: tuple[TranslationModel, Path]) -> None:
    model, snapshot = pinned
    (snapshot / "model.safetensors").write_bytes(b"x")

    with pytest.raises(ModelIntegrityError, match="bytes, expected"):
        verify_translation_model(snapshot, model)


@pytest.mark.security
def test_changed_content_fails_closed(pinned: tuple[TranslationModel, Path]) -> None:
    model, snapshot = pinned
    path = snapshot / "source.spm"
    path.write_bytes(path.read_bytes()[::-1])  # same size, different content

    with pytest.raises(ModelIntegrityError, match="Refusing to load it"):
        verify_translation_model(snapshot, model)


# --- Configuration ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "parameter"),
    [
        ({"device": "cuda"}, "device"),
        ({"num_beams": 0}, "num_beams"),
        ({"num_beams": 17}, "num_beams"),
        ({"max_new_tokens": 0}, "max_new_tokens"),
        ({"max_new_tokens": 513}, "max_new_tokens"),
    ],
)
def test_invalid_options_are_rejected(kwargs: dict[str, Any], parameter: str) -> None:
    with pytest.raises(BackendConfigurationError) as info:
        MarianTranslationBackend(**kwargs)

    assert info.value.parameter == parameter


def test_identity_of_pinned_and_local_models(tmp_path: Path) -> None:
    pinned = MarianTranslationBackend()
    local = MarianTranslationBackend(model_path=tmp_path / "my-model")

    assert (pinned.name, pinned.source_language, pinned.target_language) == (
        "transformers-marian",
        "da",
        "en",
    )
    assert pinned.model_id == TRANSLATION_MODEL.model_id
    assert (pinned.model_repo, pinned.model_revision) == (
        TRANSLATION_MODEL.repo,
        TRANSLATION_MODEL.revision,
    )
    assert pinned.integrity == "pending"
    assert local.model_id == local.model_repo == "local:my-model"
    assert local.model_revision is None
    assert local.integrity == "unverified"
    assert pinned.device is None


def test_unsupported_platform_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(BackendUnavailableError, match="macOS with Apple Silicon"):
        MarianTranslationBackend().prepare()


def test_supported_platform_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert marian_backend.is_supported_platform()
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert not marian_backend.is_supported_platform()


# --- Loading and inference with fake libraries ----------------------------------------------------


def test_pinned_model_is_verified_and_loaded_offline_without_pickle(
    fake_libraries: types.ModuleType, pinned: tuple[TranslationModel, Path]
) -> None:
    model, snapshot = pinned
    backend = MarianTranslationBackend(model=model)

    backend.prepare()
    backend.prepare()  # idempotent

    assert backend.integrity == "verified"
    assert backend.device == "mps"
    assert FakeTokenizer.loaded_from == [(str(snapshot), True)]
    assert FakeNetwork.loaded_from == [
        (str(snapshot), {"local_files_only": True, "use_safetensors": True})
    ]
    assert fake_libraries.calls == ["quiet", "no-progress"]


@pytest.mark.security
def test_tampered_model_is_never_loaded(
    fake_libraries: types.ModuleType, pinned: tuple[TranslationModel, Path]
) -> None:
    model, snapshot = pinned
    (snapshot / "config.json").write_bytes(b'{"file": "CONFIG.JSON"}')

    with pytest.raises(ModelIntegrityError):
        MarianTranslationBackend(model=model).prepare()

    assert FakeNetwork.loaded_from == []


def test_translate_uses_beam_search_and_decodes(
    fake_libraries: types.ModuleType, pinned: tuple[TranslationModel, Path]
) -> None:
    backend = MarianTranslationBackend(model=pinned[0], num_beams=3, max_new_tokens=100)

    result = backend.translate(["Hej.", "Tak."])  # prepares on first use

    assert result == ["EN(Hej.)", "EN(Tak.)"]
    assert backend.translate([]) == []
    network = backend._network  # the loaded fake model
    assert network.generate_kwargs[0]["num_beams"] == 3
    assert network.generate_kwargs[0]["max_new_tokens"] == 100
    assert network.generate_kwargs[0]["do_sample"] is False


def test_generation_length_is_capped_by_the_model(
    fake_libraries: types.ModuleType, pinned: tuple[TranslationModel, Path]
) -> None:
    backend = MarianTranslationBackend(model=pinned[0], max_new_tokens=512)
    backend.prepare()
    backend._network.config.max_position_embeddings = 64
    backend.translate(["Hej."])
    backend._network.config = types.SimpleNamespace()  # no limit known
    backend.translate(["Hej."])

    assert [call["max_new_tokens"] for call in backend._network.generate_kwargs] == [63, 512]


def test_inference_errors_are_wrapped_without_details(
    fake_libraries: types.ModuleType, pinned: tuple[TranslationModel, Path]
) -> None:
    backend = MarianTranslationBackend(model=pinned[0])
    backend.prepare()
    FakeNetwork.fail_generate = True

    with pytest.raises(TranslationError, match=r"^Translation failed: RuntimeError\.$"):
        backend.translate(["Hej."])


def test_unprepared_backend_reports_failure(
    fake_libraries: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = MarianTranslationBackend()
    monkeypatch.setattr(backend, "prepare", lambda: None)

    with pytest.raises(BackendUnavailableError, match="could not be prepared"):
        backend.translate(["Hej."])


@pytest.mark.parametrize(
    ("choice", "mps", "expected"),
    [
        ("auto", True, "mps"),
        ("auto", False, "cpu"),
        ("cpu", True, "cpu"),
        ("mps", True, "mps"),
    ],
)
def test_device_selection(
    fake_libraries: types.ModuleType,
    pinned: tuple[TranslationModel, Path],
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    mps: bool,
    expected: str,
) -> None:
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(mps=mps))
    backend = MarianTranslationBackend(model=pinned[0], device=choice)  # type: ignore[arg-type]

    backend.prepare()

    assert backend.device == expected


def test_requested_mps_without_gpu_fails(
    fake_libraries: types.ModuleType,
    pinned: tuple[TranslationModel, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(mps=False))

    with pytest.raises(BackendUnavailableError, match="MPS"):
        MarianTranslationBackend(model=pinned[0], device="mps").prepare()


def test_local_model_directory_is_loaded_unverified(
    fake_libraries: types.ModuleType, tmp_path: Path
) -> None:
    directory = tmp_path / "local-model"
    _write_model(directory)
    backend = MarianTranslationBackend(model_path=directory)

    backend.prepare()

    assert backend.integrity == "unverified"
    assert FakeTokenizer.loaded_from == [(str(directory), True)]


@pytest.mark.parametrize("missing", [True, False])
def test_incomplete_local_model_directory_fails(
    fake_libraries: types.ModuleType, tmp_path: Path, missing: bool
) -> None:
    directory = tmp_path / "local-model"
    if not missing:
        _write_model(directory)
        (directory / "target.spm").unlink()

    with pytest.raises(ModelNotAvailableError, match="must be a directory containing"):
        MarianTranslationBackend(model_path=directory).prepare()


def test_load_failure_is_reported(fake_libraries: types.ModuleType, tmp_path: Path) -> None:
    directory = tmp_path / "broken"
    _write_model(directory)

    with pytest.raises(ModelNotAvailableError, match=r"could not be loaded \(RuntimeError\)"):
        MarianTranslationBackend(model_path=directory).prepare()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ModuleNotFoundError("No module named 'transformers'"), "is not installed"),
        (ImportError("broken"), "failed"),
        (OSError("dlopen /private/path/lib.so"), "native library"),
    ],
)
def test_optional_dependency_problems_are_actionable(
    monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    def fail(name: str) -> None:
        raise error

    monkeypatch.setattr(importlib, "import_module", fail)

    with pytest.raises(BackendUnavailableError, match=message) as info:
        marian_backend._import_optional("transformers")

    assert "uv sync --locked --extra translate" in str(info.value)
    assert "/private/path" not in str(info.value)


def test_offline_environment_disables_hugging_face_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    environment = marian_backend.offline_environment()

    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["TRANSFORMERS_OFFLINE"] == "1"


# --- Real libraries on a tiny local model (Apple Silicon with the translate extra) ------------


def _tiny_model(directory: Path) -> Path:  # pragma: no cover - runs only with the extra
    """Build a tiny random-weight Marian model with real SentencePiece vocabularies."""
    import io

    # Imported dynamically: the extra is optional, so its modules are untyped here.
    sentencepiece: Any = importlib.import_module("sentencepiece")
    torch: Any = importlib.import_module("torch")
    transformers: Any = importlib.import_module("transformers")

    directory.mkdir(parents=True)
    words = ("hej verden god morgen tak for sidst vi ses i morgen " * 20).split()
    sentences = [" ".join(words[i : i + 6]) for i in range(0, len(words), 6)]
    for side in ("source", "target"):
        buffer = io.BytesIO()
        sentencepiece.SentencePieceTrainer.train(
            sentence_iterator=iter(sentences),
            model_writer=buffer,
            vocab_size=30,
            model_type="unigram",
            character_coverage=1.0,
            unk_id=2,
            bos_id=-1,
            eos_id=1,
            pad_id=0,
            minloglevel=2,
        )
        (directory / f"{side}.spm").write_bytes(buffer.getvalue())
    processor = sentencepiece.SentencePieceProcessor(model_file=str(directory / "source.spm"))
    vocab: dict[str, int] = {}
    for piece in ["</s>", "<unk>", *map(processor.id_to_piece, range(processor.get_piece_size()))]:
        vocab.setdefault(piece, len(vocab))
    vocab.setdefault("<pad>", len(vocab))
    (directory / "vocab.json").write_text(json.dumps(vocab))
    config = transformers.MarianConfig(
        vocab_size=len(vocab),
        decoder_vocab_size=len(vocab),
        d_model=16,
        encoder_layers=1,
        decoder_layers=1,
        encoder_attention_heads=2,
        decoder_attention_heads=2,
        encoder_ffn_dim=32,
        decoder_ffn_dim=32,
        max_position_embeddings=64,
        pad_token_id=vocab["<pad>"],
        decoder_start_token_id=vocab["<pad>"],
        eos_token_id=vocab["</s>"],
        forced_eos_token_id=vocab["</s>"],
    )
    torch.manual_seed(0)
    transformers.MarianMTModel(config).save_pretrained(directory, safe_serialization=True)
    return directory


def _translate_extra_available() -> bool:
    return (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and all(
            importlib.util.find_spec(name) is not None
            for name in ("torch", "transformers", "sentencepiece")
        )
    )


@pytest.mark.translate
@pytest.mark.skipif(
    not _translate_extra_available(), reason="translate extra not installed on Apple Silicon"
)
@pytest.mark.parametrize("device", ["cpu", "auto"])
def test_real_libraries_translate_with_a_tiny_local_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, device: str
) -> None:  # pragma: no cover - platform-specific
    # PyTorch sets this variable on first import; keep the environment unchanged.
    monkeypatch.setenv("TORCHINDUCTOR_CACHE_DIR", str(tmp_path / "inductor"))
    directory = _tiny_model(tmp_path / "tiny-marian")
    backend = MarianTranslationBackend(
        model_path=directory,
        device=device,  # type: ignore[arg-type]  # parametrized literal
        num_beams=2,
        max_new_tokens=8,
    )

    backend.prepare()
    first = backend.translate(["hej verden", "god morgen tak"])
    second = backend.translate(["hej verden", "god morgen tak"])

    assert len(first) == 2
    assert all(isinstance(text, str) for text in first)
    assert first == second  # deterministic decoding
    assert backend.device in {"cpu", "mps"}
