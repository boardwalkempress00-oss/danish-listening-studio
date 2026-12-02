"""Benchmark orchestration: preflight checks, sequential workers, monitoring and reports.

Safety rules enforced here:

- **Private output only:** inside a Git work tree the output directory must be ignored by
  Git (``git check-ignore``); otherwise the benchmark refuses to start.
- **One benchmark at a time:** an exclusive lock in the output directory.
- **Sequential:** one model and one worker process at a time; never in parallel.
- **Resources:** at least 20 GiB free disk (output and model-cache file systems), kernel memory
  pressure below critical and bounded swap growth, checked before every worker process and
  sampled while each worker runs. Swap growth is limited twice with the same limit: from the
  start of each worker, and cumulatively from the start of the benchmark session (that
  baseline is never reset). Swap is system-wide, so growth is not attributable to the
  benchmark alone. Thermal state is recorded (never assumed normal) but does not abort.
  A worker exceeding its timeout is stopped.
- **Termination:** each worker runs in its own process group. Stopping sends ``SIGTERM`` to the
  group, waits a grace period, then sends ``SIGKILL``; its temporary directory is removed.
- **Fail closed:** an unregistered model, a missing model, an integrity failure or a network
  attempt stops that model; resource aborts stop the whole benchmark. Every stop is recorded
  with an explicit reason in the report, which is written even when the run is interrupted.
- **Evidence:** a worker that is stopped keeps the progress it wrote (verified model,
  finished runs). Without evidence, integrity and offline execution are reported as
  ``unknown``, never as verified.
- **Accuracy:** WER and CER only against a reference the operator declares human-verified.
"""

import contextlib
import fcntl
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveFloat

from audio_processor import __version__
from audio_processor.benchmark import PreflightError, ReferenceTranscriptError
from audio_processor.benchmark.integrity import (
    TRUSTED_MODELS,
    TrustedModel,
    find_trusted_model,
    hub_cache_dir,
    sha256_file,
)
from audio_processor.benchmark.metrics import (
    Metric,
    estimated,
    measured,
    summarize,
    unavailable,
)
from audio_processor.benchmark.provenance import SourceProvenance, collect_provenance
from audio_processor.benchmark.report import (
    REPORT_SCHEMA_VERSION,
    RESOURCE_ABORTS,
    AbortReason,
    AudioInfo,
    BenchmarkConfiguration,
    BenchmarkReport,
    Consistency,
    ModelResult,
    ModelSummary,
    NetworkVerification,
    Outcome,
    ProcessIntegrity,
    ProcessResult,
    ReferenceInfo,
    RunResult,
    SessionResources,
    SystemMemorySummary,
    ThermalSnapshot,
    ThermalSummary,
    WorkerEvidence,
)
from audio_processor.benchmark.system import (
    GIB,
    CommandRunner,
    EnvironmentInfo,
    MacSystemProbe,
    MemorySample,
    ResourceLimits,
    SystemProbe,
    ThermalSample,
    ThermalState,
    collect_environment,
    memory_warnings,
    pressure_abort_reason,
    run_command,
    swap_abort_reason,
    swap_growth,
    thermal_state_name,
)
from audio_processor.benchmark.text_metrics import NORMALIZATION_VERSION, normalize_danish, score
from audio_processor.benchmark.worker import (
    DEFAULT_BACKEND_FACTORY,
    OFFLINE_ENVIRONMENT,
    WorkerJob,
    WorkerResult,
)
from audio_processor.preprocessing import probe_audio
from audio_processor.safe_output import write_new_file
from audio_processor.transcript import TranscriptionOptions

LOCK_NAME = ".benchmark.lock"
MAX_REFERENCE_BYTES = 5 * 1024 * 1024
TIMEOUT_FLOOR_SECONDS = 600.0
TIMEOUT_MARGIN_SECONDS = 300.0
#: Consecutive unreadable memory samples tolerated before a run is stopped.
MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES = 3
DECODING_NOTE = (
    "Production settings: language, task and word timestamps as listed; all other decoding "
    "options are the mlx-whisper defaults of the installed version (fp16, temperature fallback "
    "0.0-1.0, condition_on_previous_text=True)."
)
NO_REFERENCE_NOTE = (
    "No human-verified reference transcript was supplied; WER and CER are unavailable. "
    "Whisper output is never used as ground truth."
)

WorkerCommand = Callable[[Path], list[str]]


class BenchmarkConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    audio_path: Path
    models: tuple[str, ...] = Field(min_length=1)
    output_dir: Path
    cache_dir: Path | None = None
    process_cold_runs: int = Field(default=3, ge=1)
    warm_runs: NonNegativeInt = 3
    timeout_seconds: PositiveFloat | None = None
    termination_grace_seconds: PositiveFloat = 30.0
    limits: ResourceLimits = ResourceLimits()
    mlx_cache_limit_bytes: NonNegativeInt | None = None
    reference_path: Path | None = None
    reference_human_verified: bool = False
    backend_factory: str = DEFAULT_BACKEND_FACTORY


def default_timeout(audio_seconds: float, runs_per_process: int) -> float:
    """Per worker process: one real-time pass per run plus 5 minutes, at least 10 minutes."""
    return max(TIMEOUT_FLOOR_SECONDS, runs_per_process * audio_seconds + TIMEOUT_MARGIN_SECONDS)


def worker_command(job_path: Path) -> list[str]:
    return [sys.executable, "-m", "audio_processor.benchmark.worker", str(job_path)]


# --- Preflight ------------------------------------------------------------------------------


def _existing_ancestor(path: Path) -> Path:
    candidate = path.absolute()
    while not candidate.exists():
        candidate = candidate.parent
    return candidate


def check_output_location(output_dir: Path, runner: CommandRunner = run_command) -> str:
    """Refuse an output directory inside a Git work tree unless Git ignores it.

    Returns a short description of the check. Fails closed when Git cannot answer.
    """
    git = shutil.which("git")
    if git is None:
        raise PreflightError("Git is not available, so ignore rules cannot be verified.")
    anchor = _existing_ancestor(output_dir)
    top = runner([git, "-C", str(anchor), "rev-parse", "--show-toplevel"])
    if top is None:
        return "outside any Git work tree"
    probe = output_dir.absolute() / "benchmark-report.json"
    if runner([git, "-C", top, "check-ignore", "--quiet", str(probe)]) is None:
        raise PreflightError(
            f"Output directory {output_dir.name}/ is inside the repository but not ignored by "
            "Git. Use data/benchmarks/ (ignored) so private results are never committed."
        )
    return "ignored by Git"


@contextlib.contextmanager
def exclusive_lock(output_dir: Path) -> Iterator[None]:
    """Hold an exclusive lock so only one benchmark runs at a time."""
    with (output_dir / LOCK_NAME).open("a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise PreflightError("Another benchmark is already running.") from error
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True, slots=True)
class Reference:
    text: str
    info: ReferenceInfo


def load_reference(path: Path | None, human_verified: bool) -> Reference | None:
    """Load an optional reference transcript (UTF-8 ``.txt``, declared human-verified)."""
    if path is None:
        return None
    if not human_verified:
        raise ReferenceTranscriptError(
            "A reference transcript must be declared human-verified "
            "(--reference-human-verified). Whisper output is never accepted as ground truth."
        )
    if path.suffix.lower() != ".txt" or not path.is_file():
        raise ReferenceTranscriptError(f"Reference {path.name} must be an existing .txt file.")
    if path.stat().st_size > MAX_REFERENCE_BYTES:
        raise ReferenceTranscriptError(f"Reference {path.name} is larger than 5 MiB.")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ReferenceTranscriptError(f"Reference {path.name} is not UTF-8 text.") from error
    if text.lstrip().startswith(("{", "[")):
        raise ReferenceTranscriptError(
            f"Reference {path.name} looks like JSON. Supply plain human-verified text, not a "
            "transcript produced by this tool."
        )
    words = normalize_danish(text).split()
    if not words:
        raise ReferenceTranscriptError(f"Reference {path.name} contains no words.")
    return Reference(
        text=text,
        info=ReferenceInfo(
            available=True,
            name=path.name,
            sha256=sha256_file(path),
            declaration="declared human-verified by the operator",
            normalization=NORMALIZATION_VERSION,
            words=len(words),
            note="WER and CER are computed against this reference after normalization.",
        ),
    )


Abort = tuple[AbortReason, str]


def _max(current: int | None, value: int | None) -> int | None:
    if value is None:
        return current
    return value if current is None else max(current, value)


def thermal_warning(state: int | None) -> str | None:
    if state is None or state == ThermalState.NOMINAL:
        return None
    return f"thermal state {thermal_state_name(state)}"


