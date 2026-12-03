"""Benchmark orchestration: preflight, supervision, termination and structured reports.

End-to-end tests run real worker subprocesses against synthetic, hash-verified snapshots and a
fake backend (``tests.benchmark_support``); no model weights, network or real speech involved.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from audio_processor.benchmark import PreflightError, ReferenceTranscriptError, UntrustedModelError
from audio_processor.benchmark import runner as runner_module
from audio_processor.benchmark.integrity import TrustedModel, snapshot_dir, verify_model
from audio_processor.benchmark.metrics import Metric
from audio_processor.benchmark.provenance import collect_provenance
from audio_processor.benchmark.report import AbortReason, BenchmarkReport, Outcome, ProcessResult
from audio_processor.benchmark.runner import (
    LOCK_NAME,
    MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES,
    BenchmarkConfig,
    MemoryTracker,
    ProcessOutcome,
    build_process_result,
    check_output_location,
    default_timeout,
    exclusive_lock,
    load_reference,
    resource_preflight,
    run_benchmark,
    supervise,
    worker_command,
)
from audio_processor.benchmark.system import (
    GIB,
    MemorySample,
    PressureLevel,
    ResourceLimits,
    collect_environment,
    run_command,
)
from audio_processor.benchmark.worker import WorkerResult
from tests.benchmark_support import (
    FAKE_TRANSCRIPTION,
    PROJECT_ROOT,
    FakeProbe,
    make_snapshot,
)
from tests.conftest import AudioFactory

FAST = ResourceLimits(sample_interval_seconds=0.02)
NORMAL = MemorySample(pressure_level=1, free_percent=50, swap_used_bytes=GIB)
UNREADABLE = MemorySample(None, None, None)
CRITICAL = MemorySample(PressureLevel.CRITICAL, 5, GIB)
REPOSITORY_ROOT = PROJECT_ROOT.parents[1]


def python(code: str, *arguments: str) -> list[str]:
    return [sys.executable, "-c", code, *arguments]


# --- Configuration and preflight ------------------------------------------------------------


def test_default_timeout_scales_with_duration_and_runs() -> None:
    assert default_timeout(60.0, 4) == 600.0  # floor of ten minutes
    assert default_timeout(600.0, 4) == 2700.0  # one real-time pass per run plus five minutes


def test_worker_command_uses_the_current_interpreter(tmp_path: Path) -> None:
    command = worker_command(tmp_path / "job.json")

    assert command[:3] == [sys.executable, "-m", "audio_processor.benchmark.worker"]


@pytest.mark.subprocess
@pytest.mark.security
def test_repository_benchmark_directory_is_ignored_but_others_are_refused() -> None:
    assert check_output_location(REPOSITORY_ROOT / "data" / "benchmarks") == "ignored by Git"
    assert check_output_location(REPOSITORY_ROOT / "data" / "benchmarks" / "new") == (
        "ignored by Git"
    )
    for unsafe in (PROJECT_ROOT / "data" / "benchmarks", REPOSITORY_ROOT / "docs" / "results"):
        with pytest.raises(PreflightError, match="not ignored by Git"):
            check_output_location(unsafe)


@pytest.mark.subprocess
def test_output_outside_any_repository_is_allowed(tmp_path: Path) -> None:
    assert check_output_location(tmp_path / "results") == "outside any Git work tree"


@pytest.mark.security
def test_output_check_fails_closed_without_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)

    with pytest.raises(PreflightError, match="Git is not available"):
        check_output_location(tmp_path)


def test_only_one_benchmark_holds_the_lock(tmp_path: Path) -> None:
    with (
        exclusive_lock(tmp_path),
        pytest.raises(PreflightError, match="already running"),
        exclusive_lock(tmp_path),
    ):
        pass  # pragma: no cover - never entered
    with exclusive_lock(tmp_path):  # released afterwards
        assert (tmp_path / LOCK_NAME).exists()


def test_reference_is_optional() -> None:
    assert load_reference(None, human_verified=False) is None


def test_reference_requires_a_human_verification_declaration(tmp_path: Path) -> None:
    path = tmp_path / "reference.txt"
    path.write_text("Hej med dig.", encoding="utf-8")

    with pytest.raises(ReferenceTranscriptError, match="human-verified"):
        load_reference(path, human_verified=False)


def test_valid_reference_is_described_without_its_text(tmp_path: Path) -> None:
    path = tmp_path / "reference.txt"
    path.write_text("Rødgrød med fløde, tak!", encoding="utf-8")

    reference = load_reference(path, human_verified=True)

    assert reference is not None
    assert reference.text == "Rødgrød med fløde, tak!"
    assert reference.info.words == 4
    assert reference.info.normalization == "da-v1"
    assert reference.info.declaration == "declared human-verified by the operator"
    assert "Rødgrød" not in reference.info.model_dump_json()


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("reference.json", b"hej", "must be an existing .txt"),
        ("missing.txt", None, "must be an existing .txt"),
        ("reference.txt", b"\xff\xfe\x00", "not UTF-8"),
        ("reference.txt", b'  {"text": "hej"}', "looks like JSON"),
        ("reference.txt", b"[]", "looks like JSON"),
        ("reference.txt", b" ... !? ", "no words"),
        ("reference.txt", b"x" * 64, "larger than 5 MiB"),
    ],
)
def test_invalid_references_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: bytes | None,
    message: str,
) -> None:
    monkeypatch.setattr(runner_module, "MAX_REFERENCE_BYTES", 32)
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)

    with pytest.raises(ReferenceTranscriptError, match=message):
        load_reference(path, human_verified=True)


def test_preflight_requires_free_disk_on_every_path(tmp_path: Path) -> None:
    probe = FakeProbe(free_disk=19 * GIB)

    reason = resource_preflight(probe, FAST, [tmp_path, tmp_path / "not" / "created"])

    assert reason == (AbortReason.DISK_SPACE, "19.0 GiB free, at least 20 GiB required")
    assert resource_preflight(FakeProbe(), FAST, [tmp_path]) is None


def test_preflight_requires_memory_monitoring_unless_disabled(tmp_path: Path) -> None:
    assert resource_preflight(FakeProbe(default=UNREADABLE), FAST, [tmp_path]) == (
        AbortReason.MEMORY_MONITORING_UNAVAILABLE,
        "kernel memory pressure or swap usage cannot be read",
    )
    relaxed = FAST.model_copy(update={"require_memory_monitoring": False})
    assert resource_preflight(FakeProbe(default=UNREADABLE), relaxed, [tmp_path]) is None


def test_preflight_refuses_to_start_under_critical_pressure(tmp_path: Path) -> None:
    reason = resource_preflight(FakeProbe(default=CRITICAL), FAST, [tmp_path])

    assert reason is not None
    assert reason[0] is AbortReason.MEMORY_PRESSURE


# --- Memory tracking ---------------------------------------------------------------------------


def test_tracker_records_extremes_and_warnings() -> None:
    tracker = MemoryTracker(baseline=NORMAL, limits=FAST)

    for sample in (
        MemorySample(PressureLevel.WARNING, 12, GIB + 100),
        MemorySample(PressureLevel.NORMAL, 40, GIB + 50),
    ):
        assert tracker.observe(sample) is None
    summary = tracker.summary()

    assert summary.samples == 2
    assert summary.max_pressure_level == 2
    assert summary.min_free_percent == 12
    assert summary.max_swap_growth_bytes == 100
    assert summary.warnings == (
        "kernel memory pressure level 2 (warning)",
        "system-wide free memory below 15%",
    )


def test_tracker_tolerates_isolated_unreadable_samples_only() -> None:
    tracker = MemoryTracker(baseline=NORMAL, limits=FAST)

    for _ in range(MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES - 1):
        assert tracker.observe(UNREADABLE) is None
    assert tracker.observe(NORMAL) is None  # resets the run of failures
    for _ in range(MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES - 1):
        assert tracker.observe(UNREADABLE) is None
    reason = tracker.observe(UNREADABLE)

    assert reason is not None
    assert reason[0] is AbortReason.MEMORY_MONITORING_UNAVAILABLE
    assert tracker.summary().unavailable_samples == 2 * MAX_CONSECUTIVE_UNAVAILABLE_SAMPLES - 1


def test_tracker_without_required_monitoring_keeps_going() -> None:
    relaxed = FAST.model_copy(update={"require_memory_monitoring": False})
    tracker = MemoryTracker(baseline=UNREADABLE, limits=relaxed)

    for _ in range(5):
        assert tracker.observe(UNREADABLE) is None
    assert tracker.summary().max_swap_growth_bytes is None


# --- Supervision and termination ----------------------------------------------------------------


def supervise_python(
    tmp_path: Path, code: str, *arguments: str, probe: FakeProbe | None = None, **options: float
) -> ProcessOutcome:
    return supervise(
        python(code, *arguments),
        environment=dict(os.environ),
        timeout_seconds=options.get("timeout", 30.0),
        grace_seconds=options.get("grace", 5.0),
        probe=probe or FakeProbe(),
        limits=FAST,
        log_path=tmp_path / "worker.log",
    )


def wait_until_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.subprocess
def test_supervised_worker_exits_normally_with_its_output_logged(tmp_path: Path) -> None:
    outcome = supervise_python(tmp_path, "import time; time.sleep(0.2); print('done')")

    assert outcome.exit_code == 0
    assert outcome.abort_reason is None
    assert outcome.wall_seconds >= 0.2
    assert outcome.memory.samples >= 1
    assert (tmp_path / "worker.log").read_text().strip() == "done"


@pytest.mark.subprocess
def test_timeout_stops_the_worker_and_its_children(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    code = (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(120)\n"
    )

    outcome = supervise_python(tmp_path, code, str(pid_file), timeout=2.0)

    assert outcome.abort_reason is AbortReason.TIMEOUT
    assert outcome.detail == "worker exceeded 2 s"
    assert outcome.exit_code == -15  # SIGTERM
    assert pid_file.exists()
    assert wait_until_gone(int(pid_file.read_text()))


@pytest.mark.subprocess
def test_worker_ignoring_sigterm_is_killed_after_the_grace_period(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    code = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "pathlib.Path(sys.argv[1]).touch()\n"
        "time.sleep(120)\n"
    )

    outcome = supervise_python(tmp_path, code, str(ready), timeout=2.0, grace=0.5)

    assert ready.exists()
    assert outcome.abort_reason is AbortReason.TIMEOUT
    assert outcome.exit_code == -9  # SIGKILL
    assert outcome.wall_seconds < 30


@pytest.mark.subprocess
def test_critical_memory_pressure_stops_the_worker(tmp_path: Path) -> None:
    probe = FakeProbe(samples=[NORMAL, NORMAL, CRITICAL])

    outcome = supervise_python(tmp_path, "import time; time.sleep(120)", probe=probe)

    assert outcome.abort_reason is AbortReason.MEMORY_PRESSURE
    assert outcome.detail == "kernel memory pressure level 4 (critical)"
    assert outcome.memory.max_pressure_level == 4
    assert outcome.exit_code == -15


@pytest.mark.subprocess
def test_unreadable_memory_monitoring_stops_the_worker(tmp_path: Path) -> None:
    probe = FakeProbe(samples=[NORMAL], default=UNREADABLE)

    outcome = supervise_python(tmp_path, "import time; time.sleep(120)", probe=probe)

    assert outcome.abort_reason is AbortReason.MEMORY_MONITORING_UNAVAILABLE


@pytest.mark.subprocess
def test_operator_interrupt_stops_the_worker(tmp_path: Path) -> None:
    outcome = supervise_python(
        tmp_path, "import time; time.sleep(120)", probe=FakeProbe(interrupt_after=2)
    )

    assert outcome.interrupted
    assert outcome.abort_reason is AbortReason.INTERRUPTED
    assert outcome.exit_code == -15


# --- Result assembly ----------------------------------------------------------------------------


def outcome(**changes: object) -> ProcessOutcome:
    fields: dict[str, object] = {
        "exit_code": 0,
        "abort_reason": None,
        "detail": None,
        "wall_seconds": 1.0,
        "memory": MemoryTracker(baseline=NORMAL, limits=FAST).summary(),
    }
    fields.update(changes)
    return ProcessOutcome(**fields)  # type: ignore[arg-type]


def test_worker_exiting_without_a_result_is_a_failure(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)

    result = build_process_result(0, outcome(exit_code=3), None, model, None, tmp_path)

    assert result.outcome is Outcome.FAILED
    assert result.abort_reason is AbortReason.WORKER_FAILED
    assert result.detail == "worker exited with code 3 without writing a result"
    assert result.integrity_seconds.status == "unavailable"


@pytest.mark.parametrize(
    ("worker", "reason"),
    [
        (WorkerResult(status="failed", error_kind="integrity"), AbortReason.INTEGRITY_FAILURE),
        (
            WorkerResult(status="failed", error_kind="model_not_available"),
            AbortReason.MODEL_NOT_AVAILABLE,
        ),
        (WorkerResult(status="failed", error_kind="processing"), AbortReason.WORKER_FAILED),
        (WorkerResult(status="failed"), AbortReason.WORKER_FAILED),
        (
            WorkerResult(status="failed", error_kind="processing", network_attempts=("dns",)),
            AbortReason.NETWORK_ACCESS_ATTEMPT,
        ),
    ],
)
def test_worker_failures_map_to_explicit_reasons(
    tmp_path: Path, worker: WorkerResult, reason: AbortReason
) -> None:
    model = make_snapshot(tmp_path)

    result = build_process_result(0, outcome(exit_code=1), worker, model, None, tmp_path)

    assert result.outcome is Outcome.FAILED
    assert result.abort_reason is reason


def load_estimate(cold: float | None, warm: list[float | None]) -> Metric:
    def run(kind: str, value: float | None) -> SimpleNamespace:
        return SimpleNamespace(
            kind=kind, timings=SimpleNamespace(inference=SimpleNamespace(value=value))
        )

    runs = ([run("cold", cold)] if cold is not None else []) + [run("warm", v) for v in warm]
    return runner_module._model_load_estimate(runs)  # type: ignore[arg-type]


def test_model_load_time_is_labelled_as_an_estimate() -> None:
    metric = load_estimate(3.0, [1.0, 1.4, 1.2])

    assert metric.status == "estimated"
    assert metric.value == pytest.approx(1.8)
    assert metric.note is not None
    assert "cold inference minus median warm" in metric.note


@pytest.mark.parametrize(("cold", "warm"), [(None, [1.0]), (3.0, []), (1.0, [2.0]), (3.0, [None])])
def test_model_load_time_is_unavailable_without_a_usable_comparison(
    cold: float | None, warm: list[float | None]
) -> None:
    assert load_estimate(cold, warm).status == "unavailable"


# --- End to end ---------------------------------------------------------------------------------


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let worker subprocesses import the fake factories in ``tests.benchmark_support``."""
    monkeypatch.setenv("PYTHONPATH", str(PROJECT_ROOT))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")


