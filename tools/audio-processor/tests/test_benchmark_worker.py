"""Benchmark worker: timing, measurement, integrity gate and offline enforcement.

Runs in-process with fake backends on synthetic audio (real FFmpeg for preprocessing).
"""

import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from audio_processor import mlx_backend
from audio_processor.benchmark import worker
from audio_processor.benchmark.integrity import snapshot_dir
from audio_processor.benchmark.worker import (
    OFFLINE_ENVIRONMENT,
    BackendBundle,
    MlxMemoryReader,
    NetworkGuard,
    TimedBackend,
    WorkerJob,
    WorkerResult,
    enforce_offline,
    execute,
    load_factory,
    peak_rss_bytes,
    run_job,
)
from audio_processor.errors import InferenceError
from audio_processor.transcript import BackendTranscription, TranscriptionOptions
from tests.benchmark_support import (
    FAKE_FACTORY,
    FakeBackend,
    FakeMemory,
    make_snapshot,
)
from tests.conftest import AudioFactory
from tests.mlx_support import INITIAL_MLX_CACHE_LIMIT, FakeMlxCore, FakeMlxWhisper, write_wav


def make_job(tmp_path: Path, audio: Path, **changes: object) -> WorkerJob:
    """A job for a synthetic, hash-verified model in ``tmp_path/hub``. Call once per test."""
    cache = tmp_path / "hub"
    work = tmp_path / "work"
    work.mkdir()
    fields: dict[str, object] = {
        "audio_path": audio,
        "model": make_snapshot(cache),
        "cache_dir": cache,
        "warm_runs": 1,
        "work_dir": work,
        "result_path": tmp_path / "result.json",
        "backend_factory": FAKE_FACTORY,
    }
    fields.update(changes)
    return WorkerJob.model_validate(fields)


@pytest.fixture
def audio(make_audio: AudioFactory) -> Path:
    return make_audio("speech.flac", "flac")


# --- Measurement --------------------------------------------------------------------------


def test_one_cold_and_warm_runs_are_measured_by_phase(tmp_path: Path, audio: Path) -> None:
    memory = FakeMemory()
    job = make_job(tmp_path, audio, warm_runs=2)

    runs = run_job(job, BackendBundle(FakeBackend(), memory))

    assert [item.run.kind for item in runs] == ["cold", "warm", "warm"]
    assert [item.run.index for item in runs] == [0, 1, 2]
    assert memory.resets == 3
    for item in runs:
        run = item.run
        timings = run.timings
        assert all(
            metric.status == "measured"
            for metric in (timings.total, timings.preprocessing, timings.inference)
        )
        parts = sum(
            metric.value or 0.0
            for metric in (
                timings.prepare,
                timings.preprocessing,
                timings.inference,
                timings.postprocessing,
            )
        )
        assert parts <= (timings.total.value or 0) + 1e-6
        assert timings.preprocessing.value is not None
        assert timings.preprocessing.value > 0
        assert run.real_time_factor.value == pytest.approx(
            (timings.total.value or 0) / 2.0, rel=0.05
        )
        assert run.process_peak_rss.status == "measured"
        assert run.mlx_memory.peak.value == 300 * 2**20
        assert run.timestamps.raw_status == "invalid"
        assert run.timestamps.normalized_status == "valid"
        assert run.timestamps.issue_counts == {"word_outside_segment": 1}
        assert run.timestamps.actions_applied == 1
        assert run.timestamps.alignment_accuracy.status == "unavailable"
        assert run.output.word_count == 4
        assert run.output.segment_count == 2
        assert run.accuracy is None
        assert item.text == "Hej med dig. Godmorgen."
    assert runs[0].run.timings.inference.note == "includes model loading in the cold run"
    assert len({item.run.output.text_sha256 for item in runs}) == 1
    assert len({item.run.output.words_sha256 for item in runs}) == 1
    assert not list((tmp_path / "work").iterdir())  # temporary audio removed


def test_backends_without_mlx_report_memory_as_unavailable(tmp_path: Path, audio: Path) -> None:
    runs = run_job(make_job(tmp_path, audio, warm_runs=0), BackendBundle(FakeBackend(), None))

    assert runs[0].run.mlx_memory.peak.status == "unavailable"