def snapshot_thermal(sample: ThermalSample) -> ThermalSnapshot:
    return ThermalSnapshot(
        state=sample.state,
        state_name=thermal_state_name(sample.state),
        thermal_warning=sample.thermal_warning,
        performance_warning=sample.performance_warning,
    )


@dataclass
class SessionMonitor:
    """System-wide swap and thermal state across the whole benchmark session.

    The swap baseline is taken once, before the first worker, and never reset.
    """

    baseline: MemorySample
    limits: ResourceLimits
    thermal_before: ThermalSample
    max_swap_used: int | None = None
    max_growth: int | None = None
    max_thermal: int | None = None
    thermal_warnings: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.observe(self.baseline)
        self.observe_thermal(self.thermal_before.state)

    def observe(self, sample: MemorySample) -> Abort | None:
        self.max_swap_used = _max(self.max_swap_used, sample.swap_used_bytes)
        self.max_growth = _max(self.max_growth, swap_growth(sample, self.baseline))
        reason = swap_abort_reason(sample, self.baseline, self.limits, "session")
        return (AbortReason.SWAP_GROWTH, reason) if reason else None

    def observe_thermal(self, state: int | None) -> None:
        self.max_thermal = _max(self.max_thermal, state)
        if warning := thermal_warning(state):
            self.thermal_warnings.add(warning)

    def summary(
        self, final: MemorySample | None, thermal_after: ThermalSample | None
    ) -> SessionResources:
        return SessionResources(
            swap_growth_limit_bytes=self.limits.max_swap_growth_bytes,
            baseline_pressure_level=self.baseline.pressure_level,
            baseline_swap_used_bytes=self.baseline.swap_used_bytes,
            max_swap_used_bytes=self.max_swap_used,
            max_swap_growth_bytes=self.max_growth,
            final_pressure_level=final.pressure_level if final else None,
            final_swap_used_bytes=final.swap_used_bytes if final else None,
            thermal_before=snapshot_thermal(self.thermal_before),
            max_thermal_state=self.max_thermal,
            thermal_after=snapshot_thermal(thermal_after) if thermal_after else None,
            thermal_warnings=tuple(sorted(self.thermal_warnings)),
        )


def resource_preflight(
    probe: SystemProbe,
    limits: ResourceLimits,
    paths: Sequence[Path],
    session: SessionMonitor | None = None,
    sample: MemorySample | None = None,
) -> Abort | None:
    """Check disk, memory monitoring, critical pressure and session swap growth."""
    for path in paths:
        free = probe.free_disk_bytes(_existing_ancestor(path))
        if free < limits.min_free_disk_bytes:
            return (
                AbortReason.DISK_SPACE,
                f"{free / GIB:.1f} GiB free, at least {limits.min_free_disk_bytes / GIB:.0f} GiB "
                "required",
            )
    sample = sample or probe.memory_sample()
    if not sample.available and limits.require_memory_monitoring:
        return (
            AbortReason.MEMORY_MONITORING_UNAVAILABLE,
            "kernel memory pressure or swap usage cannot be read",
        )
    if reason := pressure_abort_reason(sample, limits):
        return AbortReason.MEMORY_PRESSURE, reason
    return session.observe(sample) if session else None


# --- Worker supervision ----------------------------------------------------------------------