@pytest.fixture
def audio(make_audio: AudioFactory) -> Path:
    return make_audio("speech.flac", "flac")


def config(tmp_path: Path, audio: Path, *models: str, **changes: object) -> BenchmarkConfig:
    fields: dict[str, object] = {
        "audio_path": audio,
        "models": models or ("synthetic",),
        "output_dir": tmp_path / "results",
        "cache_dir": tmp_path / "hub",
        "process_cold_runs": 2,
        "warm_runs": 1,
        "timeout_seconds": 120.0,
        "termination_grace_seconds": 5.0,
        "limits": FAST,
        "backend_factory": "tests.benchmark_support:fake_factory",
    }
    fields.update(changes)
    return BenchmarkConfig.model_validate(fields)


def benchmark(
    configuration: BenchmarkConfig, registry: list[TrustedModel], probe: FakeProbe | None = None
) -> tuple[BenchmarkReport, Path]:
    return run_benchmark(
        configuration,
        probe=probe or FakeProbe(),
        environment=collect_environment(lambda arguments: None),
        runner=run_command,
        registry=registry,
    )


def reread(path: Path) -> BenchmarkReport:
    return BenchmarkReport.model_validate_json(path.read_text(encoding="utf-8"))


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_completed_benchmark_writes_a_private_structured_report(
    tmp_path: Path, audio: Path
) -> None:
    model = make_snapshot(tmp_path / "hub")

    report, path = benchmark(config(tmp_path, audio), [model])

    assert path.parent == tmp_path / "results"
    assert path.name.startswith("benchmark-")
    assert path.suffix == ".json"
    assert reread(path) == report
    assert report.outcome is Outcome.COMPLETED
    assert report.abort_reason is None
    assert report.configuration.offline
    assert report.audio.name == "speech.flac"
    assert report.audio.duration.status == "measured"
    assert not report.reference.available
    assert report.preflight_notes == ("output location: outside any Git work tree",)

    (result,) = report.models
    assert result.outcome is Outcome.COMPLETED
    assert result.integrity == "verified"
    assert result.storage_bytes.status == "measured"
    assert [process.outcome for process in result.processes] == [Outcome.COMPLETED] * 2
    runs = [run for process in result.processes for run in process.runs]
    assert [run.kind for run in runs] == ["cold", "warm", "cold", "warm"]
    for run in runs:
        assert run.accuracy is None
        assert "never used as ground truth" in run.accuracy_note
        assert run.timings.inference.status == "measured"
        assert run.mlx_memory.peak.status == "measured"
        assert run.timestamps.raw_status == "invalid"
        assert run.timestamps.normalized_status == "valid"
        assert run.timestamps.alignment_accuracy.status == "unavailable"
    assert result.consistency.identical is True
    assert result.summary.word_error_rate.median.status == "unavailable"
    assert result.summary.warm_real_time_factor.count == 2
    for process in result.processes:
        assert process.system_memory.samples >= 1
        assert process.integrity_seconds.status == "measured"
        assert process.worker_evidence == "complete"
        assert process.integrity == "verified"
        assert process.network_verification == "no_attempts"
        assert process.thermal is not None
        assert process.thermal.max_state == 0
        assert process.system_memory.session_baseline_swap_used_bytes == 0
    assert result.network_verification == "no_attempts"
    assert report.schema_version == 3
    source = report.provenance
    assert source is not None
    assert source.report_schema_version == 3
    assert source.harness_version == report.harness_version
    assert len(source.source_fingerprint) == 64
    assert source.git in {"available", "unavailable"}
    if not source.clean_commit:  # dirty or untraceable source is never presented as clean
        assert source.working_tree != "clean" or source.git == "unavailable"
    assert report.session is not None
    assert report.session.thermal_before.state_name == "nominal"
    assert report.session.thermal_after is not None
    assert report.session.max_swap_growth_bytes == 0
    assert "system-wide" in report.session.swap_note

    hypotheses = list((tmp_path / "results" / "hypotheses").rglob("*.txt"))
    assert len(hypotheses) == 1  # identical outputs are stored once
    assert hypotheses[0].read_text(encoding="utf-8") == FAKE_TRANSCRIPTION.text
    assert runs[0].output.hypothesis_file == (
        f"hypotheses/{report.benchmark_id}/{hypotheses[0].name}"
    )

    content = path.read_text(encoding="utf-8")
    assert str(tmp_path) not in content
    assert str(Path.home()) not in content
    assert "Godmorgen" not in content  # transcript text stays out of the report
    assert not list(Path(tempfile.gettempdir()).glob("audio-processor-benchmark-*"))


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_accuracy_is_scored_against_a_declared_human_reference(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    reference = tmp_path / "reference.txt"
    reference.write_text("Hej med dig. God morgen.", encoding="utf-8")
    configuration = config(
        tmp_path,
        audio,
        process_cold_runs=1,
        warm_runs=0,
        reference_path=reference,
        reference_human_verified=True,
    )

    report, _ = benchmark(configuration, [model])

    assert report.reference.available
    assert report.reference.words == 5
    (run,) = report.models[0].processes[0].runs
    assert run.accuracy is not None
    assert run.accuracy.wer.errors == 2  # "god morgen" -> "godmorgen"
    assert run.accuracy.wer.rate.value == pytest.approx(2 / 5)
    assert report.models[0].summary.word_error_rate.median.value == pytest.approx(2 / 5)
    assert report.models[0].consistency.identical is None  # one run: nothing to compare


@pytest.mark.subprocess
@pytest.mark.security
@pytest.mark.usefixtures("worker_env")
def test_tampered_weights_fail_closed_and_later_models_still_run(
    tmp_path: Path, audio: Path
) -> None:
    tampered = make_snapshot(tmp_path / "hub", alias="tampered", weights=b"AAAA")
    (snapshot_dir(tmp_path / "hub", tampered) / "weights.npz").resolve().write_bytes(b"AAAB")
    good = make_snapshot(tmp_path / "hub", alias="good")

    report, _ = benchmark(config(tmp_path, audio, "tampered", "good"), [tampered, good])

    assert report.outcome is Outcome.FAILED
    assert report.abort_reason is None
    first, second = report.models
    assert first.outcome is Outcome.FAILED
    assert first.abort_reason is AbortReason.INTEGRITY_FAILURE
    assert first.integrity == "failed"
    assert first.detail is not None
    assert "SHA-256" in first.detail
    assert len(first.processes) == 1  # stops at the first failure
    assert first.processes[0].runs == ()
    assert second.outcome is Outcome.COMPLETED


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_missing_model_is_reported_not_downloaded(tmp_path: Path, audio: Path) -> None:
    absent = make_snapshot(tmp_path / "elsewhere", alias="absent")

    report, _ = benchmark(config(tmp_path, audio, "absent"), [absent])

    (result,) = report.models
    assert result.abort_reason is AbortReason.MODEL_NOT_AVAILABLE
    assert result.integrity == "not_checked"
    assert result.detail is not None
    assert "never downloaded" in result.detail
    assert not (tmp_path / "hub").exists()


@pytest.mark.subprocess
@pytest.mark.security
@pytest.mark.usefixtures("worker_env")
def test_network_attempt_in_the_worker_fails_the_model(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    configuration = config(
        tmp_path, audio, backend_factory="tests.benchmark_support:network_factory"
    )

    report, _ = benchmark(configuration, [model])

    process = report.models[0].processes[0]
    assert process.abort_reason is AbortReason.NETWORK_ACCESS_ATTEMPT
    assert process.network_attempts


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_unexpected_worker_errors_hide_paths(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    configuration = config(
        tmp_path, audio, backend_factory="tests.benchmark_support:broken_factory"
    )

    report, path = benchmark(configuration, [model])

    assert report.models[0].abort_reason is AbortReason.WORKER_FAILED
    assert report.models[0].detail == "RuntimeError (see worker stderr)"
    assert str(tmp_path) not in path.read_text(encoding="utf-8")


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_worker_without_a_result_is_reported(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")

    report, _ = run_benchmark(
        config(tmp_path, audio),
        probe=FakeProbe(),
        command=lambda job: python("raise SystemExit(3)"),
        environment=collect_environment(lambda arguments: None),
        registry=[model],
    )

    assert report.models[0].abort_reason is AbortReason.WORKER_FAILED
    assert report.models[0].processes[0].exit_code == 3


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_timeout_stops_the_model_but_not_the_benchmark(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    configuration = config(
        tmp_path,
        audio,
        timeout_seconds=3.0,
        termination_grace_seconds=2.0,
        backend_factory="tests.benchmark_support:slow_factory",
    )

    report, _ = benchmark(configuration, [model])

    assert report.outcome is Outcome.FAILED
    process = report.models[0].processes[0]
    assert process.outcome is Outcome.ABORTED
    assert process.abort_reason is AbortReason.TIMEOUT
    assert len(report.models[0].processes) == 1
    # The worker verified the model before it hung: partial evidence is kept.
    assert process.worker_evidence == "partial"
    assert process.integrity == "verified"
    assert process.integrity_seconds.status == "measured"
    assert process.network_verification == "unknown"
    assert report.models[0].integrity == "verified"
    assert report.models[0].network_verification == "unknown"


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_memory_pressure_aborts_and_skips_remaining_models(tmp_path: Path, audio: Path) -> None:
    first = make_snapshot(tmp_path / "hub", alias="first")
    second = make_snapshot(tmp_path / "hub", alias="second")
    # Two preflight samples, the worker baseline, then critical pressure while it runs.
    probe = FakeProbe(samples=[NORMAL, NORMAL, NORMAL, CRITICAL])
    configuration = config(
        tmp_path, audio, "first", "second", backend_factory="tests.benchmark_support:slow_factory"
    )

    report, path = benchmark(configuration, [first, second], probe)

    assert report.outcome is Outcome.ABORTED
    assert report.abort_reason is AbortReason.MEMORY_PRESSURE
    assert report.models[0].abort_reason is AbortReason.MEMORY_PRESSURE
    assert report.models[1].outcome is Outcome.SKIPPED
    assert report.models[1].abort_reason is AbortReason.EARLIER_ABORT
    assert reread(path) == report


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_interrupt_still_writes_a_report(tmp_path: Path, audio: Path) -> None:
    first = make_snapshot(tmp_path / "hub", alias="first")
    second = make_snapshot(tmp_path / "hub", alias="second")
    configuration = config(
        tmp_path, audio, "first", "second", backend_factory="tests.benchmark_support:slow_factory"
    )

    report, path = benchmark(configuration, [first, second], FakeProbe(interrupt_after=3))

    assert path.exists()
    assert report.abort_reason is AbortReason.INTERRUPTED
    assert report.models[0].abort_reason is AbortReason.INTERRUPTED
    assert report.models[1].abort_reason is AbortReason.INTERRUPTED
    assert report.models[1].outcome is Outcome.SKIPPED
    # Stopped before it could write anything: nothing may look verified.
    process = report.models[0].processes[0]
    assert process.worker_evidence == "none"
    assert process.integrity == "unknown"
    assert process.network_verification == "unknown"
    assert process.network_attempts == ()
    assert report.models[0].integrity == "unknown"
    assert report.models[0].network_verification == "unknown"
    assert report.session is not None
    assert report.session.final_swap_used_bytes is not None


def test_interrupt_between_workers_still_writes_a_report(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")

    # The first preflight passes; the operator interrupts during the per-model preflight.
    report, path = benchmark(config(tmp_path, audio), [model], FakeProbe(interrupt_after=1))

    assert path.exists()
    assert report.outcome is Outcome.ABORTED
    assert report.abort_reason is AbortReason.INTERRUPTED
    assert report.models[0].outcome is Outcome.SKIPPED
    assert report.models[0].abort_reason is AbortReason.INTERRUPTED


@pytest.mark.usefixtures("worker_env")
def test_insufficient_disk_skips_every_model(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")

    report, _ = benchmark(config(tmp_path, audio), [model], FakeProbe(free_disk=5 * GIB))

    assert report.abort_reason is AbortReason.DISK_SPACE
    assert report.models[0].outcome is Outcome.SKIPPED
    assert report.models[0].processes == ()


@pytest.mark.security
def test_untrusted_model_is_refused_before_any_work(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")

    with pytest.raises(UntrustedModelError):
        benchmark(config(tmp_path, audio, "mlx-community/whisper-small-mlx@main"), [model])
    assert [p.name for p in (tmp_path / "results").iterdir()] == [LOCK_NAME]


@pytest.mark.security
def test_reference_without_declaration_is_refused_before_any_work(
    tmp_path: Path, audio: Path
) -> None:
    reference = tmp_path / "reference.txt"
    reference.write_text("hej", encoding="utf-8")

    with pytest.raises(ReferenceTranscriptError):
        benchmark(
            config(tmp_path, audio, reference_path=reference), [make_snapshot(tmp_path / "hub")]
        )


@pytest.mark.subprocess
def test_worker_runs_as_a_module_with_a_usage_error() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "audio_processor.benchmark.worker"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 2


# --- Step 3.9.3A: evidence, swap and thermal regressions -------------------------------------


def aborted(reason: AbortReason = AbortReason.SWAP_GROWTH) -> ProcessOutcome:
    return outcome(exit_code=-15, abort_reason=reason, detail="stopped")


@pytest.mark.parametrize(
    "reason",
    [AbortReason.SWAP_GROWTH, AbortReason.TIMEOUT, AbortReason.INTERRUPTED],
)
def test_aborted_worker_without_evidence_is_unknown_not_verified(
    tmp_path: Path, reason: AbortReason
) -> None:
    model = make_snapshot(tmp_path)

    result = build_process_result(0, aborted(reason), None, model, None, tmp_path)

    assert result.outcome is Outcome.ABORTED
    assert result.abort_reason is reason
    assert result.worker_evidence == "none"
    assert result.integrity == "unknown"
    assert result.network_verification == "unknown"
    assert result.network_attempts == ()
    assert result.integrity_seconds.status == "unavailable"
    model_result = runner_module.build_model_result(model, [result], [None])
    assert model_result.integrity == "unknown"  # never "verified" without evidence
    assert model_result.network_verification == "unknown"
    assert model_result.storage_bytes.status == "unavailable"


def test_partial_progress_never_claims_offline_execution(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)
    verified = verify_model(snapshot_dir(tmp_path, model), model)
    quiet = WorkerResult(status="in_progress", verified=verified)
    noisy = WorkerResult(status="in_progress", verified=verified, network_attempts=("dns",))

    first = build_process_result(0, aborted(), quiet, model, None, tmp_path)
    second = build_process_result(0, aborted(), noisy, model, None, tmp_path)

    assert (first.worker_evidence, first.integrity, first.network_verification) == (
        "partial",
        "verified",
        "unknown",
    )
    assert second.network_verification == "attempts_detected"
    assert runner_module.model_network_verification([first, second]) == "attempts_detected"


def test_worker_exiting_after_progress_is_a_failure_with_partial_evidence(
    tmp_path: Path,
) -> None:
    model = make_snapshot(tmp_path)
    progress = WorkerResult(status="in_progress")

    result = build_process_result(0, outcome(exit_code=-11), progress, model, None, tmp_path)

    assert result.outcome is Outcome.FAILED
    assert result.abort_reason is AbortReason.WORKER_FAILED
    assert result.detail == "worker exited with code -11 before finishing"
    assert result.worker_evidence == "partial"
    assert result.integrity == "unknown"


def test_completed_and_failed_workers_have_complete_evidence(tmp_path: Path) -> None:
    model = make_snapshot(tmp_path)
    missing = WorkerResult(status="failed", error_kind="model_not_available")
    tampered = WorkerResult(status="failed", error_kind="integrity")

    not_verified = build_process_result(0, outcome(exit_code=1), missing, model, None, tmp_path)
    failed = build_process_result(0, outcome(exit_code=1), tampered, model, None, tmp_path)

    assert not_verified.worker_evidence == "complete"
    assert not_verified.integrity == "not_verified"
    assert not_verified.network_verification == "no_attempts"
    assert failed.integrity == "failed"
    assert runner_module.model_integrity([not_verified]) == "not_checked"
    assert runner_module.model_integrity([failed, not_verified]) == "failed"
    assert runner_module.model_integrity([]) == "not_checked"
    assert runner_module.model_network_verification([]) == "unknown"


def swap(gib: float) -> MemorySample:
    return MemorySample(pressure_level=1, free_percent=50, swap_used_bytes=int(gib * GIB))


def session_at(gib: float) -> runner_module.SessionMonitor:
    return runner_module.SessionMonitor(
        baseline=swap(gib), limits=FAST, thermal_before=FakeProbe().thermal_sample()
    )


def test_worker_swap_growth_beyond_the_limit_aborts() -> None:
    tracker = MemoryTracker(baseline=swap(1.0), limits=FAST, session=session_at(1.0))

    assert tracker.observe(swap(2.4)) is None
    reason = tracker.observe(swap(2.6))

    assert reason == (
        AbortReason.SWAP_GROWTH,
        "worker swap grew by 1.60 GiB (limit 1.50 GiB; system-wide)",
    )


def test_cumulative_session_swap_growth_is_enforced_across_workers() -> None:
    session = session_at(1.0)
    first = MemoryTracker(baseline=swap(1.0), limits=FAST, session=session)
    assert first.observe(swap(2.0)) is None  # +1.0 GiB: within both limits

    second = MemoryTracker(baseline=swap(2.0), limits=FAST, session=session)
    reason = second.observe(swap(2.6))  # worker +0.6 GiB, session +1.6 GiB

    assert reason == (
        AbortReason.SWAP_GROWTH,
        "session swap grew by 1.60 GiB (limit 1.50 GiB; system-wide)",
    )
    summary = second.summary()
    assert summary.max_swap_growth_bytes == int(2.6 * GIB) - int(2.0 * GIB)
    assert summary.max_session_swap_growth_bytes == int(2.6 * GIB) - GIB
    assert summary.session_baseline_swap_used_bytes == GIB
    assert session.baseline.swap_used_bytes == GIB  # never reset between workers
    assert session.max_swap_used == int(2.6 * GIB)


def test_preflight_refuses_a_worker_after_cumulative_swap_growth(tmp_path: Path) -> None:
    session = session_at(1.0)

    reason = resource_preflight(FakeProbe(default=swap(2.6)), FAST, [tmp_path], session)

    assert reason is not None
    assert reason[0] is AbortReason.SWAP_GROWTH
    assert reason[1].startswith("session swap grew by 1.60 GiB")
    assert resource_preflight(FakeProbe(default=swap(2.0)), FAST, [tmp_path], session) is None


def test_thermal_states_are_tracked_and_unavailable_values_are_explicit() -> None:
    session = runner_module.SessionMonitor(
        baseline=NORMAL,
        limits=FAST,
        thermal_before=FakeProbe(thermal_default=None, pmset=(None, None)).thermal_sample(),
    )
    tracker = MemoryTracker(baseline=NORMAL, limits=FAST, session=session)
    for state in (None, 0, 2, 1):
        tracker.observe_thermal(state)
    thermal = tracker.thermal_summary()

    assert (thermal.samples, thermal.unavailable_samples) == (4, 1)
    assert (thermal.start_state, thermal.max_state, thermal.end_state) == (None, 2, 1)
    assert thermal.warnings == ("thermal state fair", "thermal state serious")
    resources = session.summary(None, None)
    assert resources.thermal_before.state_name == "unavailable"
    assert resources.thermal_before.thermal_warning is None
    assert resources.thermal_after is None
    assert resources.final_swap_used_bytes is None
    assert resources.max_thermal_state == 2


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_partial_evidence_keeps_runs_finished_before_an_abort(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    configuration = config(
        tmp_path,
        audio,
        process_cold_runs=1,
        warm_runs=2,
        timeout_seconds=4.0,
        termination_grace_seconds=2.0,
        backend_factory="tests.benchmark_support:hang_after_first_run_factory",
    )

    report, path = benchmark(configuration, [model])

    (process,) = report.models[0].processes
    assert process.abort_reason is AbortReason.TIMEOUT
    assert process.worker_evidence == "partial"
    assert [run.kind for run in process.runs] == ["cold"]
    assert process.runs[0].output.hypothesis_file is not None
    assert process.integrity == "verified"
    assert process.network_verification == "unknown"
    assert report.models[0].summary.cold_total_seconds.count == 1
    assert reread(path) == report


class SwapRisesAfterFirstWorker(FakeProbe):
    """Swap jumps once the third preflight (before the second worker) checks the disk."""

    def free_disk_bytes(self, path: Path) -> int:
        self.disk_checks = getattr(self, "disk_checks", 0) + 1
        if self.disk_checks > 4:  # initial and per-model preflights check two paths each
            self.default = swap(2.6)
        return super().free_disk_bytes(path)


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_session_swap_growth_stops_the_next_worker(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    probe = SwapRisesAfterFirstWorker(default=swap(1.0))

    report, _ = benchmark(config(tmp_path, audio, process_cold_runs=3), [model], probe)

    assert report.outcome is Outcome.ABORTED
    assert report.abort_reason is AbortReason.SWAP_GROWTH
    result = report.models[0]
    assert result.outcome is Outcome.ABORTED
    assert result.abort_reason is AbortReason.SWAP_GROWTH
    assert [process.outcome for process in result.processes] == [Outcome.COMPLETED]
    assert report.session is not None
    assert report.session.max_swap_growth_bytes == int(2.6 * GIB) - GIB


@pytest.mark.subprocess
@pytest.mark.usefixtures("worker_env")
def test_worker_swap_growth_aborts_the_benchmark(tmp_path: Path, audio: Path) -> None:
    first = make_snapshot(tmp_path / "hub", alias="first")
    second = make_snapshot(tmp_path / "hub", alias="second")
    # Session baseline, model preflight and worker baseline at 1 GiB; then +1.6 GiB.
    probe = FakeProbe(samples=[swap(1.0)] * 3, default=swap(2.6))
    configuration = config(
        tmp_path, audio, "first", "second", backend_factory="tests.benchmark_support:slow_factory"
    )

    report, _ = benchmark(configuration, [first, second], probe)

    assert report.abort_reason is AbortReason.SWAP_GROWTH
    assert report.detail is not None
    assert report.detail.startswith("worker swap grew by 1.60 GiB")
    assert report.models[1].abort_reason is AbortReason.EARLIER_ABORT


@pytest.mark.usefixtures("worker_env")
def test_unavailable_thermal_information_is_reported_as_unavailable(
    tmp_path: Path, audio: Path
) -> None:
    model = make_snapshot(tmp_path / "hub")
    probe = FakeProbe(free_disk=5 * GIB, thermal_default=None, pmset=(None, None))

    report, _ = benchmark(config(tmp_path, audio), [model], probe)

    assert report.session is not None
    assert report.session.thermal_before.state is None
    assert report.session.thermal_before.state_name == "unavailable"
    assert report.session.thermal_after is not None
    assert report.session.thermal_after.state_name == "unavailable"
    assert report.session.max_thermal_state is None
    assert report.session.thermal_warnings == ()


def test_version_1_reports_still_validate_with_conservative_defaults(
    tmp_path: Path, audio: Path
) -> None:
    model = make_snapshot(tmp_path / "hub")
    # Refused at preflight (critical pressure), so no worker is needed.
    report, _ = benchmark(config(tmp_path, audio), [model], FakeProbe(default=CRITICAL))
    data = report.model_dump(mode="json")
    data["schema_version"] = 1
    del data["session"]
    for result in data["models"]:
        del result["network_verification"]

    old = BenchmarkReport.model_validate(data)

    assert old.schema_version == 1
    assert old.session is None
    assert old.models[0].network_verification == "unknown"
    new_fields = {"worker_evidence", "integrity", "network_verification", "thermal"}
    process = build_process_result(0, outcome(), None, model, None, tmp_path)
    legacy_data = {
        key: value
        for key, value in process.model_dump(mode="json").items()
        if key not in new_fields
    }
    del legacy_data["system_memory"]["session_baseline_swap_used_bytes"]
    del legacy_data["system_memory"]["max_session_swap_growth_bytes"]

    legacy = ProcessResult.model_validate(legacy_data)

    assert (legacy.worker_evidence, legacy.integrity, legacy.network_verification) == (
        "unknown",
        "unknown",
        "unknown",
    )
    assert legacy.thermal is None
    assert legacy.system_memory.max_session_swap_growth_bytes is None


def test_version_2_reports_validate_without_provenance(tmp_path: Path, audio: Path) -> None:
    model = make_snapshot(tmp_path / "hub")
    report, path = benchmark(config(tmp_path, audio), [model], FakeProbe(default=CRITICAL))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 3
    assert data["provenance"]["source_fingerprint"] == report.provenance.source_fingerprint  # type: ignore[union-attr]
    data["schema_version"] = 2
    del data["provenance"]

    old = BenchmarkReport.model_validate(data)

    assert (old.schema_version, old.provenance) == (2, None)
    assert old.session == report.session


@pytest.mark.security
def test_injected_provenance_is_reported_verbatim_without_paths(
    tmp_path: Path, audio: Path
) -> None:
    model = make_snapshot(tmp_path / "hub")
    source = collect_provenance("0.1.0", 3)

    report, path = run_benchmark(
        config(tmp_path, audio),
        probe=FakeProbe(default=CRITICAL),
        environment=collect_environment(lambda arguments: None),
        registry=[model],
        provenance=source,
    )

    assert report.provenance == source
    content = path.read_text(encoding="utf-8")
    assert str(Path.home()) not in content
    assert str(PROJECT_ROOT) not in content


def test_interrupt_during_final_sampling_still_writes_the_report(
    tmp_path: Path, audio: Path
) -> None:
    model = make_snapshot(tmp_path / "hub")
    # Disk refusal skips the model; the operator interrupts during the final sample.
    probe = FakeProbe(free_disk=5 * GIB, interrupt_after=1)

    report, path = benchmark(config(tmp_path, audio), [model], probe)

    assert path.exists()
    assert report.abort_reason is AbortReason.INTERRUPTED
    assert report.session is not None
    assert report.session.final_swap_used_bytes is None
    assert report.session.thermal_after is None
