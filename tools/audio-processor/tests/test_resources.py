"""Production resource protection: preflight, monitoring and safe termination."""

import sys
from collections.abc import Iterable
from pathlib import Path

import pytest

from audio_processor.benchmark.system import GIB, MemorySample, ThermalSample
from audio_processor.errors import ResourceLimitError
from audio_processor.resources import (
    DISK_SPACE,
    MEMORY_PRESSURE,
    MONITORING_UNAVAILABLE,
    SWAP_GROWTH,
    TIMEOUT,
    ResourceGuard,
    ResourcePolicy,
    supervise,
)


def sample(pressure: int | None = 1, swap: int | None = 0, free: int | None = 60) -> MemorySample:
    return MemorySample(pressure_level=pressure, free_percent=free, swap_used_bytes=swap)


class ScriptedProbe:
    """Returns the scripted samples in order, then repeats the last one."""

    def __init__(self, samples: Iterable[MemorySample], free_disk: int = 100 * GIB) -> None:
        self.samples = list(samples)
        self.free_disk = free_disk
        self.reads = 0

    def memory_sample(self) -> MemorySample:
        self.reads += 1
        return self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]

    def free_disk_bytes(self, path: Path) -> int:
        return self.free_disk

    def thermal_state(self) -> int | None:
        return None

    def thermal_sample(self) -> ThermalSample:  # pragma: no cover - not used by the guard
        return ThermalSample(None, None, None)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def guard(probe: ScriptedProbe, clock: FakeClock | None = None, **policy: object) -> ResourceGuard:
    """A guard on a fake clock, or on real time when no clock is given."""
    if clock is None:
        return ResourceGuard(policy=ResourcePolicy(**policy), probe=probe)  # type: ignore[arg-type]
    return ResourceGuard(
        policy=ResourcePolicy(**policy),  # type: ignore[arg-type]
        probe=probe,
        clock=clock,
        sleep=clock.sleep,
    )


# --- Preflight ---------------------------------------------------------------------------------


def test_session_requires_memory_monitoring(tmp_path: Path) -> None:
    with pytest.raises(ResourceLimitError, match="cannot be read") as info:
        guard(ScriptedProbe([sample(pressure=None, swap=None)])).start_session()

    assert info.value.reason == MONITORING_UNAVAILABLE


def test_normal_pressure_starts_immediately(tmp_path: Path) -> None:
    probe = ScriptedProbe([sample()])
    resource_guard = guard(probe)

    assert resource_guard.preflight(tmp_path).pressure_level == 1
    assert resource_guard.session_baseline == sample()  # the session starts on first use


def test_low_disk_space_refuses_to_start(tmp_path: Path) -> None:
    probe = ScriptedProbe([sample()], free_disk=GIB)

    with pytest.raises(ResourceLimitError, match="GiB free") as info:
        guard(probe).preflight(tmp_path)

    assert info.value.reason == DISK_SPACE


def test_warning_pressure_waits_for_recovery(tmp_path: Path) -> None:
    clock = FakeClock()
    probe = ScriptedProbe([sample(), sample(pressure=2), sample(pressure=2), sample()])
    resource_guard = guard(probe, clock)
    resource_guard.start_session()

    assert resource_guard.preflight(tmp_path).pressure_level == 1
    assert clock.now == 2.0


def test_persistent_warning_starts_after_the_bounded_wait(tmp_path: Path) -> None:
    clock = FakeClock()
    resource_guard = guard(ScriptedProbe([sample(pressure=2)]), clock, preflight_wait_seconds=5)

    assert resource_guard.preflight(tmp_path).pressure_level == 2
    assert clock.now == 5.0


def test_critical_pressure_never_starts(tmp_path: Path) -> None:
    probe = ScriptedProbe([sample(), sample(pressure=4)])
    resource_guard = guard(probe, FakeClock(), preflight_wait_seconds=3)
    resource_guard.start_session()

    with pytest.raises(ResourceLimitError, match="critical") as info:
        resource_guard.preflight(tmp_path)

    assert info.value.reason == MEMORY_PRESSURE


def test_unreadable_memory_during_preflight_fails(tmp_path: Path) -> None:
    resource_guard = guard(ScriptedProbe([sample(), sample(pressure=None)]))
    resource_guard.start_session()

    with pytest.raises(ResourceLimitError) as info:
        resource_guard.preflight(tmp_path)

    assert info.value.reason == MONITORING_UNAVAILABLE


def test_session_swap_growth_stops_new_stages(tmp_path: Path) -> None:
    resource_guard = guard(ScriptedProbe([sample(swap=0), sample(swap=4 * GIB)]))
    resource_guard.start_session()

    with pytest.raises(ResourceLimitError, match="during this batch") as info:
        resource_guard.preflight(tmp_path)

    assert info.value.reason == SWAP_GROWTH


# --- Running stages -----------------------------------------------------------------------------