@dataclass
class MemoryTracker:
    """Memory and thermal observations while one worker runs."""

    baseline: MemorySample
    limits: ResourceLimits
    session: SessionMonitor | None = None
    samples: int = 0
    unavailable_samples: int = 0
    consecutive_unavailable: int = 0
    max_level: int | None = None
    min_free: int | None = None
    max_growth: int | None = None
    max_session_growth: int | None = None
    warnings: set[str] = field(default_factory=set)
    thermal_samples: int = 0
    thermal_unavailable: int = 0
    thermal_start: int | None = None
    thermal_max: int | None = None
    thermal_end: int | None = None
    thermal_warnings: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if self.session is not None:
            self.session.observe(self.baseline)

    def observe(self, sample: MemorySample) -> Abort | None:
        self.samples += 1
        if not sample.available:
            self.unavailable_samples += 1
            self.consecutive_unavailable += 1
            if (
                self.limits.require_memory_monitoring
                and self.consecutive_unavailable >= MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES
            ):
                return (
                    AbortReason.MEMORY_MONITORING_UNAVAILABLE,
                    f"{self.consecutive_unavailable} consecutive memory samples were unreadable",
                )
        else:
            self.consecutive_unavailable = 0
        self.max_level = _max(self.max_level, sample.pressure_level)
        if sample.free_percent is not None:
            self.min_free = min(self.min_free or 100, sample.free_percent)
        self.max_growth = _max(self.max_growth, swap_growth(sample, self.baseline))
        self.warnings.update(memory_warnings(sample, self.limits))
        if reason := pressure_abort_reason(sample, self.limits):
            return AbortReason.MEMORY_PRESSURE, reason
        if reason := swap_abort_reason(sample, self.baseline, self.limits, "worker"):
            return AbortReason.SWAP_GROWTH, reason
        if self.session is not None:
            session_abort = self.session.observe(sample)
            self.max_session_growth = _max(
                self.max_session_growth, swap_growth(sample, self.session.baseline)
            )
            return session_abort
        return None

    def observe_thermal(self, state: int | None) -> None:
        self.thermal_samples += 1
        if state is None:
            self.thermal_unavailable += 1
        if self.thermal_samples == 1:
            self.thermal_start = state
        self.thermal_end = state
        self.thermal_max = _max(self.thermal_max, state)
        if warning := thermal_warning(state):
            self.thermal_warnings.add(warning)
        if self.session is not None:
            self.session.observe_thermal(state)

    def summary(self) -> SystemMemorySummary:
        return SystemMemorySummary(
            samples=self.samples,
            unavailable_samples=self.unavailable_samples,
            baseline_pressure_level=self.baseline.pressure_level,
            max_pressure_level=self.max_level,
            min_free_percent=self.min_free,
            baseline_swap_used_bytes=self.baseline.swap_used_bytes,
            max_swap_growth_bytes=self.max_growth,
            warnings=tuple(sorted(self.warnings)),
            session_baseline_swap_used_bytes=(
                self.session.baseline.swap_used_bytes if self.session else None
            ),
            max_session_swap_growth_bytes=self.max_session_growth,
        )

    def thermal_summary(self) -> ThermalSummary:
        return ThermalSummary(
            samples=self.thermal_samples,
            unavailable_samples=self.thermal_unavailable,
            start_state=self.thermal_start,
            max_state=self.thermal_max,
            end_state=self.thermal_end,
            warnings=tuple(sorted(self.thermal_warnings)),
        )


@dataclass(frozen=True, slots=True)
class ProcessOutcome:
    exit_code: int | None
    abort_reason: AbortReason | None
    detail: str | None
    wall_seconds: float
    memory: SystemMemorySummary
    interrupted: bool = False
    thermal: ThermalSummary | None = None


def _signal_group(pid: int, signal_number: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal_number)


def terminate(process: "subprocess.Popen[bytes]", grace_seconds: float) -> None:
    """Stop a worker and its children: SIGTERM to the group, then SIGKILL after the grace."""
    _signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        _signal_group(process.pid, signal.SIGKILL)
        process.wait()
    _signal_group(process.pid, signal.SIGKILL)  # children that outlived the worker


def supervise(
    command: Sequence[str],
    *,
    environment: dict[str, str],
    timeout_seconds: float,
    grace_seconds: float,
    probe: SystemProbe,
    limits: ResourceLimits,
    log_path: Path,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    session: SessionMonitor | None = None,
) -> ProcessOutcome:
    """Run one worker, sampling memory and thermal state until it exits, aborts or times out."""
    tracker = MemoryTracker(baseline=probe.memory_sample(), limits=limits, session=session)
    tracker.observe_thermal(probe.thermal_state())
    started = clock()
    with log_path.open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            list(command),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    abort: Abort | None = None
    try:
        while process.poll() is None:
            abort = tracker.observe(probe.memory_sample())
            tracker.observe_thermal(probe.thermal_state())
            if abort is None and clock() - started > timeout_seconds:
                abort = (AbortReason.TIMEOUT, f"worker exceeded {timeout_seconds:.0f} s")
            if abort is not None:
                terminate(process, grace_seconds)
                break
            sleep(limits.sample_interval_seconds)
    except KeyboardInterrupt:
        terminate(process, grace_seconds)
        return ProcessOutcome(
            exit_code=process.returncode,
            abort_reason=AbortReason.INTERRUPTED,
            detail="interrupted by the operator",
            wall_seconds=clock() - started,
            memory=tracker.summary(),
            interrupted=True,
            thermal=tracker.thermal_summary(),
        )
    return ProcessOutcome(
        exit_code=process.returncode,
        abort_reason=abort[0] if abort else None,
        detail=abort[1] if abort else None,
        wall_seconds=clock() - started,
        memory=tracker.summary(),
        thermal=tracker.thermal_summary(),
    )


