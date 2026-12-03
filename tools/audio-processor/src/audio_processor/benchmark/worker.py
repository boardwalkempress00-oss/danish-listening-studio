"""Benchmark worker: one isolated, offline process per process-cold measurement.

``python -m audio_processor.benchmark.worker <job.json>`` (started by the runner only):

1. Enforces offline operation: Hugging Face offline variables are set and Python-level
   IPv4/IPv6 connections and DNS lookups are blocked and recorded. Any attempt fails the
   job. Native code that bypasses Python's ``socket`` module is not covered.
2. Verifies the pinned model's files by content hash (:mod:`.integrity`) in the same process
   that loads them, then passes the verified snapshot directory to the production
   :class:`~audio_processor.mlx_backend.MlxWhisperBackend` as a local model path, so no
   repository resolution or download code runs.
3. Runs the production :func:`~audio_processor.transcription.transcribe_audio` once
   (process-cold: includes model loading) and then ``warm_runs`` times (model cached by MLX
   Whisper for the life of the process), measuring each phase.
4. Writes a :class:`WorkerResult` JSON file for the runner: an ``in_progress`` snapshot
   right after verification and after each finished run (outside the timed region), then
   the final result. Each write is atomic, so a worker stopped by the runner leaves partial
   evidence: the verified model and the runs it finished. Network attempts in a snapshot
   cover only the time before it was written.

An MLX buffer-cache limit is applied only when the job asks for it, inside this process. The
production backend is created with ``mlx_cache_limit_mib=None`` here, so its default limit
never changes benchmark measurements.
"""

import hashlib
import importlib
import json
import os
import resource
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, NonNegativeInt

from audio_processor.benchmark import ModelIntegrityError
from audio_processor.benchmark.integrity import (
    TrustedModel,
    VerifiedModel,
    snapshot_dir,
    verify_model,
)
from audio_processor.benchmark.metrics import Metric, measured, unavailable
from audio_processor.benchmark.report import (
    MlxMemory,
    RunOutput,
    RunResult,
    RunTimings,
    TimestampStats,
)
from audio_processor.errors import AudioProcessingError, ModelNotAvailableError
from audio_processor.transcript import BackendTranscription, TranscriptionOptions
from audio_processor.transcription import (
    TranscriptionBackend,
    TranscriptionResult,
    transcribe_audio,
)

DEFAULT_BACKEND_FACTORY = "audio_processor.benchmark.worker:mlx_backend_factory"
OFFLINE_ENVIRONMENT = {
    "HF_HUB_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
}
EXIT_FAILED = 1
NO_ACCURACY = "accuracy is computed by the runner"
STRUCTURAL_ONLY = (
    "No verified timing reference: only structural timestamp validity is reported, "
    "not alignment accuracy against the speech."
)
RSS_NOTE = (
    "Process lifetime peak up to the end of this run (cannot be reset between runs); "
    "excludes FFmpeg child processes and most MLX Metal buffers."
)

