"""Fake MLX modules and synthetic registered models for transcription tests.

``mlx_whisper``, ``mlx.core``, ``huggingface_hub`` and ``numpy`` are replaced with fakes, so
tests using them run on any platform without the optional dependencies, model weights or
inference. The matching fixtures are defined in ``tests/conftest.py``.
"""

import array
import json
import sys
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from audio_processor.model_registry import TrustedModel, snapshot_dir
from tests.benchmark_support import make_snapshot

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

MIB = 1024 * 1024
#: MLX's own default on a 16 GiB Apple Silicon machine (about 15.2 GiB), as the fake's start.
INITIAL_MLX_CACHE_LIMIT = 15_565 * MIB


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
        #: Called at the start of each inference (for observing state during inference).
        self.on_call: Callable[[], None] | None = None

    def transcribe(self, audio: Any, **kwargs: Any) -> Any:
        self.calls.append((audio, kwargs))
        if self.on_call is not None:
            self.on_call()
        if self.error is not None:
            raise self.error
        return self.result


class FakeMlxCore(ModuleType):
    """``mlx.core`` with a process-global cache limit, like the real allocator setting."""

    def __init__(self, limit: int = INITIAL_MLX_CACHE_LIMIT) -> None:
        super().__init__("mlx.core")
        self.limit = limit
        self.calls: list[int] = []
        #: Raise on the n-th call (1-based) to ``set_cache_limit``.
        self.fail_on_call: int | None = None

    def set_cache_limit(self, limit: int) -> int:
        self.calls.append(limit)
        if self.fail_on_call == len(self.calls):
            raise RuntimeError("[metal] allocator unavailable")
        previous, self.limit = self.limit, limit
        return previous


class RegistryHub(ModuleType):
    """``huggingface_hub`` resolving snapshots from a synthetic Hugging Face cache layout."""

    def __init__(self, cache_dir: Path) -> None:
        super().__init__("huggingface_hub")
        self.cache_dir = cache_dir
        self.calls: list[dict[str, Any]] = []

    def snapshot_download(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        owner, name = kwargs["repo_id"].split("/")
        snapshots = self.cache_dir / f"models--{owner}--{name}" / "snapshots"
        snapshot = snapshots / (kwargs["revision"] or "main")
        if not snapshot.is_dir():
            raise FileNotFoundError("not in local cache")
        return str(snapshot)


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


class SyntheticRegistry:
    """Registered models with synthetic files in a temporary Hugging Face cache layout.

    ``medium`` (default) and ``small`` are production models; ``large-v3`` is
    benchmark-only. Hashes are the real SHA-256 of the synthetic files.
    """

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.medium = _production(make_snapshot(cache_dir, alias="medium", revision="a" * 40))
        self.small = _production(
            make_snapshot(cache_dir, alias="small", revision="b" * 40, weights=b"small weights")
        )
        self.large = make_snapshot(
            cache_dir,
            alias="large-v3",
            revision="c" * 40,
            weights_name="weights.safetensors",
            weights=b"large weights",
        )
        self.models: Sequence[TrustedModel] = (self.small, self.medium, self.large)

    def snapshot(self, model: TrustedModel) -> Path:
        return snapshot_dir(self.cache_dir, model)


def _production(model: TrustedModel) -> TrustedModel:
    return model.model_copy(update={"production": True})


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