def test_timed_backend_delegates_and_records_failed_inference() -> None:
    clock = iter([1.0, 2.0, 5.0, 7.0]).__next__
    inner = FakeBackend()
    timed = TimedBackend(inner, clock)
    timed.prepare()

    assert (timed.name, timed.model_id) == ("fake", "fake/model@test")
    assert (timed.prepare_seconds, timed.prepared_at) == (1.0, 2.0)

    class Failing(FakeBackend):
        def transcribe(
            self, audio_path: Path, options: TranscriptionOptions
        ) -> BackendTranscription:
            raise InferenceError("failed")

    failing = TimedBackend(Failing(), iter([1.0, 4.0]).__next__)
    with pytest.raises(InferenceError):
        failing.transcribe(Path("x.wav"), TranscriptionOptions())
    assert (failing.inference_started, failing.inference_ended) == (1.0, 4.0)


def test_peak_rss_is_reported_in_bytes_on_both_platforms() -> None:
    assert peak_rss_bytes("linux") == peak_rss_bytes("darwin") * 1024


def test_mlx_memory_reader_uses_the_mlx_allocator_api() -> None:
    calls: list[object] = []
    core = SimpleNamespace(
        reset_peak_memory=lambda: calls.append("reset"),
        get_active_memory=lambda: 1,
        get_peak_memory=lambda: 2,
        get_cache_memory=lambda: 3,
        set_cache_limit=lambda limit: calls.append(limit),
    )
    reader = MlxMemoryReader(core)  # type: ignore[arg-type]
    reader.reset_peak()
    reader.set_cache_limit(512)

    assert reader.snapshot() == (1, 2, 3)
    assert calls == ["reset", 512]


