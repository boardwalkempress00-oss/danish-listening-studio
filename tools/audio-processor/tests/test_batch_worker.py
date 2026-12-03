"""The batch stage worker: stage execution, failure reporting and the offline guard."""

import types
from pathlib import Path
from typing import Any

import pytest

from audio_processor import batch_worker
from audio_processor.batch_worker import StageJob, StageResult, execute, main
from audio_processor.errors import InferenceError, TranscriptContractError
from audio_processor.marian_backend import MarianTranslationBackend
from audio_processor.mlx_backend import MlxWhisperBackend
from audio_processor.public_transcript import dumps, loads
from audio_processor.timestamps import TimestampStatus
from tests.translation_support import FakeTranslator, minimal_transcript


def job(tmp_path: Path, stage: str = "translate", **changes: Any) -> StageJob:
    source = tmp_path / "input.json"
    if not source.exists():
        source.write_text(dumps(minimal_transcript()))
    return StageJob(
        stage=stage,  # type: ignore[arg-type]
        input_path=source,
        output_path=tmp_path / "output.json",
        result_path=tmp_path / "result.json",
        **changes,
    )


def test_translate_stage_writes_a_validated_bilingual_transcript(tmp_path: Path) -> None:
    backend = FakeTranslator()

    result = batch_worker.run_translate(job(tmp_path), lambda _: backend)

    written = loads((tmp_path / "output.json").read_bytes())
    assert written.segments[2].translations["en"].text == "EN(Godmorgen.)"
    assert backend.prepared == 1
    assert (result.status, result.segments_translated) == ("completed", 2)
    assert result.model is not None
    assert (result.model.backend, result.model.model) == ("fake-translator", backend.model_id)


def test_transcribe_stage_uses_the_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, Path, str | None]] = []

    def pipeline(source: Path, target: Path, backend: object, *, transcript_id: str | None) -> Any:
        calls.append((source, target, transcript_id))
        return types.SimpleNamespace(
            transcript=minimal_transcript(),
            timestamp_status=TimestampStatus.VALID_WITH_WARNINGS,
            timestamp_warnings=1,
        )

    backend = types.SimpleNamespace(
        name="mlx-whisper", provenance=types.SimpleNamespace(integrity="verified")
    )
    monkeypatch.setattr(batch_worker, "transcribe_to_file", pipeline)
    stage = job(tmp_path, "transcribe", transcript_id="3f2b8c1e-6d4a-5b9e-8c7d-1a2b3c4d5e6f")

    result = batch_worker.run_transcribe(stage, lambda _: backend)  # type: ignore[arg-type,return-value]

    assert calls == [(stage.input_path, stage.output_path, stage.transcript_id)]
    assert result.model is not None
    assert (result.model.model, result.model.integrity) == (
        "mlx-community/whisper-small-mlx",
        "verified",
    )
    assert (result.timestamp_status, result.timestamp_warnings) == ("valid_with_warnings", 1)


def test_backend_factories_follow_the_job(tmp_path: Path) -> None:
    stage = job(
        tmp_path,
        "transcribe",
        model="small",
        mlx_cache_limit_mib=2048,
        translation_device="cpu",
        translation_model_path=tmp_path / "opus",
    )

    whisper = batch_worker._transcription_backend(stage)
    translator = batch_worker._translation_backend(stage)

    assert isinstance(whisper, MlxWhisperBackend)
    assert whisper.provenance.alias == "small"
    assert whisper.provenance.mlx_cache_limit_mib == 2048
    assert isinstance(translator, MarianTranslationBackend)
    assert translator.model_id == "local:opus"


@pytest.mark.parametrize(
    ("error", "error_type", "message"),
    [
        (InferenceError("MLX Whisper inference failed: RuntimeError."), "InferenceError", "MLX"),
        (PermissionError("/Users/someone/private"), "PermissionError", "I/O error"),
    ],
)
def test_processing_errors_become_failed_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, error_type: str, message: str
) -> None:
    def fail(_: StageJob) -> StageResult:
        raise error

    monkeypatch.setattr(batch_worker, "run_translate", fail)

    result = execute(job(tmp_path))

    assert (result.status, result.error_type) == ("failed", error_type)
    assert (result.message or "").startswith(message)
    assert "/Users/" not in (result.message or "")


def test_execute_dispatches_transcription(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expected = StageResult(stage="transcribe", status="completed", processing_seconds=0.0)
    monkeypatch.setattr(batch_worker, "run_transcribe", lambda _: expected)

    assert execute(job(tmp_path, "transcribe")) is expected


class FakeGuard:
    def __init__(self, attempts: list[str]) -> None:
        self.attempts = attempts
        self.uninstalled = False

    def uninstall(self) -> None:
        self.uninstalled = True


def _run_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, attempts: list[str]
) -> tuple[int, StageResult, FakeGuard]:
    stage = job(tmp_path)
    job_path = tmp_path / "job.json"
    job_path.write_text(stage.model_dump_json())
    guard = FakeGuard(attempts)

    def fake_execute(received: StageJob) -> StageResult:
        received.output_path.write_text("{}")
        return StageResult(stage="translate", status=status, processing_seconds=0.0)  # type: ignore[arg-type]

    monkeypatch.setattr(batch_worker, "enforce_offline", lambda: guard)
    monkeypatch.setattr(batch_worker, "execute", fake_execute)
    code = main([str(job_path)])
    return code, StageResult.model_validate_json(stage.result_path.read_bytes()), guard


def test_main_writes_the_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, result, guard = _run_main(tmp_path, monkeypatch, "completed", [])

    assert (code, result.status, guard.uninstalled) == (0, "completed", True)


def test_main_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, result, _ = _run_main(tmp_path, monkeypatch, "failed", [])

    assert (code, result.status) == (1, "failed")


@pytest.mark.security
def test_network_access_discards_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, result, _ = _run_main(tmp_path, monkeypatch, "completed", ["connect example.org:443"])

    assert (code, result.status, result.error_type) == (1, "failed", "NetworkAccessAttempt")
    assert result.network_attempts == 1
    assert not (tmp_path / "output.json").exists()


def test_main_requires_one_job_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_translate_stage_checks_the_written_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tamper(path: Path, data: bytes, *, validate: Any) -> None:
        validate(dumps(minimal_transcript()).encode())

    monkeypatch.setattr(batch_worker, "write_new_file", tamper)

    with pytest.raises(TranscriptContractError, match="does not match"):
        batch_worker.run_translate(job(tmp_path), lambda _: FakeTranslator())
