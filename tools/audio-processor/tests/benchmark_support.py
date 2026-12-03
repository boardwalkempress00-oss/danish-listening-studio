"""Synthetic models and fake backends for benchmark harness tests.

Importable by benchmark worker subprocesses (the tests put the project root on
``PYTHONPATH``), so it must not import pytest or test modules. No model weights, audio or
network access are involved.
"""

import hashlib
import json
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path

from audio_processor.benchmark.integrity import TrustedFile, TrustedModel, snapshot_dir
from audio_processor.benchmark.system import GIB, NOT_RECORDED, MemorySample, ThermalSample
from audio_processor.benchmark.worker import BackendBundle
from audio_processor.transcript import (
    BackendTranscription,
    TranscribedWord,
    TranscriptionOptions,
    TranscriptSegment,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FAKE_FACTORY = "tests.benchmark_support:fake_factory"

VALID_CONFIG: dict[str, object] = {
    "n_mels": 80,
    "n_audio_ctx": 1500,
    "n_audio_state": 384,
    "n_audio_head": 6,
    "n_audio_layer": 4,
    "n_vocab": 51865,
    "n_text_ctx": 448,
    "n_text_state": 384,
    "n_text_head": 6,
    "n_text_layer": 4,
    "model_type": "whisper",
}

FAKE_TRANSCRIPTION = BackendTranscription(
    language="da",
    text="Hej med dig. Godmorgen.",
    segments=(
        TranscriptSegment(
            index=0,
            start=0.0,
            end=0.85,
            text="Hej med dig.",
            words=(
                TranscribedWord(text="Hej", start=0.0, end=0.3, probability=0.9),
                TranscribedWord(text="med", start=0.3, end=0.6, probability=0.9),
                TranscribedWord(text="dig.", start=0.6, end=0.8, probability=0.9),
            ),
        ),
        TranscriptSegment(
            index=1,
            start=1.0,
            end=1.8,
            text="Godmorgen.",
            # Starts before its segment: a raw "word_outside_segment" error that
            # normalization repairs within tolerance.
            words=(TranscribedWord(text="Godmorgen.", start=0.9, end=1.8, probability=0.8),),
        ),
    ),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_snapshot(
    cache_dir: Path,
    *,
    alias: str = "synthetic",
    weights_name: str = "weights.npz",
    config: object = VALID_CONFIG,
    weights: bytes = b"synthetic weights, not a real model",
    revision: str = "a" * 40,
) -> TrustedModel:
    """Write a Hugging Face-style snapshot (files symlinked to blobs) and its trust entry.

    Blob names are deliberately **not** SHA-256 values, like the shared blob store of
    huggingface-hub 2.x, so tests prove that file names are never trusted.
    """
    config_bytes = config if isinstance(config, bytes) else json.dumps(config).encode()
    model = TrustedModel(
        alias=alias,
        repo=f"test-owner/whisper-{alias}",
        revision=revision,
        config=TrustedFile(
            name="config.json", sha256=sha256_bytes(config_bytes), size_bytes=len(config_bytes)
        ),
        weights=TrustedFile(
            name=weights_name,  # type: ignore[arg-type]  # validated by pydantic
            sha256=sha256_bytes(weights),
            size_bytes=len(weights),
        ),
        precision="float16",
    )
    snapshot = snapshot_dir(cache_dir, model)
    blobs = snapshot.parents[1] / "blobs"
    snapshot.mkdir(parents=True)
    blobs.mkdir()
    for number, (name, data) in enumerate((("config.json", config_bytes), (weights_name, weights))):
        blob = blobs / f"misleading-name-{number}"
        blob.write_bytes(data)
        (snapshot / name).symlink_to(blob)
    return model


@dataclass
class FakeBackend:
    result: BackendTranscription = FAKE_TRANSCRIPTION
    delay_seconds: float = 0.0
    connect: bool = False
    #: Per-call delays (seconds), used before ``delay_seconds``.
    delays: list[float] = field(default_factory=list)

    @property
    def name(self) -> str:
        return "fake"

    @property
    def model_id(self) -> str:
        return "fake/model@test"

    def prepare(self) -> None:
        return None

    def transcribe(self, audio_path: Path, options: TranscriptionOptions) -> BackendTranscription:
        delay = self.delays.pop(0) if self.delays else self.delay_seconds
        if delay:
            time.sleep(delay)
        if self.connect:
            socket.create_connection(("example.invalid", 443), timeout=1)
        return self.result


@dataclass
class FakeMemory:
    limits: list[int] = field(default_factory=list)
    resets: int = 0

    def reset_peak(self) -> None:
        self.resets += 1

    def snapshot(self) -> tuple[int, int, int]:
        return (100 * 2**20, 300 * 2**20, 50 * 2**20)

    def set_cache_limit(self, limit_bytes: int) -> None:
        self.limits.append(limit_bytes)


def fake_factory(model_dir: Path) -> BackendBundle:
    return BackendBundle(FakeBackend(), FakeMemory())


def slow_factory(model_dir: Path) -> BackendBundle:
    return BackendBundle(FakeBackend(delay_seconds=60.0), FakeMemory())


def hang_after_first_run_factory(model_dir: Path) -> BackendBundle:
    """The cold run finishes; the first warm run hangs until the worker is stopped."""
    return BackendBundle(FakeBackend(delays=[0.0], delay_seconds=60.0), FakeMemory())


def network_factory(model_dir: Path) -> BackendBundle:
    return BackendBundle(FakeBackend(connect=True), None)


def broken_factory(model_dir: Path) -> BackendBundle:
    raise RuntimeError(f"cannot load {model_dir}")  # the path must not reach the report


NOT_CALLABLE = "not a factory"


@dataclass
class FakeProbe:
    """Scripted system probe: plenty of disk, normal pressure and nominal thermal state.

    ``interrupt_after``: the next memory sample after that many raises ``KeyboardInterrupt``
    once, like a single Ctrl-C.
    """

    samples: list[MemorySample] = field(default_factory=list)
    free_disk: int = 100 * GIB
    default: MemorySample = field(
        default_factory=lambda: MemorySample(pressure_level=1, free_percent=50, swap_used_bytes=0)
    )
    interrupt_after: int | None = None
    calls: int = 0
    interrupted: bool = False
    thermal: list[int | None] = field(default_factory=list)
    thermal_default: int | None = 0
    pmset: tuple[str | None, str | None] = (NOT_RECORDED, NOT_RECORDED)

    def memory_sample(self) -> MemorySample:
        self.calls += 1
        if (
            self.interrupt_after is not None
            and self.calls > self.interrupt_after
            and not self.interrupted
        ):
            self.interrupted = True
            raise KeyboardInterrupt
        return self.samples.pop(0) if self.samples else self.default

    def thermal_state(self) -> int | None:
        return self.thermal.pop(0) if self.thermal else self.thermal_default

    def thermal_sample(self) -> ThermalSample:
        return ThermalSample(self.thermal_state(), *self.pmset)

    def free_disk_bytes(self, path: Path) -> int:
        return self.free_disk