# --- Result assembly ---------------------------------------------------------------------------


_FAILURE_REASONS = {
    "integrity": AbortReason.INTEGRITY_FAILURE,
    "model_not_available": AbortReason.MODEL_NOT_AVAILABLE,
}


def _model_load_estimate(runs: Sequence[RunResult]) -> Metric:
    cold = [run.timings.inference.value for run in runs if run.kind == "cold"]
    warm = [run.timings.inference.value for run in runs if run.kind == "warm"]
    if not cold or not warm or cold[0] is None or None in warm:
        return unavailable("s", "needs a cold and at least one warm run")
    difference = cold[0] - statistics.median([value for value in warm if value is not None])
    if difference < 0:
        return unavailable("s", "cold inference was not slower than warm inference")
    return estimated(
        difference,
        "s",
        "cold inference minus median warm inference: model loading plus first-call MLX set-up",
    )


def _finish_runs(
    worker: WorkerResult, model: TrustedModel, reference: Reference | None, hypothesis_dir: Path
) -> tuple[RunResult, ...]:
    finished = []
    for item in worker.runs:
        file_name = f"{model.alias}-{item.run.output.text_sha256[:16]}.txt"
        path = hypothesis_dir / file_name
        if not path.exists():
            hypothesis_dir.mkdir(parents=True, exist_ok=True)
            write_new_file(path, item.text.encode("utf-8"))
        accuracy = score(reference.text, item.text) if reference else None
        note = (
            "scored against the declared human-verified reference"
            if reference
            else NO_REFERENCE_NOTE
        )
        output = item.run.output.model_copy(
            update={
                "hypothesis_file": f"{hypothesis_dir.parent.name}/{hypothesis_dir.name}/{file_name}"
            }
        )
        finished.append(
            item.run.model_copy(
                update={"output": output, "accuracy": accuracy, "accuracy_note": note}
            )
        )
    return tuple(finished)


def worker_evidence(worker: WorkerResult | None) -> WorkerEvidence:
    if worker is None:
        return "none"
    return "partial" if worker.status == "in_progress" else "complete"


def process_integrity(worker: WorkerResult | None) -> ProcessIntegrity:
    """Integrity is ``verified`` only with a verification result from the worker."""
    if worker is None:
        return "unknown"
    if worker.error_kind == "integrity":
        return "failed"
    if worker.verified is not None:
        return "verified"
    return "not_verified" if worker.status != "in_progress" else "unknown"


def network_verification(worker: WorkerResult | None) -> NetworkVerification:
    """``no_attempts`` only when the worker finished with its network guard installed."""
    if worker is None:
        return "unknown"
    if worker.network_attempts:
        return "attempts_detected"
    return "unknown" if worker.status == "in_progress" else "no_attempts"


def build_process_result(
    index: int,
    outcome: ProcessOutcome,
    worker: WorkerResult | None,
    model: TrustedModel,
    reference: Reference | None,
    hypothesis_dir: Path,
) -> ProcessResult:
    """Combine the supervisor's outcome with whatever evidence the worker left.

    A worker stopped by the harness keeps its partial evidence (verified model, finished
    runs); one that exited without finishing is a failure even if it left progress.
    """
    reason, detail = outcome.abort_reason, outcome.detail
    if reason is not None:
        result = Outcome.ABORTED
    elif worker is None or worker.status == "in_progress":
        result, reason = Outcome.FAILED, AbortReason.WORKER_FAILED
        detail = (
            f"worker exited with code {outcome.exit_code} without writing a result"
            if worker is None
            else f"worker exited with code {outcome.exit_code} before finishing"
        )
    elif worker.status == "failed":
        result, detail = Outcome.FAILED, worker.detail
        if worker.network_attempts:
            reason = AbortReason.NETWORK_ACCESS_ATTEMPT
        else:
            reason = _FAILURE_REASONS.get(worker.error_kind or "", AbortReason.WORKER_FAILED)
    else:
        result = Outcome.COMPLETED
    runs = _finish_runs(worker, model, reference, hypothesis_dir) if worker else ()
    verified = worker.verified if worker else None
    return ProcessResult(
        index=index,
        outcome=result,
        abort_reason=reason,
        detail=detail,
        exit_code=outcome.exit_code,
        wall_seconds=measured(outcome.wall_seconds, "s", "worker process start to exit"),
        integrity_seconds=(
            measured(verified.verification_seconds, "s", "SHA-256 of config and weights")
            if verified
            else unavailable("s", "no verification result from the worker")
        ),
        model_load_seconds=_model_load_estimate(runs),
        runs=runs,
        system_memory=outcome.memory,
        network_attempts=worker.network_attempts if worker else (),
        worker_evidence=worker_evidence(worker),
        integrity=process_integrity(worker),
        network_verification=network_verification(worker),
        thermal=outcome.thermal,
    )


