"""Tests for the MLX Whisper adapter.

``mlx_whisper``, ``huggingface_hub`` and ``numpy`` are replaced with fakes, so these tests
run on any platform without the optional dependencies, without model weights and without
performing AI inference. Transcription results here are mocked.
"""

import array
import json
import subprocess
import sys
import wave
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from audio_processor import mlx_backend
from audio_processor.errors import (
    BackendConfigurationError,
    BackendUnavailableError,
    InferenceError,
    ModelNotAvailableError,
    TranscriptionError,
    TranscriptionOutputError,
)
from audio_processor.mlx_backend import (
    DEFAULT_MODEL_REPO,
    DEFAULT_MODEL_REVISION,
    MlxWhisperBackend,
    download_command,
)
from audio_processor.transcription import TranscriptionOptions

MLX_RESULT: dict[str, Any] = {
    "text": " Hej verden.",
    "language": "da",
    "segments": [
        {
            "id": 0,
            "seek": 0,
            "start": 0.0,
            "end": 1.2,
            "text": " Hej verden.",
            "tokens": [1, 2, 3],
            "temperature": 0.0,
            "avg_logprob": -0.25,
            "compression_ratio": 0.9,
            "no_speech_prob": 0.02,
            "words": [
                {"word": " Hej", "start": 0.0, "end": 0.42, "probability": 0.97},
                {"word": " verden.", "start": 0.42, "end": 1.2, "probability": 0.88},
            ],
        }
    ],
}


# --- Fakes ----------------------------------------------------------------------------------


class FakeArray:
    def __init__(self, values: list[float]) -> None:
        self.values = values

    def astype(self, dtype: object) -> "FakeArray":
        return FakeArray([float(v) for v in self.values])

    def __truediv__(self, divisor: float) -> "FakeArray":
        return FakeArray([v / divisor for v in self.values])


def fake_numpy() -> ModuleType:
    module = ModuleType("numpy")

    def frombuffer(buffer: bytes, dtype: str) -> FakeArray:
        assert dtype == "<i2"
        samples = array.array("h")
        samples.frombytes(buffer)
        if sys.byteorder == "big":  # pragma: no cover - test hosts are little-endian
            samples.byteswap()
        return FakeArray([float(v) for v in samples])

    module.frombuffer = frombuffer  # type: ignore[attr-defined]
    module.float32 = "float32"  # type: ignore[attr-defined]
    return module


