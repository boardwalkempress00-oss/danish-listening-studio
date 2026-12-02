"""Local Whisper benchmark harness (development tool, not part of the production pipeline).

The harness runs the production transcription path (:func:`audio_processor.transcription.
transcribe_audio` with :class:`audio_processor.mlx_backend.MlxWhisperBackend`) against pinned,
hash-verified models, one model and one worker process at a time, and writes a structured
JSON report. See ``docs/runbooks/whisper-benchmark.md``.

Modules:

- :mod:`.metrics`: values labelled *measured*, *estimated* or *unavailable*.
- :mod:`.text_metrics`: deterministic Danish text normalization, WER and CER.
- :mod:`.integrity`: trusted SHA-256 hashes of pinned model revisions; fail-closed checks.
- :mod:`.system`: macOS memory pressure, swap, disk and environment probes.
- :mod:`.report`: the JSON report schema.
- :mod:`.worker`: the isolated, offline worker process that loads a model and transcribes.
- :mod:`.runner`: preflight checks, sequential orchestration, monitoring and termination.
- :mod:`.cli`: ``python -m audio_processor.benchmark``.

Nothing here downloads models, calls paid APIs or uses cloud resources, and production
behaviour (including MLX memory settings) is unchanged.
"""

from audio_processor.errors import AudioProcessingError


class BenchmarkError(AudioProcessingError):
    """Base class for benchmark harness errors."""


class ModelIntegrityError(BenchmarkError):
    """Model files do not match the trusted hashes or metadata of the pinned revision."""


class UntrustedModelError(BenchmarkError):
    """The requested model revision has no trusted hashes in the registry."""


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
