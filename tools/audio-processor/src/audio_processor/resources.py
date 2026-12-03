"""Production memory and swap protection for batch processing.

The MLX cache limit bounds only MLX's retained buffer cache, not total memory, and the
production smoke test of Whisper Medium coincided with 1.35 GiB of system swap growth. Batch
processing therefore runs every model stage in a supervised child process and applies this
guard:

- **Preflight** before each stage: memory monitoring must work, cumulative session swap growth
  must be below its limit, and the output file system must have free space. A stage starts
  when kernel memory pressure is normal; at warning level it first waits a bounded time for
  pressure to recover and then starts anyway (the warning is recorded); it never starts at
  critical pressure.
- **Monitoring** while a stage runs (every second): the stage is stopped at critical kernel
  pressure, or when system-wide swap grows beyond the per-stage or per-session limit.
- Stopping is safe: the child's process group gets ``SIGTERM`` then ``SIGKILL``; it never
  publishes partial output, and its private staging directory is removed by the caller.

The memory probes are the benchmark harness's (:mod:`audio_processor.benchmark.system`), which
read ``sysctl`` on macOS. Swap is system-wide: other applications can cause growth, so a stop
means "the machine is under memory stress", not necessarily "this process used it".
"""

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, PositiveFloat

from audio_processor.benchmark.system import (
    GIB,
    MacSystemProbe,
    MemorySample,
    PressureLevel,
    SystemProbe,
    swap_growth,
)
from audio_processor.errors import ResourceLimitError

#: Stable reason codes, used in reports and exit summaries.
MEMORY_PRESSURE = "memory_pressure"
SWAP_GROWTH = "swap_growth"
DISK_SPACE = "disk_space"
MONITORING_UNAVAILABLE = "memory_monitoring_unavailable"
TIMEOUT = "timeout"
INTERRUPTED = "interrupted"