class FakeMlxWhisper(ModuleType):
    def __init__(self, result: Any = None, error: BaseException | None = None) -> None:
        super().__init__("mlx_whisper")
        self.result = MLX_RESULT if result is None else result
        self.error = error
        self.calls: list[tuple[Any, dict[str, Any]]] = []

    def transcribe(self, audio: Any, **kwargs: Any) -> Any:
        self.calls.append((audio, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


class FakeHub(ModuleType):
    def __init__(self, snapshot: Path | None) -> None:
        super().__init__("huggingface_hub")
        self.snapshot = snapshot
        self.calls: list[dict[str, Any]] = []

    def snapshot_download(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        if self.snapshot is None:
            raise FileNotFoundError("not in local cache")
        return str(self.snapshot)


# --- Fixtures -------------------------------------------------------------------------------


@pytest.fixture
def apple_silicon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")


@pytest.fixture
def fake_mlx(monkeypatch: pytest.MonkeyPatch, apple_silicon: None) -> FakeMlxWhisper:
    module = FakeMlxWhisper()
    monkeypatch.setitem(sys.modules, "mlx_whisper", module)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    return module


def make_model_dir(
    parent: Path,
    name: str = "whisper-small-mlx",
    *,
    n_vocab: int = 51865,
    weights: str = "weights.npz",
) -> Path:
    model_dir = parent / name
    model_dir.mkdir(parents=True)
    (model_dir / "config.json").write_text(json.dumps({"n_vocab": n_vocab, "n_mels": 80}))
    (model_dir / weights).write_bytes(b"not real weights")
    return model_dir


def write_wav(path: Path, *, channels: int = 1, rate: int = 16000, samples: int = 1600) -> Path:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x40" * samples * channels)  # 0x4000 = 16384 -> 0.5
    return path


# --- Platform and optional dependencies -----------------------------------------------------


@pytest.mark.parametrize(
    ("system", "machine", "supported"),
    [("Darwin", "arm64", True), ("Darwin", "x86_64", False), ("Linux", "aarch64", False)],
)
def test_platform_support(
    monkeypatch: pytest.MonkeyPatch, system: str, machine: str, supported: bool
) -> None:
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("platform.machine", lambda: machine)

    assert mlx_backend.is_supported_platform() is supported


def test_unsupported_platform_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    with pytest.raises(BackendUnavailableError, match="requires macOS on Apple Silicon"):
        MlxWhisperBackend().prepare()


@pytest.mark.usefixtures("apple_silicon")
@pytest.mark.parametrize("missing", ["mlx_whisper", "numpy"])
def test_missing_optional_dependency_is_reported(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setitem(sys.modules, "mlx_whisper", FakeMlxWhisper())
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    monkeypatch.setitem(sys.modules, missing, None)  # makes `import` raise ImportError

    with pytest.raises(
        BackendUnavailableError, match=rf"'{missing}' is not installed.*--extra mlx"
    ):
        MlxWhisperBackend().prepare()


def test_constructing_the_backend_imports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)

    backend = MlxWhisperBackend()

    assert backend.name == "mlx-whisper"
    assert backend.model_id == f"{DEFAULT_MODEL_REPO}@{DEFAULT_MODEL_REVISION}"


# --- Model resolution -----------------------------------------------------------------------


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_local_model_directory_is_used_and_not_exposed(tmp_path: Path) -> None:
    model_dir = make_model_dir(tmp_path / "private models", weights="weights.safetensors")
    backend = MlxWhisperBackend(model_path=model_dir)

    backend.prepare()

    assert backend.model_id == "local:whisper-small-mlx"
    assert str(tmp_path) not in backend.model_id


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_cached_repository_is_resolved_offline_with_pinned_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hub = FakeHub(make_model_dir(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)

    MlxWhisperBackend().prepare()

    assert hub.calls == [
        {
            "repo_id": DEFAULT_MODEL_REPO,
            "revision": DEFAULT_MODEL_REVISION,
            "local_files_only": True,
            "allow_patterns": ["config.json", "weights.safetensors", "weights.npz"],
        }
    ]


@pytest.mark.usefixtures("fake_mlx")
def test_explicit_revision_overrides_pinned_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hub = FakeHub(make_model_dir(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    backend = MlxWhisperBackend(revision="refs/pr/1")

    backend.prepare()

    assert hub.calls[0]["repo_id"] == DEFAULT_MODEL_REPO
    assert hub.calls[0]["revision"] == "refs/pr/1"
    assert backend.model_id == f"{DEFAULT_MODEL_REPO}@refs/pr/1"


@pytest.mark.usefixtures("fake_mlx")
def test_custom_repository_uses_cached_main_without_default_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hub = FakeHub(make_model_dir(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    backend = MlxWhisperBackend("someone/whisper-small-da-mlx")

    backend.prepare()

    assert hub.calls[0]["revision"] is None
    assert backend.model_id == "someone/whisper-small-da-mlx"


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_uncached_model_fails_without_download_or_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = FakeHub(snapshot=None)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)

    with pytest.raises(ModelNotAvailableError) as exc_info:
        MlxWhisperBackend().prepare()

    message = str(exc_info.value)
    assert "not available in the local Hugging Face cache" in message
    assert "never downloaded automatically" in message
    assert download_command(DEFAULT_MODEL_REPO, DEFAULT_MODEL_REVISION) in message
    # Exactly one offline lookup, for the requested model only: no fallback model.
    assert len(hub.calls) == 1
    assert hub.calls[0]["repo_id"] == DEFAULT_MODEL_REPO
    assert hub.calls[0]["local_files_only"] is True


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.parametrize(
    ("setup", "match"),
    [
        (lambda d: (d / "config.json").unlink(), "has no config.json"),
        (lambda d: (d / "weights.npz").unlink(), "has no weights file"),
        (lambda d: (d / "config.json").write_text("{not json"), "invalid config.json"),
        (lambda d: (d / "config.json").write_text("{}"), "invalid config.json"),
        (lambda d: (d / "config.json").write_text('{"n_vocab": 51864}'), "English-only"),
    ],
    ids=["no-config", "no-weights", "malformed-config", "config-without-vocab", "english-only"],
)
def test_invalid_local_model_is_rejected(
    tmp_path: Path, setup: Callable[[Path], object], match: str
) -> None:
    model_dir = make_model_dir(tmp_path)
    setup(model_dir)

    with pytest.raises(ModelNotAvailableError, match=match):
        MlxWhisperBackend(model_path=model_dir).prepare()


@pytest.mark.parametrize(
    "model", ["../escape", "not a repo", "owner/name/extra", "/no/such/dir", "./owner/name", "å/b"]
)
def test_invalid_repository_identifier_is_rejected_at_configuration(model: str) -> None:
    with pytest.raises(BackendConfigurationError, match="not a Hugging Face repository ID"):
        MlxWhisperBackend(model)


def test_download_command_for_pinned_default_lists_exact_files() -> None:
    assert download_command(DEFAULT_MODEL_REPO, DEFAULT_MODEL_REVISION) == (
        "uv run --extra mlx hf download mlx-community/whisper-small-mlx "
        f"--revision {DEFAULT_MODEL_REVISION} config.json weights.npz"
    )


@pytest.mark.parametrize(
    ("repo", "revision"),
    [("someone/whisper-da", None), ("someone/whisper-da", "v2"), (DEFAULT_MODEL_REPO, "main")],
)
def test_download_command_for_other_models_does_not_guess_files(
    repo: str, revision: str | None
) -> None:
    command = download_command(repo, revision)

    assert "weights.npz config.json" not in command
    assert not command.split("(")[0].rstrip().endswith("weights.npz")
    assert f"hf download {repo}" in command
    assert (f"--revision {revision}" in command) is (revision is not None)
    assert "must provide config.json and weights.safetensors or weights.npz" in command


# --- Transcription with mocked inference ----------------------------------------------------


@pytest.mark.security
def test_transcribe_passes_danish_transcription_settings(
    fake_mlx: FakeMlxWhisper, tmp_path: Path
) -> None:
    model_dir = make_model_dir(tmp_path)
    audio = write_wav(tmp_path / "audio.wav", samples=1600)
    backend = MlxWhisperBackend(model_path=model_dir)

    result = backend.transcribe(audio, TranscriptionOptions())  # prepares automatically

    [(samples, kwargs)] = fake_mlx.calls
    assert kwargs == {
        "path_or_hf_repo": str(model_dir),  # a local directory: MLX Whisper cannot download
        "verbose": None,
        "word_timestamps": True,
        "language": "da",
        "task": "transcribe",
    }
    assert len(samples.values) == 1600
    assert samples.values[0] == 0.5
    # Mocked MLX output converted to the typed internal model.
    assert result.language == "da"
    assert result.text == "Hej verden."
    [segment] = result.segments
    assert (segment.index, segment.start, segment.end, segment.text) == (0, 0.0, 1.2, "Hej verden.")
    assert segment.no_speech_probability == 0.02
    assert [(w.text, w.start, w.end, w.probability) for w in segment.words] == [
        ("Hej", 0.0, 0.42, 0.97),
        ("verden.", 0.42, 1.2, 0.88),
    ]


@pytest.mark.security
def test_inference_failure_is_wrapped_without_details(
    monkeypatch: pytest.MonkeyPatch, fake_mlx: FakeMlxWhisper, tmp_path: Path
) -> None:
    fake_mlx.error = RuntimeError(f"[metal] out of memory at {tmp_path}")
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(InferenceError, match=r"inference failed: RuntimeError\.$"):
        backend.transcribe(write_wav(tmp_path / "a.wav"), TranscriptionOptions())


@pytest.mark.parametrize(
    "raw",
    [
        {"text": "x", "language": "da"},
        {"text": "x", "language": "da", "segments": [{"id": 0}]},
        {"text": "x", "language": "da", "segments": [{**MLX_RESULT["segments"][0], "end": -1.0}]},
        {
            "text": "x",
            "language": "da",
            "segments": [
                {
                    **MLX_RESULT["segments"][0],
                    "words": [{"word": "x", "start": 0, "end": 1, "probability": 7}],
                }
            ],
        },
        None.__class__,
    ],
    ids=["no-segments", "incomplete-segment", "negative-end", "bad-probability", "not-a-dict"],
)
def test_unexpected_inference_output_is_rejected(
    fake_mlx: FakeMlxWhisper, tmp_path: Path, raw: Any
) -> None:
    fake_mlx.result = raw
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(TranscriptionOutputError, match="unexpected result structure"):
        backend.transcribe(write_wav(tmp_path / "a.wav"), TranscriptionOptions())


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.parametrize(
    ("wav_options", "match"),
    [({"channels": 2}, "got 2 channel"), ({"rate": 44100}, "44100 Hz")],
)
def test_audio_not_in_target_format_is_rejected(
    tmp_path: Path, wav_options: dict[str, int], match: str
) -> None:
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(TranscriptionError, match=match):
        backend.transcribe(write_wav(tmp_path / "a.wav", **wav_options), TranscriptionOptions())


@pytest.mark.usefixtures("fake_mlx")
def test_unreadable_audio_is_rejected(tmp_path: Path) -> None:
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"RIFF....not a wave file")
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))

    with pytest.raises(TranscriptionError, match=r"Could not read preprocessed audio broken\.wav"):
        backend.transcribe(broken, TranscriptionOptions())


# --- Real optional dependency (only where installed) ----------------------------------------


@pytest.mark.mlx
def test_real_mlx_whisper_imports_and_missing_model_is_reported() -> None:
    """Imports the real optional backend; uses an uncached revision so nothing can load."""
    backend = MlxWhisperBackend(DEFAULT_MODEL_REPO, revision="0" * 40)

    with pytest.raises(ModelNotAvailableError, match="not available in the local Hugging Face"):
        backend.prepare()

    assert "mlx_whisper" in sys.modules


@pytest.mark.subprocess
def test_base_package_does_not_require_optional_dependencies() -> None:
    """Import every module in a fresh interpreter with the optional packages blocked."""
    code = (
        "import sys\n"
        "for name in ('mlx', 'mlx_whisper', 'huggingface_hub', 'numpy', 'torch'):\n"
        "    sys.modules[name] = None\n"
        "import audio_processor, audio_processor.cli, audio_processor.preprocessing\n"
        "import audio_processor.transcription, audio_processor.mlx_backend\n"
        "import audio_processor.timestamps, audio_processor.transcript\n"
        "loaded = [m for m in ('mlx', 'mlx_whisper', 'huggingface_hub', 'numpy', 'torch')\n"
        "          if sys.modules.get(m) is not None]\n"
        "assert not loaded, loaded\n"
        "print('ok')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=60
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"


def test_prepared_backend_is_reused_across_transcriptions(
    monkeypatch: pytest.MonkeyPatch, fake_mlx: FakeMlxWhisper, tmp_path: Path
) -> None:
    backend = MlxWhisperBackend(model_path=make_model_dir(tmp_path))
    prepare_calls: list[None] = []
    original_prepare = backend.prepare

    def counting_prepare() -> None:
        prepare_calls.append(None)
        original_prepare()

    monkeypatch.setattr(backend, "prepare", counting_prepare)
    audio = write_wav(tmp_path / "a.wav")

    backend.transcribe(audio, TranscriptionOptions())
    backend.transcribe(audio, TranscriptionOptions())

    assert len(prepare_calls) == 1
    assert len(fake_mlx.calls) == 2


def test_incomplete_preparation_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend = MlxWhisperBackend(model_path=tmp_path)
    monkeypatch.setattr(backend, "prepare", lambda: None)

    with pytest.raises(BackendUnavailableError, match="could not be prepared"):
        backend.transcribe(tmp_path / "a.wav", TranscriptionOptions())


# --- M1: explicit model selection ------------------------------------------------------------


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_local_directory_named_like_default_repository_cannot_override_pinned_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression for M1: ./mlx-community/whisper-small-mlx must not shadow the cache."""
    working_dir = tmp_path / "cwd"
    shadow = make_model_dir(working_dir / "mlx-community", "whisper-small-mlx")
    pinned = make_model_dir(tmp_path / "hf-cache" / "snapshots", DEFAULT_MODEL_REVISION)
    hub = FakeHub(pinned)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.chdir(working_dir)
    assert Path(DEFAULT_MODEL_REPO).resolve() == shadow.resolve()  # the shadow really exists

    backend = MlxWhisperBackend()
    backend.prepare()

    assert backend._model_dir == pinned
    assert backend.model_id == f"{DEFAULT_MODEL_REPO}@{DEFAULT_MODEL_REVISION}"
    assert hub.calls[0]["revision"] == DEFAULT_MODEL_REVISION
    assert hub.calls[0]["local_files_only"] is True


@pytest.mark.usefixtures("fake_mlx")
@pytest.mark.security
def test_existing_directory_given_as_repository_is_still_a_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_model_dir(tmp_path / "models", "whisper")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "huggingface_hub", FakeHub(snapshot=None))

    with pytest.raises(ModelNotAvailableError, match="not available in the local Hugging Face"):
        MlxWhisperBackend("models/whisper").prepare()  # no silent fallback to the directory


@pytest.mark.parametrize(
    "arguments",
    [{"model": "a/b"}, {"revision": "main"}, {"model": "a/b", "revision": "main"}],
    ids=["with-model", "with-revision", "with-both"],
)
@pytest.mark.security
def test_local_model_path_rejects_repository_options(
    tmp_path: Path, arguments: dict[str, str]
) -> None:
    """Regression for L5: a revision (or repository) is never silently ignored."""
    with pytest.raises(BackendConfigurationError, match="cannot be combined") as exc_info:
        MlxWhisperBackend(model_path=tmp_path, **arguments)

    assert exc_info.value.parameter == "model_path"


@pytest.mark.parametrize("revision", ["", " main", "-x", "a b", "x" * 101])
def test_malformed_revision_is_rejected(revision: str) -> None:
    with pytest.raises(BackendConfigurationError):
        MlxWhisperBackend(revision=revision or " ")


@pytest.mark.usefixtures("fake_mlx")
def test_missing_local_model_directory_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ModelNotAvailableError, match="local:absent does not exist"):
        MlxWhisperBackend(model_path=tmp_path / "absent").prepare()


@pytest.mark.usefixtures("fake_mlx")
def test_cached_branch_is_recorded_as_resolved_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commit = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setitem(sys.modules, "huggingface_hub", FakeHub(make_model_dir(tmp_path, commit)))
    backend = MlxWhisperBackend("someone/whisper-da")

    backend.prepare()

    assert backend.model_id == f"someone/whisper-da@{commit}"


@pytest.mark.usefixtures("fake_mlx")
def test_uncached_custom_model_guidance_does_not_guess_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for L6."""
    monkeypatch.setitem(sys.modules, "huggingface_hub", FakeHub(snapshot=None))

    with pytest.raises(ModelNotAvailableError) as exc_info:
        MlxWhisperBackend("someone/whisper-da", revision="v2").prepare()

    message = str(exc_info.value)
    assert "hf download someone/whisper-da --revision v2 (the model must provide" in message
    assert "v2 config.json" not in message


# --- L4: optional dependency initialisation failures ----------------------------------------


@pytest.fixture
def broken_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, apple_silicon: None
) -> Callable[[str], None]:
    """Install a fake ``mlx_whisper`` on sys.path whose import runs ``body``."""
    monkeypatch.delitem(sys.modules, "mlx_whisper", raising=False)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    monkeypatch.syspath_prepend(str(tmp_path / "site"))

    def install(body: str) -> None:
        (tmp_path / "site").mkdir(exist_ok=True)
        (tmp_path / "site" / "mlx_whisper.py").write_text(body)

    return install


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (
            "raise OSError('dlopen(/Users/someone/.venv/lib/libmlx.dylib): image not found')",
            r"could not load a native library \(OSError\)",
        ),
        (
            "raise ImportError('dlopen(/Users/someone/.venv/lib/libmlx.dylib): symbol not found')",
            r"failed to import \(ImportError\)",
        ),
        (
            "import mlx_whisper_missing_submodule",
            r"failed to import \(ModuleNotFoundError\)|is not installed",
        ),
    ],
    ids=["native-library-oserror", "broken-importerror", "missing-submodule"],
)
@pytest.mark.security
def test_broken_optional_dependency_is_reported_without_paths(
    broken_module: Callable[[str], None], body: str, match: str
) -> None:
    broken_module(body)

    with pytest.raises(BackendUnavailableError, match=match) as exc_info:
        MlxWhisperBackend().prepare()

    assert "/Users/" not in str(exc_info.value)
    assert "uv sync --locked --extra mlx" in str(exc_info.value)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("raise TypeError('programming defect')", TypeError),
        ("raise KeyboardInterrupt", KeyboardInterrupt),
        ("raise SystemExit(3)", SystemExit),
    ],
)
@pytest.mark.security
def test_unrelated_errors_and_interrupts_are_not_swallowed(
    broken_module: Callable[[str], None], body: str, expected: type[BaseException]
) -> None:
    broken_module(body)

    with pytest.raises(expected):
        MlxWhisperBackend().prepare()
