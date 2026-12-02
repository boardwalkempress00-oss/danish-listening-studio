"""JSON report schema of the benchmark harness (``schema_version`` 3).

Reports contain file names and SHA-256 hashes, never absolute local paths, and never the
transcript text itself: hypotheses are stored as separate files next to the report, under
the git-ignored ``data/benchmarks/`` directory.

Version 2 (Step 3.9.3A) adds, without removing or renaming anything:

- per-process ``worker_evidence``, ``integrity`` and ``network_verification``, so missing
  worker evidence is reported as ``unknown`` instead of looking like a clean result;
- model-level ``network_verification`` and the integrity value ``unknown``;
- the abort reason ``swap_growth`` (version 1 reported swap growth as ``memory_pressure``);
- session-wide swap and thermal information (``session``), and per-process thermal and
  session swap figures.

Version 3 (Step 3.9.4A) adds ``provenance``: the Git commit, whether the working tree and the
``audio_processor`` package are clean, and a fingerprint of the package's Python sources
(:mod:`.provenance`).

Version 1 and 2 reports still validate: the new fields default to ``unknown`` or ``None``.
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, NonNegativeInt

from audio_processor.benchmark.integrity import VerifiedFile
from audio_processor.benchmark.metrics import Metric, Summary
from audio_processor.benchmark.provenance import SourceProvenance
from audio_processor.benchmark.system import EnvironmentInfo, ResourceLimits
from audio_processor.benchmark.text_metrics import AccuracyScore
from audio_processor.transcript import TranscriptionOptions

REPORT_SCHEMA_VERSION: Literal[3] = 3
SWAP_NOTE = (
    "Swap is system-wide: macOS may page out other applications, so swap growth cannot be "
    "attributed to the benchmark process alone."
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Outcome(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"
    SKIPPED = "skipped"


class AbortReason(StrEnum):
    """Why the harness stopped a worker or the whole benchmark."""

    DISK_SPACE = "disk_space"
    MEMORY_PRESSURE = "memory_pressure"
    SWAP_GROWTH = "swap_growth"
    MEMORY_MONITORING_UNAVAILABLE = "memory_monitoring_unavailable"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"
    NETWORK_ACCESS_ATTEMPT = "network_access_attempt"
    MODEL_NOT_AVAILABLE = "model_not_available"
    INTEGRITY_FAILURE = "integrity_failure"
    WORKER_FAILED = "worker_failed"
    EARLIER_ABORT = "earlier_abort"


#: Reasons that stop the whole benchmark, not only the current model.
RESOURCE_ABORTS = frozenset(
    {
        AbortReason.DISK_SPACE,
        AbortReason.MEMORY_PRESSURE,
        AbortReason.SWAP_GROWTH,
        AbortReason.MEMORY_MONITORING_UNAVAILABLE,
        AbortReason.INTERRUPTED,
    }
)


class RunTimings(_Frozen):
    """Wall-clock seconds of one ``transcribe_audio`` call, split by phase."""

    total: Metric
    prepare: Metric
    preprocessing: Metric
    inference: Metric
    postprocessing: Metric


class MlxMemory(_Frozen):
    """MLX Metal allocator figures (unified memory, largely outside process RSS)."""

    active: Metric
    peak: Metric
    cache: Metric


class TimestampStats(_Frozen):
    """Structural timestamp validity only: not alignment accuracy against real speech."""

    raw_status: str
    normalized_status: str
    raw_errors: NonNegativeInt
    raw_warnings: NonNegativeInt
    normalized_errors: NonNegativeInt
    normalized_warnings: NonNegativeInt
    issue_counts: dict[str, int]
    actions_applied: NonNegativeInt
    actions_declined: NonNegativeInt
    segments: NonNegativeInt
    words: NonNegativeInt
    alignment_accuracy: Metric


class RunOutput(_Frozen):
    language: str
    text_sha256: str
    words_sha256: str
    segment_count: NonNegativeInt
    word_count: NonNegativeInt
    hypothesis_file: str | None


class RunResult(_Frozen):
    kind: Literal["cold", "warm"]
    index: NonNegativeInt
    timings: RunTimings
    real_time_factor: Metric
    process_peak_rss: Metric
    mlx_memory: MlxMemory
    timestamps: TimestampStats
    output: RunOutput
    accuracy: AccuracyScore | None
    accuracy_note: str


class SystemMemorySummary(_Frozen):
    """System-wide observations while a worker ran (not attributable to it alone)."""

    samples: NonNegativeInt
    unavailable_samples: NonNegativeInt
    baseline_pressure_level: int | None
    max_pressure_level: int | None
    min_free_percent: int | None
    baseline_swap_used_bytes: int | None
    max_swap_growth_bytes: int | None
    warnings: tuple[str, ...]
    #: Swap in use when the benchmark session started, and the largest growth since then
    #: observed while this worker ran (version 2; ``None`` in version 1 reports).
    session_baseline_swap_used_bytes: int | None = None
    max_session_swap_growth_bytes: int | None = None


class ThermalSnapshot(_Frozen):
    """Thermal state at one moment. ``state`` ``None`` means it could not be read."""

    state: int | None
    state_name: str
    thermal_warning: str | None
    performance_warning: str | None


class ThermalSummary(_Frozen):
    """Thermal state sampled while a worker ran (``NSProcessInfo.thermalState``)."""

    samples: NonNegativeInt
    unavailable_samples: NonNegativeInt
    start_state: int | None
    max_state: int | None
    end_state: int | None
    warnings: tuple[str, ...]


WorkerEvidence = Literal["complete", "partial", "none", "unknown"]
ProcessIntegrity = Literal["verified", "failed", "not_verified", "unknown"]
NetworkVerification = Literal["no_attempts", "attempts_detected", "unknown"]


class ProcessResult(_Frozen):
    """One worker process: one process-cold run followed by warm runs."""

    index: NonNegativeInt
    outcome: Outcome
    abort_reason: AbortReason | None
    detail: str | None
    exit_code: int | None
    wall_seconds: Metric
    integrity_seconds: Metric
    model_load_seconds: Metric
    runs: tuple[RunResult, ...]
    system_memory: SystemMemorySummary
    #: Attempts recorded by the worker's guard. Empty does **not** mean offline execution was
    #: verified: see ``network_verification``.
    network_attempts: tuple[str, ...]
    #: ``complete``: the worker wrote its final result. ``partial``: it was stopped or exited
    #: after writing progress (verified model and finished runs). ``none``: no evidence.
    worker_evidence: WorkerEvidence = "unknown"
    #: ``verified`` only with a verification result from the worker; ``not_verified`` when
    #: the worker reported that it could not verify (for example a missing model).
    integrity: ProcessIntegrity = "unknown"
    #: ``no_attempts`` only when the worker finished with its network guard installed.
    network_verification: NetworkVerification = "unknown"
    thermal: ThermalSummary | None = None


class Consistency(_Frozen):
    runs_compared: NonNegativeInt
    distinct_texts: NonNegativeInt
    distinct_word_timings: NonNegativeInt
    identical: bool | None


class ModelSummary(_Frozen):
    cold_total_seconds: Summary
    warm_total_seconds: Summary
    cold_real_time_factor: Summary
    warm_real_time_factor: Summary
    warm_inference_seconds: Summary
    mlx_peak_bytes: Summary
    word_error_rate: Summary
    character_error_rate: Summary


class ModelResult(_Frozen):
    alias: str
    repo: str
    revision: str
    precision: str
    trust_provenance: str
    integrity: Literal["verified", "failed", "not_checked", "unknown"]
    verified_files: tuple[VerifiedFile, ...]
    storage_bytes: Metric
    outcome: Outcome
    abort_reason: AbortReason | None
    detail: str | None
    processes: tuple[ProcessResult, ...]
    consistency: Consistency
    summary: ModelSummary
    network_verification: NetworkVerification = "unknown"


class AudioInfo(_Frozen):
    name: str
    sha256: str
    size_bytes: NonNegativeInt
    format_name: str
    codec_name: str
    sample_rate: int
    channels: int
    duration: Metric


class ReferenceInfo(_Frozen):
    available: bool
    name: str | None
    sha256: str | None
    declaration: str | None
    normalization: str
    words: NonNegativeInt | None
    note: str


class BenchmarkConfiguration(_Frozen):
    decoding: TranscriptionOptions
    decoding_note: str
    process_cold_runs: NonNegativeInt
    warm_runs_per_process: NonNegativeInt
    timeout_seconds: float
    termination_grace_seconds: float
    limits: ResourceLimits
    mlx_cache_limit_bytes: int | None
    offline: bool


class SessionResources(_Frozen):
    """System-wide resources over the whole benchmark session (not attributable to it)."""

    swap_note: str = SWAP_NOTE
    swap_growth_limit_bytes: int
    baseline_pressure_level: int | None
    baseline_swap_used_bytes: int | None
    max_swap_used_bytes: int | None
    max_swap_growth_bytes: int | None
    final_pressure_level: int | None
    final_swap_used_bytes: int | None
    thermal_before: ThermalSnapshot
    max_thermal_state: int | None
    thermal_after: ThermalSnapshot | None
    thermal_warnings: tuple[str, ...]


class BenchmarkReport(_Frozen):
    schema_version: Literal[1, 2, 3] = REPORT_SCHEMA_VERSION
    benchmark_id: str
    created_at: datetime
    harness_version: str
    outcome: Outcome
    abort_reason: AbortReason | None
    detail: str | None
    environment: EnvironmentInfo
    configuration: BenchmarkConfiguration
    audio: AudioInfo
    reference: ReferenceInfo
    preflight_notes: tuple[str, ...]
    models: tuple[ModelResult, ...]
    session: SessionResources | None = None
    #: Which code produced this report (version 3; ``None`` in older reports).
    provenance: SourceProvenance | None = None