Clock = Callable[[], float]
ErrorKind = Literal["model_not_available", "integrity", "processing", "unexpected"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WorkerJob(_Frozen):
    audio_path: Path
    model: TrustedModel
    cache_dir: Path
    warm_runs: NonNegativeInt
    mlx_cache_limit_bytes: NonNegativeInt | None = None
    work_dir: Path
    result_path: Path
    backend_factory: str = DEFAULT_BACKEND_FACTORY


class WorkerRun(_Frozen):
    run: RunResult
    text: str


class WorkerResult(_Frozen):
    status: Literal["completed", "failed", "in_progress"]
    error_kind: ErrorKind | None = None
    detail: str | None = None
    verified: VerifiedModel | None = None
    mlx_cache_limit_applied: bool = False
    runs: tuple[WorkerRun, ...] = ()
    network_attempts: tuple[str, ...] = ()


# --- Offline enforcement ------------------------------------------------------------------


class NetworkGuard:
    """Blocks and records Python-level internet connections and DNS lookups."""

    _families = (socket.AF_INET, socket.AF_INET6)

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._saved: dict[str, tuple[Any, str, Any]] = {}

    def install(self) -> None:
        guard = self

        def connect_guard(name: str, original: Any) -> Any:
            def guarded(sock: socket.socket, *args: Any, **kwargs: Any) -> Any:
                if sock.family in guard._families:
                    guard._block(f"socket.{name}")
                return original(sock, *args, **kwargs)  # local (AF_UNIX) sockets are allowed

            return guarded

        def function_guard(name: str) -> Any:
            def guarded(*args: Any, **kwargs: Any) -> Any:
                guard._block(f"socket.{name}")

            return guarded

        for name in ("connect", "connect_ex"):
            original = getattr(socket.socket, name)
            self._saved[name] = (socket.socket, name, original)
            setattr(socket.socket, name, connect_guard(name, original))
        for name in ("create_connection", "getaddrinfo"):
            self._saved[name] = (socket, name, getattr(socket, name))
            setattr(socket, name, function_guard(name))

    def uninstall(self) -> None:
        for owner, name, original in self._saved.values():
            setattr(owner, name, original)
        self._saved.clear()

    def _block(self, what: str) -> None:
        self.attempts.append(what)
        raise OSError(f"Network access is blocked during benchmarks ({what}).")


def enforce_offline(environ: MutableMapping[str, str] | None = None) -> NetworkGuard:
    """Set offline variables and install a :class:`NetworkGuard` for this process."""
    (os.environ if environ is None else environ).update(OFFLINE_ENVIRONMENT)
    guard = NetworkGuard()
    guard.install()
    return guard


# --- Backends and memory --------------------------------------------------------------------


class MemoryReader(Protocol):
    def reset_peak(self) -> None: ...

    def snapshot(self) -> tuple[int, int, int]:
        """Active, peak and cached bytes."""
        ...

    def set_cache_limit(self, limit_bytes: int) -> None: ...


class MlxMemoryReader:
    """Reads the MLX Metal allocator through ``mlx.core``."""

    def __init__(self, core: ModuleType) -> None:
        self._core = core

    def reset_peak(self) -> None:
        self._core.reset_peak_memory()

    def snapshot(self) -> tuple[int, int, int]:
        core = self._core
        return (
            int(core.get_active_memory()),
            int(core.get_peak_memory()),
            int(core.get_cache_memory()),
        )

    def set_cache_limit(self, limit_bytes: int) -> None:
        self._core.set_cache_limit(limit_bytes)


@dataclass(frozen=True, slots=True)
class BackendBundle:
    backend: TranscriptionBackend
    memory: MemoryReader | None


BackendFactory = Callable[[Path], BackendBundle]


def mlx_backend_factory(model_dir: Path) -> BackendBundle:
    """The production MLX backend on a verified local model directory."""
    from audio_processor.mlx_backend import MlxWhisperBackend

    # The worker verified the files itself and controls the MLX cache limit (only when the
    # job asks for it), so the backend must leave the MLX setting unchanged.
    backend = MlxWhisperBackend(model_path=model_dir, mlx_cache_limit_mib=None)
    backend.prepare()  # imports mlx_whisper, so mlx.core is importable afterwards
    return BackendBundle(backend, MlxMemoryReader(importlib.import_module("mlx.core")))


def load_factory(reference: str) -> BackendFactory:
    module_name, _, attribute = reference.partition(":")
    factory = getattr(importlib.import_module(module_name), attribute, None)
    if not callable(factory):
        raise TypeError(f"Backend factory '{reference}' is not callable.")
    return factory  # type: ignore[no-any-return]  # validated as callable above


class TimedBackend:
    """Delegating backend that records when each phase starts and ends."""

    def __init__(self, inner: TranscriptionBackend, clock: Clock) -> None:
        self._inner = inner
        self._clock = clock
        self.prepare_seconds = 0.0
        self.prepared_at: float | None = None
        self.inference_started: float | None = None
        self.inference_ended: float | None = None

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def prepare(self) -> None:
        started = self._clock()
        self._inner.prepare()
        self.prepared_at = self._clock()
        self.prepare_seconds = self.prepared_at - started

    def transcribe(self, audio_path: Path, options: TranscriptionOptions) -> BackendTranscription:
        self.inference_started = self._clock()
        try:
            return self._inner.transcribe(audio_path, options)
        finally:
            self.inference_ended = self._clock()


# --- Measurement ----------------------------------------------------------------------------


def peak_rss_bytes(platform_name: str = sys.platform) -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak) if platform_name == "darwin" else int(peak) * 1024  # Linux reports KiB


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def words_fingerprint(result: TranscriptionResult) -> str:
    words = [[word.text, word.start, word.end] for word in result.words]
    return sha256_text(json.dumps(words, ensure_ascii=False, separators=(",", ":")))


