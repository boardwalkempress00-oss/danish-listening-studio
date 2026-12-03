"""Local Whisper benchmark harness (development tool, not part of the production pipeline).

The harness runs the production transcription path (:func:`audio_processor.transcription.
transcribe_audio` with :class:`audio_processor.mlx_backend.MlxWhisperBackend`) against pinned,
hash-verified models, one model and one worker process at a time, and writes a structured
JSON report. See ``docs/runbooks/whisper-benchmark.md``.

Modules:

- :mod:`.metrics`: values labelled *measured*, *estimated* or *unavailable*.
- :mod:`.text_metrics`: deterministic Danish text normalization, WER and CER.
- :mod:`.integrity`: re-exports the shared registry of pinned, hash-verified models
  (:mod:`audio_processor.model_registry`).
- :mod:`.system`: macOS memory pressure, swap, disk and environment probes.
- :mod:`.report`: the JSON report schema.
- :mod:`.worker`: the isolated, offline worker process that loads a model and transcribes.
- :mod:`.runner`: preflight checks, sequential orchestration, monitoring and termination.
- :mod:`.cli`: ``python -m audio_processor.benchmark``.

Nothing here downloads models, calls paid APIs or uses cloud resources. The harness does not
change production behaviour; its worker controls MLX cache settings itself (see :mod:`.worker`).
"""

from audio_processor.errors import (
    AudioProcessingError,
    ModelIntegrityError,
    UntrustedModelError,
)


class BenchmarkError(AudioProcessingError):
    """Base class for benchmark harness errors."""


class PreflightError(BenchmarkError):
    """The benchmark must not start (unsafe output location, concurrent run, bad input)."""


class ReferenceTranscriptError(BenchmarkError):
    """The reference transcript is missing, invalid or not declared human-verified."""


__all__ = [
    "BenchmarkError",
    "ModelIntegrityError",
    "PreflightError",
    "ReferenceTranscriptError",
    "UntrustedModelError",
]