def test_abort_reasons() -> None:
    resource_guard = guard(ScriptedProbe([sample()]))
    resource_guard.start_session()
    baseline = sample(swap=GIB)

    assert resource_guard.abort_reason(sample(pressure=2, swap=GIB), baseline) is None
    assert resource_guard.abort_reason(sample(pressure=4), baseline)[0] == MEMORY_PRESSURE  # type: ignore[index]
    reason, detail = resource_guard.abort_reason(sample(swap=3 * GIB + 1), baseline)  # type: ignore[misc]
    assert (reason, "during this stage" in detail) == (SWAP_GROWTH, True)
    reason, detail = resource_guard.abort_reason(  # type: ignore[misc]
        sample(swap=int(3.5 * GIB)), sample(swap=2 * GIB)
    )
    assert (reason, "during this batch" in detail) == (SWAP_GROWTH, True)
    assert resource_guard.abort_reason(sample(swap=None), baseline) is None


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.mark.subprocess
def test_completed_stage_reports_observed_resources(tmp_path: Path) -> None:
    probe = ScriptedProbe([sample(), sample(pressure=2, swap=GIB // 2, free=40), sample()])
    resource_guard = guard(probe, sample_interval_seconds=0.05)

    outcome = supervise(
        _python("import time; time.sleep(0.3); print('done')"),
        guard=resource_guard,
        stage_baseline=sample(),
        environment={},
        timeout_seconds=60,
        log_path=tmp_path / "stage.log",
    )

    assert (outcome.exit_code, outcome.abort_reason) == (0, None)
    assert outcome.resources.max_pressure_level == 2
    assert outcome.resources.min_free_percent == 40
    assert outcome.resources.max_swap_growth_bytes == GIB // 2
    assert (tmp_path / "stage.log").read_text().strip() == "done"


@pytest.mark.subprocess
def test_swap_growth_stops_the_stage_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-finished"
    probe = ScriptedProbe([sample(swap=3 * GIB)])
    resource_guard = guard(probe, sample_interval_seconds=0.05, grace_seconds=5)

    outcome = supervise(
        _python(f"import time, pathlib; time.sleep(30); pathlib.Path({str(marker)!r}).touch()"),
        guard=resource_guard,
        stage_baseline=sample(swap=0),
        environment={},
        timeout_seconds=60,
        log_path=tmp_path / "stage.log",
    )

    assert outcome.abort_reason == SWAP_GROWTH
    assert outcome.exit_code is not None
    assert outcome.exit_code < 0  # terminated by a signal
    assert not marker.exists()


@pytest.mark.subprocess
def test_timeout_stops_the_stage(tmp_path: Path) -> None:
    clock = FakeClock()
    resource_guard = guard(ScriptedProbe([sample()]), clock, grace_seconds=5)

    outcome = supervise(
        _python("import time; time.sleep(30)"),
        guard=resource_guard,
        stage_baseline=sample(),
        environment={},
        timeout_seconds=3,
        log_path=tmp_path / "stage.log",
    )

    assert outcome.abort_reason == TIMEOUT
    assert "3 s timeout" in (outcome.detail or "")


@pytest.mark.subprocess
def test_stage_ignoring_sigterm_is_killed(tmp_path: Path) -> None:
    code = (
        "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(30)"
    )
    log = tmp_path / "stage.log"

    class ReadyProbe(ScriptedProbe):
        def memory_sample(self) -> MemorySample:
            ready = log.exists() and "ready" in log.read_text()
            return sample(pressure=4 if ready else 1)

    resource_guard = guard(ReadyProbe([sample()]), sample_interval_seconds=0.05, grace_seconds=0.5)
    outcome = supervise(
        _python(code),
        guard=resource_guard,
        stage_baseline=sample(),
        environment={},
        timeout_seconds=60,
        log_path=log,
    )

    assert outcome.abort_reason == MEMORY_PRESSURE
    assert outcome.exit_code == -9  # SIGKILL after the grace period


@pytest.mark.subprocess
def test_interrupt_terminates_the_stage_and_propagates(tmp_path: Path) -> None:
    class InterruptingProbe(ScriptedProbe):
        def memory_sample(self) -> MemorySample:
            raise KeyboardInterrupt

    resource_guard = guard(InterruptingProbe([sample()]), grace_seconds=5)

    with pytest.raises(KeyboardInterrupt):
        supervise(
            _python("import time; time.sleep(30)"),
            guard=resource_guard,
            stage_baseline=sample(),
            environment={},
            timeout_seconds=60,
            log_path=tmp_path / "stage.log",
        )


@pytest.mark.subprocess
def test_unreadable_samples_during_a_stage_are_tolerated(tmp_path: Path) -> None:
    probe = ScriptedProbe([sample(pressure=None, swap=None, free=None)])
    resource_guard = guard(probe, sample_interval_seconds=0.05)

    outcome = supervise(
        _python("import time; time.sleep(0.2)"),
        guard=resource_guard,
        stage_baseline=sample(),
        environment={},
        timeout_seconds=60,
        log_path=tmp_path / "stage.log",
    )

    assert outcome.abort_reason is None
    assert (outcome.resources.max_pressure_level, outcome.resources.min_free_percent) == (1, 60)
    assert outcome.resources.max_swap_growth_bytes == 0