def _values(metrics: Sequence[Metric]) -> list[float]:
    return [m.value for m in metrics if m.status == "measured" and m.value is not None]


def summarize_model(processes: Sequence[ProcessResult]) -> tuple[Consistency, ModelSummary]:
    runs = [run for process in processes for run in process.runs]
    cold = [run for run in runs if run.kind == "cold"]
    warm = [run for run in runs if run.kind == "warm"]
    texts = {run.output.text_sha256 for run in runs}
    timings = {run.output.words_sha256 for run in runs}
    consistency = Consistency(
        runs_compared=len(runs),
        distinct_texts=len(texts),
        distinct_word_timings=len(timings),
        identical=(len(texts) == 1 and len(timings) == 1) if len(runs) > 1 else None,
    )
    scored = [run.accuracy for run in runs if run.accuracy is not None]
    summary = ModelSummary(
        cold_total_seconds=summarize(_values([r.timings.total for r in cold]), "s"),
        warm_total_seconds=summarize(_values([r.timings.total for r in warm]), "s"),
        cold_real_time_factor=summarize(_values([r.real_time_factor for r in cold]), "ratio"),
        warm_real_time_factor=summarize(_values([r.real_time_factor for r in warm]), "ratio"),
        warm_inference_seconds=summarize(_values([r.timings.inference for r in warm]), "s"),
        mlx_peak_bytes=summarize(_values([r.mlx_memory.peak for r in runs]), "bytes"),
        word_error_rate=summarize(_values([a.wer.rate for a in scored]), "ratio"),
        character_error_rate=summarize(_values([a.cer.rate for a in scored]), "ratio"),
    )
    return consistency, summary


def build_model_result(
    model: TrustedModel,
    processes: Sequence[ProcessResult],
    workers: Sequence[WorkerResult | None],
    *,
    skipped: Abort | None = None,
    stopped: Abort | None = None,
) -> ModelResult:
    """Summarize one model. ``stopped``: a resource check refused its next worker."""
    verified = next((w.verified for w in workers if w is not None and w.verified), None)
    first_problem = next((p for p in processes if p.outcome is not Outcome.COMPLETED), None)
    outcome: Outcome
    reason: AbortReason | None
    detail: str | None
    if skipped is not None:
        outcome, reason, detail = Outcome.SKIPPED, skipped[0], skipped[1]
    elif first_problem is not None:
        outcome, reason, detail = (
            first_problem.outcome,
            first_problem.abort_reason,
            first_problem.detail,
        )
    elif stopped is not None:
        outcome, reason, detail = Outcome.ABORTED, stopped[0], stopped[1]
    else:
        outcome, reason, detail = Outcome.COMPLETED, None, None
    consistency, summary = summarize_model(processes)
    return ModelResult(
        alias=model.alias,
        repo=model.repo,
        revision=model.revision,
        precision=model.precision,
        trust_provenance=model.provenance,
        integrity=model_integrity(processes),
        verified_files=verified.files if verified else (),
        storage_bytes=(
            measured(verified.storage_bytes, "bytes", "verified config and weights")
            if verified
            else unavailable("bytes", "model was not verified")
        ),
        outcome=outcome,
        abort_reason=reason,
        detail=detail,
        processes=tuple(processes),
        consistency=consistency,
        summary=summary,
        network_verification=model_network_verification(processes),
    )


def model_integrity(
    processes: Sequence[ProcessResult],
) -> Literal["verified", "failed", "not_checked", "unknown"]:
    """``failed`` beats ``verified`` beats ``unknown``; ``not_checked`` if nothing ran."""
    states = {process.integrity for process in processes}
    if "failed" in states:
        return "failed"
    if "verified" in states:
        return "verified"
    return "unknown" if "unknown" in states else "not_checked"