def timestamp_stats(result: TranscriptionResult) -> TimestampStats:
    analysis = result.timestamps
    raw, normalized = analysis.raw_report, analysis.normalized_report
    return TimestampStats(
        raw_status=raw.status.value,
        normalized_status=normalized.status.value,
        raw_errors=len(raw.errors),
        raw_warnings=len(raw.warnings),
        normalized_errors=len(normalized.errors),
        normalized_warnings=len(normalized.warnings),
        issue_counts=dict(sorted(Counter(issue.code.value for issue in raw.issues).items())),
        actions_applied=sum(action.applied for action in analysis.actions),
        actions_declined=sum(not action.applied for action in analysis.actions),
        segments=len(result.segments),
        words=len(result.words),
        alignment_accuracy=unavailable("seconds", STRUCTURAL_ONLY),
    )


def _mlx_memory(memory: MemoryReader | None) -> MlxMemory:
    if memory is None:
        missing = unavailable("bytes", "the backend does not use MLX")
        return MlxMemory(active=missing, peak=missing, cache=missing)
    active, peak, cache = memory.snapshot()
    return MlxMemory(
        active=measured(active, "bytes", "after the run"),
        peak=measured(peak, "bytes", "MLX peak since reset before this run"),
        cache=measured(cache, "bytes", "freed buffers MLX keeps for reuse, after the run"),
    )


def _seconds(start: float | None, end: float | None, note: str | None = None) -> Metric:
    if start is None or end is None:
        return unavailable("s", "phase did not run")
    return measured(end - start, "s", note)


def run_job(
    job: WorkerJob,
    bundle: BackendBundle,
    clock: Clock = time.perf_counter,
    on_run: Callable[[list["WorkerRun"]], None] | None = None,
) -> list[WorkerRun]:
    """Run one process-cold and ``job.warm_runs`` warm transcriptions.

    ``on_run`` receives the runs finished so far after each run, outside the timed region.
    """
    runs: list[WorkerRun] = []
    for index in range(1 + job.warm_runs):
        timed = TimedBackend(bundle.backend, clock)
        if bundle.memory is not None:
            bundle.memory.reset_peak()
        started = clock()
        result = transcribe_audio(job.audio_path, timed, work_dir=job.work_dir)
        ended = clock()
        total = ended - started
        timings = RunTimings(
            total=measured(total, "s"),
            prepare=measured(timed.prepare_seconds, "s", "backend prepare(); no model loading"),
            preprocessing=_seconds(
                timed.prepared_at,
                timed.inference_started,
                "FFmpeg conversion to 16 kHz mono WAV, including temporary-directory set-up",
            ),
            inference=_seconds(
                timed.inference_started,
                timed.inference_ended,
                "includes model loading in the cold run" if index == 0 else None,
            ),
            postprocessing=_seconds(
                timed.inference_ended,
                ended,
                "temporary-file removal and timestamp validation/normalization",
            ),
        )
        output = RunOutput(
            language=result.language,
            text_sha256=sha256_text(result.text),
            words_sha256=words_fingerprint(result),
            segment_count=len(result.segments),
            word_count=len(result.words),
            hypothesis_file=None,
        )
        run = RunResult(
            kind="cold" if index == 0 else "warm",
            index=index,
            timings=timings,
            real_time_factor=measured(
                total / result.audio_duration_seconds,
                "ratio",
                "total wall time / processed audio duration",
            ),
            process_peak_rss=measured(peak_rss_bytes(), "bytes", RSS_NOTE),
            mlx_memory=_mlx_memory(bundle.memory),
            timestamps=timestamp_stats(result),
            output=output,
            accuracy=None,
            accuracy_note=NO_ACCURACY,
        )
        runs.append(WorkerRun(run=run, text=result.text))
        if on_run is not None:
            on_run(list(runs))
    return runs