class ResourcePolicy(BaseModel):
    """Thresholds of the production resource guard."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Pressure level at which a new stage starts immediately (1 = normal).
    normal_start_pressure_level: PressureLevel = PressureLevel.NORMAL
    #: Highest pressure level at which a stage may start after waiting (2 = warning).
    max_start_pressure_level: PressureLevel = PressureLevel.WARNING
    #: Kernel pressure level that stops a running stage (4 = critical).
    abort_pressure_level: PressureLevel = PressureLevel.CRITICAL
    #: System-wide swap growth allowed while one stage runs.
    max_stage_swap_growth_bytes: NonNegativeInt = 2 * GIB
    #: System-wide swap growth allowed over the whole batch session.
    max_session_swap_growth_bytes: NonNegativeInt = 3 * GIB
    #: Free space required on the output file system before a stage starts.
    min_free_disk_bytes: NonNegativeInt = 2 * GIB
    #: How long preflight waits for memory pressure to return to normal.
    preflight_wait_seconds: NonNegativeFloat = 60.0
    sample_interval_seconds: PositiveFloat = 1.0
    #: Grace period between SIGTERM and SIGKILL when a stage is stopped.
    grace_seconds: PositiveFloat = 30.0


class ResourceSummary(BaseModel):
    """Observed system memory during a stage or session (no paths, no process data)."""

    model_config = ConfigDict(extra="forbid")

    start_pressure_level: int | None = None
    max_pressure_level: int | None = None
    min_free_percent: int | None = Field(default=None, ge=0, le=100)
    max_swap_growth_bytes: int | None = None


def _maximum(current: int | None, value: int | None) -> int | None:
    if value is None:
        return current
    return value if current is None else max(current, value)


def _minimum(current: int | None, value: int | None) -> int | None:
    if value is None:
        return current
    return value if current is None else min(current, value)


@dataclass
class ResourceGuard:
    """Preflight and monitoring for one batch session."""

    policy: ResourcePolicy = field(default_factory=ResourcePolicy)
    probe: SystemProbe = field(default_factory=MacSystemProbe)
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    session_baseline: MemorySample | None = None

    def start_session(self) -> MemorySample:
        """Record the session baseline. Fails if memory cannot be monitored."""
        sample = self.probe.memory_sample()
        if not sample.available:
            raise ResourceLimitError(
                "System memory pressure and swap cannot be read (sysctl), so processing "
                "cannot be protected. Batch processing requires macOS.",
                reason=MONITORING_UNAVAILABLE,
            )
        self.session_baseline = sample
        return sample

    def preflight(self, output_dir: Path) -> MemorySample:
        """Check that a new stage may start; wait a bounded time for pressure to recover.

        Raises:
            ResourceLimitError: Monitoring unavailable, low disk, elevated pressure that did
                not recover, or session swap growth beyond its limit.
        """
        baseline = self.session_baseline or self.start_session()
        free = self.probe.free_disk_bytes(output_dir)
        if free < self.policy.min_free_disk_bytes:
            raise ResourceLimitError(
                f"Only {free / GIB:.1f} GiB free on the output file system; at least "
                f"{self.policy.min_free_disk_bytes / GIB:.1f} GiB is required.",
                reason=DISK_SPACE,
            )
        deadline = self.clock() + self.policy.preflight_wait_seconds
        while True:
            sample = self.probe.memory_sample()
            if not sample.available or sample.pressure_level is None:
                raise ResourceLimitError(
                    "System memory pressure and swap cannot be read.",
                    reason=MONITORING_UNAVAILABLE,
                )
            reason = self._session_swap_reason(sample, baseline)
            if reason is not None:
                raise ResourceLimitError(reason, reason=SWAP_GROWTH)
            if sample.pressure_level <= self.policy.normal_start_pressure_level:
                return sample
            if self.clock() >= deadline:
                if sample.pressure_level <= self.policy.max_start_pressure_level:
                    return sample
                raise ResourceLimitError(
                    f"Kernel memory pressure is level {sample.pressure_level} (critical) and "
                    f"did not recover within {self.policy.preflight_wait_seconds:.0f} s. Close "
                    "memory-heavy applications and run the batch again; completed files are "
                    "skipped.",
                    reason=MEMORY_PRESSURE,
                )
            self.sleep(self.policy.sample_interval_seconds)

    def abort_reason(
        self, sample: MemorySample, stage_baseline: MemorySample
    ) -> tuple[str, str] | None:
        """``(reason, detail)`` if a running stage must be stopped, otherwise ``None``."""
        level = sample.pressure_level
        if level is not None and level >= self.policy.abort_pressure_level:
            return MEMORY_PRESSURE, f"kernel memory pressure reached level {level} (critical)"
        growth = swap_growth(sample, stage_baseline)
        if growth is not None and growth > self.policy.max_stage_swap_growth_bytes:
            return SWAP_GROWTH, (
                f"system-wide swap grew by {growth / GIB:.2f} GiB during this stage (limit "
                f"{self.policy.max_stage_swap_growth_bytes / GIB:.2f} GiB)"
            )
        if self.session_baseline is not None:
            detail = self._session_swap_reason(sample, self.session_baseline)
            if detail is not None:
                return SWAP_GROWTH, detail
        return None

    def _session_swap_reason(self, sample: MemorySample, baseline: MemorySample) -> str | None:
        growth = swap_growth(sample, baseline)
        if growth is not None and growth > self.policy.max_session_swap_growth_bytes:
            return (
                f"system-wide swap grew by {growth / GIB:.2f} GiB during this batch (limit "
                f"{self.policy.max_session_swap_growth_bytes / GIB:.2f} GiB). Let the system "
                "settle or restart, then run the batch again; completed files are skipped."
            )
        return None


@dataclass
class StageOutcome:
    """Result of one supervised child process."""

    exit_code: int | None
    abort_reason: str | None
    detail: str | None
    wall_seconds: float
    resources: ResourceSummary


def _signal_group(pid: int, signal_number: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal_number)


def terminate(process: "subprocess.Popen[bytes]", grace_seconds: float) -> None:
    """Stop a child and its descendants: SIGTERM to the group, then SIGKILL after the grace."""
    _signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        _signal_group(process.pid, signal.SIGKILL)
        process.wait()
    _signal_group(process.pid, signal.SIGKILL)  # descendants that outlived the child


def supervise(
    command: Sequence[str],
    *,
    guard: ResourceGuard,
    stage_baseline: MemorySample,
    environment: dict[str, str],
    timeout_seconds: float,
    log_path: Path,
) -> StageOutcome:
    """Run one stage in its own process group, sampling memory until it exits or is stopped.

    ``KeyboardInterrupt`` stops the child and is re-raised after it has exited.
    """
    summary = ResourceSummary(
        start_pressure_level=stage_baseline.pressure_level,
        max_pressure_level=stage_baseline.pressure_level,
        min_free_percent=stage_baseline.free_percent,
        max_swap_growth_bytes=0,
    )
    started = guard.clock()
    with log_path.open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            list(command),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    abort: tuple[str, str] | None = None
    try:
        while process.poll() is None:
            sample = guard.probe.memory_sample()
            summary.max_pressure_level = _maximum(summary.max_pressure_level, sample.pressure_level)
            summary.min_free_percent = _minimum(summary.min_free_percent, sample.free_percent)
            summary.max_swap_growth_bytes = _maximum(
                summary.max_swap_growth_bytes, swap_growth(sample, stage_baseline)
            )
            abort = guard.abort_reason(sample, stage_baseline)
            if abort is None and guard.clock() - started > timeout_seconds:
                abort = (TIMEOUT, f"stage exceeded its {timeout_seconds:.0f} s timeout")
            if abort is not None:
                terminate(process, guard.policy.grace_seconds)
                break
            guard.sleep(guard.policy.sample_interval_seconds)
    except KeyboardInterrupt:
        terminate(process, guard.policy.grace_seconds)
        raise
    return StageOutcome(
        exit_code=process.returncode,
        abort_reason=abort[0] if abort else None,
        detail=abort[1] if abort else None,
        wall_seconds=guard.clock() - started,
        resources=summary,
    )