def model_network_verification(processes: Sequence[ProcessResult]) -> NetworkVerification:
    """``no_attempts`` only if every worker process verified it; ``unknown`` without any."""
    states = {process.network_verification for process in processes}
    if "attempts_detected" in states:
        return "attempts_detected"
    return "no_attempts" if states == {"no_attempts"} else "unknown"


# --- Orchestration --------------------------------------------------------------------------


def worker_environment() -> dict[str, str]:
    return {**os.environ, **OFFLINE_ENVIRONMENT}


def _read_worker_result(path: Path) -> WorkerResult | None:
    try:
        return WorkerResult.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@dataclass
class _State:
    abort: tuple[AbortReason, str] | None = None
    interrupted: bool = False


def run_model(
    model: TrustedModel,
    config: BenchmarkConfig,
    *,
    cache_dir: Path,
    timeout_seconds: float,
    probe: SystemProbe,
    command: WorkerCommand,
    reference: Reference | None,
    hypothesis_dir: Path,
    state: _State,
    session: SessionMonitor | None = None,
) -> ModelResult:
    processes: list[ProcessResult] = []
    workers: list[WorkerResult | None] = []
    for index in range(config.process_cold_runs):
        if index > 0:  # the first worker was checked just before this model started
            state.abort = resource_preflight(
                probe, config.limits, [config.output_dir, cache_dir], session
            )
            if state.abort is not None:
                return build_model_result(model, processes, workers, stopped=state.abort)
        with tempfile.TemporaryDirectory(prefix="audio-processor-benchmark-") as temporary:
            base = Path(temporary)
            (base / "work").mkdir()
            job = WorkerJob(
                audio_path=config.audio_path.absolute(),
                model=model,
                cache_dir=cache_dir,
                warm_runs=config.warm_runs,
                mlx_cache_limit_bytes=config.mlx_cache_limit_bytes,
                work_dir=base / "work",
                result_path=base / "result.json",
                backend_factory=config.backend_factory,
            )
            job_path = base / "job.json"
            job_path.write_text(job.model_dump_json(), encoding="utf-8")
            outcome = supervise(
                command(job_path),
                environment=worker_environment(),
                timeout_seconds=timeout_seconds,
                grace_seconds=config.termination_grace_seconds,
                probe=probe,
                limits=config.limits,
                log_path=base / "worker.log",
                session=session,
            )
            # Read even after an abort: the worker's progress is partial evidence.
            worker = _read_worker_result(job.result_path)
        process = build_process_result(index, outcome, worker, model, reference, hypothesis_dir)
        processes.append(process)
        workers.append(worker)
        if outcome.interrupted:
            state.interrupted = True
        if process.abort_reason in RESOURCE_ABORTS:
            state.abort = (process.abort_reason, process.detail or "")
        if process.outcome is not Outcome.COMPLETED:
            break
    return build_model_result(model, processes, workers)