# --- Entry point ----------------------------------------------------------------------------


Progress = Callable[[WorkerResult], None]


def execute(job: WorkerJob, guard: NetworkGuard, progress: Progress | None = None) -> WorkerResult:
    """Verify the model, run the job and capture failures as a result.

    ``progress`` receives ``in_progress`` snapshots (see the module documentation).
    """

    def failed(kind: ErrorKind, detail: str, verified: VerifiedModel | None = None) -> WorkerResult:
        return WorkerResult(
            status="failed",
            error_kind=kind,
            detail=detail,
            verified=verified,
            network_attempts=tuple(guard.attempts),
        )

    model_dir = snapshot_dir(job.cache_dir, job.model)
    try:
        verified = verify_model(model_dir, job.model)
    except ModelIntegrityError as error:
        return failed("integrity", str(error))
    except ModelNotAvailableError as error:
        return failed("model_not_available", str(error))
    cache_limited = False

    def snapshot(runs: list[WorkerRun]) -> None:
        if progress is not None:
            progress(
                WorkerResult(
                    status="in_progress",
                    verified=verified,
                    mlx_cache_limit_applied=cache_limited,
                    runs=tuple(runs),
                    network_attempts=tuple(guard.attempts),
                )
            )

    try:
        snapshot([])
        bundle = load_factory(job.backend_factory)(model_dir)
        if job.mlx_cache_limit_bytes is not None and bundle.memory is not None:
            bundle.memory.set_cache_limit(job.mlx_cache_limit_bytes)
            cache_limited = True
        runs = run_job(job, bundle, on_run=snapshot)
    except AudioProcessingError as error:  # messages name files only, never full paths
        return failed("processing", f"{type(error).__name__}: {error}", verified)
    except Exception as error:  # reported by type only: details may hold paths
        return failed("unexpected", f"{type(error).__name__} (see worker stderr)", verified)
    if guard.attempts:
        return failed("unexpected", "network access was attempted", verified)
    return WorkerResult(
        status="completed",
        verified=verified,
        mlx_cache_limit_applied=cache_limited,
        runs=tuple(runs),
        network_attempts=(),
    )


def write_result(result: WorkerResult, path: Path) -> None:
    temporary = path.with_name(f".{path.name}.partial")
    temporary.write_text(result.model_dump_json(), encoding="utf-8")
    os.replace(temporary, path)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("usage: python -m audio_processor.benchmark.worker <job.json>", file=sys.stderr)
        return 2
    guard = enforce_offline()
    try:
        job = WorkerJob.model_validate_json(Path(arguments[0]).read_text(encoding="utf-8"))
        result = execute(job, guard, lambda snapshot: write_result(snapshot, job.result_path))
        write_result(result, job.result_path)
    finally:
        guard.uninstall()
    return 0 if result.status == "completed" else EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover - exercised through a subprocess
    raise SystemExit(main())