def test_mlx_factory_uses_the_production_backend_on_the_verified_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = make_snapshot(tmp_path)
    core = SimpleNamespace()
    monkeypatch.setattr(mlx_backend, "is_supported_platform", lambda: True)
    monkeypatch.setitem(sys.modules, "mlx_whisper", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlx", SimpleNamespace(core=core))
    monkeypatch.setitem(sys.modules, "mlx.core", core)

    bundle = worker.mlx_backend_factory(snapshot_dir(tmp_path, model))

    assert isinstance(bundle.backend, mlx_backend.MlxWhisperBackend)
    assert bundle.backend.model_id == "local:" + model.revision
    assert isinstance(bundle.memory, MlxMemoryReader)
    # The production default cache limit must not apply inside the benchmark worker.
    assert bundle.backend.provenance.mlx_cache_limit_mib is None


def test_mlx_factory_backend_never_changes_the_mlx_cache_limit(
    tmp_path: Path, fake_mlx: FakeMlxWhisper, fake_core: FakeMlxCore
) -> None:
    """Benchmark behaviour is unchanged: only the job's experiment option sets a limit."""
    model = make_snapshot(tmp_path)
    bundle = worker.mlx_backend_factory(snapshot_dir(tmp_path, model))

    bundle.backend.transcribe(write_wav(tmp_path / "a.wav"), TranscriptionOptions())

    assert len(fake_mlx.calls) == 1
    assert fake_core.calls == []
    assert fake_core.limit == INITIAL_MLX_CACHE_LIMIT


def test_factory_references_must_be_callable() -> None:
    assert load_factory(FAKE_FACTORY).__name__ == "fake_factory"
    with pytest.raises(TypeError, match="not callable"):
        load_factory("tests.benchmark_support:NOT_CALLABLE")


# --- Integrity gate and failures -------------------------------------------------------------


def test_execute_verifies_then_runs_and_applies_the_cache_limit_experiment(
    tmp_path: Path, audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = FakeMemory()
    monkeypatch.setattr(
        worker, "load_factory", lambda reference: lambda path: BackendBundle(FakeBackend(), memory)
    )
    job = make_job(tmp_path, audio, mlx_cache_limit_bytes=0)

    result = execute(job, NetworkGuard())

    assert result.status == "completed"
    assert result.verified is not None
    assert result.verified.storage_bytes > 0
    assert result.mlx_cache_limit_applied
    assert memory.limits == [0]
    assert len(result.runs) == 2


def test_cache_limit_is_not_applied_without_mlx(tmp_path: Path, audio: Path) -> None:
    job = make_job(
        tmp_path,
        audio,
        mlx_cache_limit_bytes=0,
        backend_factory="tests.benchmark_support:network_factory",
        warm_runs=0,
    )
    # network_factory has no memory reader; its backend also attempts a connection.
    guard = NetworkGuard()
    guard.install()
    try:
        result = execute(job, guard)
    finally:
        guard.uninstall()

    assert result.status == "failed"
    assert not result.mlx_cache_limit_applied
    assert result.network_attempts == ("socket.create_connection",)


def test_integrity_failure_stops_before_loading(tmp_path: Path, audio: Path) -> None:
    job = make_job(tmp_path, audio, backend_factory="tests.benchmark_support:broken_factory")
    (snapshot_dir(job.cache_dir, job.model) / "weights.npz").resolve().write_bytes(b"x" * 35)

    result = execute(job, NetworkGuard())

    assert (result.status, result.error_kind) == ("failed", "integrity")
    assert result.verified is None
    assert "SHA-256" in (result.detail or "")


def test_missing_model_is_reported(tmp_path: Path, audio: Path) -> None:
    job = make_job(tmp_path, audio, cache_dir=tmp_path / "empty-cache")

    result = execute(job, NetworkGuard())

    assert (result.status, result.error_kind) == ("failed", "model_not_available")


def test_processing_errors_name_files_only(tmp_path: Path, audio: Path) -> None:
    job = make_job(tmp_path, audio, audio_path=tmp_path / "missing.flac")

    result = execute(job, NetworkGuard())

    assert (result.status, result.error_kind) == ("failed", "processing")
    assert "missing.flac" in (result.detail or "")
    assert str(tmp_path) not in (result.detail or "")
    assert result.verified is not None


def test_unexpected_errors_are_reported_by_type_only(tmp_path: Path, audio: Path) -> None:
    job = make_job(tmp_path, audio, backend_factory="tests.benchmark_support:broken_factory")

    result = execute(job, NetworkGuard())

    assert (result.status, result.error_kind) == ("failed", "unexpected")
    assert result.detail == "RuntimeError (see worker stderr)"


def test_a_swallowed_network_attempt_still_fails_the_job(
    tmp_path: Path, audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = NetworkGuard()
    guard.attempts.append("socket.getaddrinfo")

    result = execute(make_job(tmp_path, audio, warm_runs=0), guard)

    assert (result.status, result.detail) == ("failed", "network access was attempted")
    assert result.network_attempts == ("socket.getaddrinfo",)


# --- Offline enforcement ---------------------------------------------------------------------


@pytest.mark.security
def test_network_guard_blocks_internet_but_not_local_sockets() -> None:
    before = (socket.socket.connect, socket.getaddrinfo)
    guard = NetworkGuard()
    guard.install()
    try:
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
            pytest.raises(OSError, match="blocked during benchmarks"),
        ):
            sock.connect(("127.0.0.1", 9))
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
            pytest.raises(OSError, match="blocked during benchmarks"),
        ):
            sock.connect_ex(("127.0.0.1", 9))
        with pytest.raises(OSError, match="blocked during benchmarks"):
            socket.getaddrinfo("example.invalid", 443)
        left, right = socket.socketpair(socket.AF_UNIX)  # local IPC stays allowed
        left.close()
        right.close()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local:
            assert local.connect_ex("no-such-benchmark.sock") != 0  # reaches the real call
    finally:
        guard.uninstall()

    assert guard.attempts == ["socket.connect", "socket.connect_ex", "socket.getaddrinfo"]
    assert (socket.socket.connect, socket.getaddrinfo) == before


def test_phase_that_did_not_run_has_no_duration() -> None:
    assert worker._seconds(None, 2.0).status == "unavailable"
    assert worker._seconds(1.0, None).note == "phase did not run"
    assert worker._seconds(1.0, 2.5).value == 1.5


@pytest.mark.security
def test_offline_variables_are_set() -> None:
    environment: dict[str, str] = {}
    guard = enforce_offline(environment)
    guard.uninstall()

    assert environment == OFFLINE_ENVIRONMENT


# --- Entry point -----------------------------------------------------------------------------


def test_main_runs_a_job_offline_and_writes_the_result(
    tmp_path: Path, audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in OFFLINE_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    job = make_job(tmp_path, audio, warm_runs=0)
    job_path = tmp_path / "job.json"
    job_path.write_text(job.model_dump_json())
    before = socket.getaddrinfo

    assert worker.main([str(job_path)]) == 0

    result = WorkerResult.model_validate_json(job.result_path.read_text())
    assert result.status == "completed"
    assert len(result.runs) == 1
    assert socket.getaddrinfo is before  # guard removed
    assert not list(tmp_path.glob(".*.partial"))


def test_main_reports_failures_and_usage(
    tmp_path: Path, audio: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in OFFLINE_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    job = make_job(tmp_path, audio, cache_dir=tmp_path / "empty")
    job_path = tmp_path / "job.json"
    job_path.write_text(job.model_dump_json())

    assert worker.main([str(job_path)]) == worker.EXIT_FAILED
    assert worker.main([]) == 2
    assert "usage" in capsys.readouterr().err
    assert os.environ["HF_HUB_OFFLINE"] == "1"