def run_benchmark(
    config: BenchmarkConfig,
    *,
    probe: SystemProbe | None = None,
    command: WorkerCommand = worker_command,
    environment: EnvironmentInfo | None = None,
    runner: CommandRunner = run_command,
    registry: Sequence[TrustedModel] = TRUSTED_MODELS,
    provenance: SourceProvenance | None = None,
) -> tuple[BenchmarkReport, Path]:
    """Run the benchmark and write its report. Returns the report and its path.

    Raises:
        PreflightError, ReferenceTranscriptError, UntrustedModelError: Before any model runs.
        Audio errors from :func:`~audio_processor.preprocessing.probe_audio`.
    """
    probe = probe or MacSystemProbe(runner)
    location = check_output_location(config.output_dir, runner)
    config.output_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(config.output_dir):
        reference = load_reference(config.reference_path, config.reference_human_verified)
        models = [find_trusted_model(selector, registry) for selector in config.models]
        metadata = probe_audio(config.audio_path)
        # Recorded before any worker starts: the code the workers will import.
        source = provenance or collect_provenance(__version__, REPORT_SCHEMA_VERSION)
        benchmark_id = uuid.uuid4().hex
        created = datetime.now(UTC)
        cache_dir = (config.cache_dir or hub_cache_dir()).absolute()
        timeout = config.timeout_seconds or default_timeout(
            metadata.duration_seconds, 1 + config.warm_runs
        )
        hypothesis_dir = config.output_dir / "hypotheses" / benchmark_id
        paths = [config.output_dir, cache_dir]
        baseline = probe.memory_sample()
        session = SessionMonitor(
            baseline=baseline, limits=config.limits, thermal_before=probe.thermal_sample()
        )
        state = _State(
            abort=resource_preflight(probe, config.limits, paths, session, sample=baseline)
        )
        results: list[ModelResult] = []
        for model in models:
            try:
                if state.abort is None and not state.interrupted:
                    state.abort = resource_preflight(probe, config.limits, paths, session)
                if state.abort is None and not state.interrupted:
                    results.append(
                        run_model(
                            model,
                            config,
                            cache_dir=cache_dir,
                            timeout_seconds=timeout,
                            probe=probe,
                            command=command,
                            reference=reference,
                            hypothesis_dir=hypothesis_dir,
                            state=state,
                            session=session,
                        )
                    )
                    continue
            except KeyboardInterrupt:
                # Interrupted outside worker supervision (preflight or set-up): record the
                # model as interrupted and still write the report.
                state.interrupted = True
            reason = (
                (AbortReason.INTERRUPTED, "interrupted by the operator")
                if state.interrupted
                else (AbortReason.EARLIER_ABORT, state.abort[1] if state.abort else "")
            )
            results.append(build_model_result(model, [], [], skipped=reason))
        final: MemorySample | None = None
        thermal_after: ThermalSample | None = None
        try:
            final = probe.memory_sample()
            session.observe(final)
            thermal_after = probe.thermal_sample()
        except KeyboardInterrupt:  # still write the report; final values stay unavailable
            state.interrupted = True
        overall_reason: AbortReason | None = None
        overall_detail: str | None = None
        if state.interrupted:
            overall_reason, overall_detail = AbortReason.INTERRUPTED, "interrupted by the operator"
        elif state.abort is not None:
            overall_reason, overall_detail = state.abort
        if overall_reason is not None:
            overall = Outcome.ABORTED
        elif all(result.outcome is Outcome.COMPLETED for result in results):
            overall = Outcome.COMPLETED
        else:
            overall = Outcome.FAILED
        report = BenchmarkReport(
            benchmark_id=benchmark_id,
            created_at=created,
            harness_version=__version__,
            outcome=overall,
            abort_reason=overall_reason,
            detail=overall_detail,
            environment=environment or collect_environment(runner),
            configuration=BenchmarkConfiguration(
                decoding=TranscriptionOptions(),
                decoding_note=DECODING_NOTE,
                process_cold_runs=config.process_cold_runs,
                warm_runs_per_process=config.warm_runs,
                timeout_seconds=timeout,
                termination_grace_seconds=config.termination_grace_seconds,
                limits=config.limits,
                mlx_cache_limit_bytes=config.mlx_cache_limit_bytes,
                offline=True,
            ),
            audio=AudioInfo(
                name=config.audio_path.name,
                sha256=sha256_file(config.audio_path),
                size_bytes=config.audio_path.stat().st_size,
                format_name=metadata.format_name,
                codec_name=metadata.codec_name,
                sample_rate=metadata.sample_rate,
                channels=metadata.channels,
                duration=(
                    estimated(metadata.duration_seconds, "s", "FFprobe estimated from bit rate")
                    if metadata.duration_estimated
                    else measured(metadata.duration_seconds, "s", "FFprobe source duration")
                ),
            ),
            reference=(
                reference.info
                if reference
                else ReferenceInfo(
                    available=False,
                    name=None,
                    sha256=None,
                    declaration=None,
                    normalization=NORMALIZATION_VERSION,
                    words=None,
                    note=NO_REFERENCE_NOTE,
                )
            ),
            preflight_notes=(f"output location: {location}",),
            models=tuple(results),
            session=session.summary(final, thermal_after),
            provenance=source,
        )
        path = write_report(report, config.output_dir)
    return report, path


def write_report(report: BenchmarkReport, output_dir: Path) -> Path:
    stamp = report.created_at.strftime("%Y%m%dT%H%M%SZ")
    path = output_dir / f"benchmark-{stamp}-{report.benchmark_id[:8]}.json"
    content = report.model_dump_json(indent=2).encode("utf-8")

    def validate(data: bytes) -> None:
        BenchmarkReport.model_validate_json(data)

    write_new_file(path, content, validate=validate)
    return path
