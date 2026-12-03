"""Child process for one batch stage: ``python -m audio_processor.batch_worker JOB.json``.

A stage reads its input, writes exactly one new file (a private staging path chosen by the
batch runner) and a result JSON. It never publishes into the lesson directory: the runner
validates the staged file and publishes it atomically. Running each model stage in its own
process lets the runner stop it safely under memory stress and returns all model memory to
the system when the stage ends.

Stages:

- ``transcribe``: Danish audio to a public transcript (Whisper, offline), reusing
  :func:`audio_processor.pipeline.transcribe_to_file`.
- ``translate``: Danish public transcript to the same transcript with English segment
  translations, reusing :func:`audio_processor.translation.translate_transcript`.

The process runs offline: Hugging Face offline variables are set and Python-level network
access is blocked and recorded; any attempt fails the stage.
"""

import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from audio_processor.benchmark.worker import enforce_offline
from audio_processor.errors import AudioProcessingError, TranscriptContractError
from audio_processor.marian_backend import MarianTranslationBackend
from audio_processor.mlx_backend import MlxWhisperBackend
from audio_processor.pipeline import transcribe_to_file
from audio_processor.public_transcript import dumps, loads
from audio_processor.safe_output import write_new_file
from audio_processor.translation import TranslationBackend, translate_transcript

Stage = Literal["transcribe", "translate"]
EXIT_FAILED = 1


class StageJob(BaseModel):
    """Instructions for one stage, written by the batch runner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: Stage
    input_path: Path
    output_path: Path
    result_path: Path
    transcript_id: str | None = None
    # Transcription
    model: str | None = None
    model_revision: str | None = None
    model_path: Path | None = None
    mlx_cache_limit_mib: int | None = 1024
    # Translation
    translation_model_path: Path | None = None
    translation_device: Literal["auto", "cpu", "mps"] = "auto"


class ModelRecord(BaseModel):
    """Which model a stage used (identifiers only, never local paths)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    revision: str | None = None
    integrity: str | None = None
    device: str | None = None


class StageResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: Stage
    status: Literal["completed", "failed"]
    error_type: str | None = None
    message: str | None = None
    processing_seconds: float = Field(ge=0)
    model: ModelRecord | None = None
    timestamp_status: str | None = None
    timestamp_warnings: NonNegativeInt | None = None
    segments_translated: NonNegativeInt | None = None
    network_attempts: NonNegativeInt = 0


def _transcription_backend(job: StageJob) -> MlxWhisperBackend:
    return MlxWhisperBackend(
        job.model,
        revision=job.model_revision,
        model_path=job.model_path,
        mlx_cache_limit_mib=job.mlx_cache_limit_mib,
    )


def _translation_backend(job: StageJob) -> TranslationBackend:
    return MarianTranslationBackend(
        model_path=job.translation_model_path, device=job.translation_device
    )


def run_transcribe(
    job: StageJob, backend_factory: Callable[[StageJob], MlxWhisperBackend] = _transcription_backend
) -> StageResult:
    started = time.perf_counter()
    backend = backend_factory(job)
    outcome = transcribe_to_file(
        job.input_path, job.output_path, backend, transcript_id=job.transcript_id
    )
    provenance = backend.provenance
    return StageResult(
        stage="transcribe",
        status="completed",
        processing_seconds=time.perf_counter() - started,
        model=ModelRecord(
            backend=backend.name,
            model=outcome.transcript.transcription.model,
            revision=outcome.transcript.transcription.model_revision,
            integrity=provenance.integrity,
        ),
        timestamp_status=outcome.timestamp_status.value,
        timestamp_warnings=outcome.timestamp_warnings,
    )


def run_translate(
    job: StageJob, backend_factory: Callable[[StageJob], TranslationBackend] = _translation_backend
) -> StageResult:
    started = time.perf_counter()
    source = loads(job.input_path.read_bytes())
    backend = backend_factory(job)
    backend.prepare()
    translated, outcome = translate_transcript(source, backend)

    def verify(written: bytes) -> None:
        if loads(written) != translated:
            raise TranscriptContractError("Written transcript does not match the translation.")

    write_new_file(job.output_path, dumps(translated).encode("utf-8"), validate=verify)
    return StageResult(
        stage="translate",
        status="completed",
        processing_seconds=time.perf_counter() - started,
        model=ModelRecord(
            backend=backend.name,
            model=getattr(backend, "model_repo", backend.model_id),
            revision=getattr(backend, "model_revision", None),
            integrity=getattr(backend, "integrity", None),
            device=getattr(backend, "device", None),
        ),
        segments_translated=outcome.segments_translated,
    )


def execute(job: StageJob) -> StageResult:
    """Run the stage; convert processing errors into a failed result (type and message)."""
    started = time.perf_counter()
    try:
        if job.stage == "transcribe":
            return run_transcribe(job)
        return run_translate(job)
    except (AudioProcessingError, OSError) as error:
        message = str(error) if isinstance(error, AudioProcessingError) else "I/O error"
        return StageResult(
            stage=job.stage,
            status="failed",
            error_type=type(error).__name__,
            message=message[:500],
            processing_seconds=time.perf_counter() - started,
        )


def write_result(result: StageResult, path: Path) -> None:
    write_new_file(path, result.model_dump_json(indent=2).encode("utf-8"))


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("usage: python -m audio_processor.batch_worker <job.json>", file=sys.stderr)
        return 2
    guard = enforce_offline()
    try:
        job = StageJob.model_validate_json(Path(arguments[0]).read_text(encoding="utf-8"))
        result = execute(job)
        if guard.attempts:
            job.output_path.unlink(missing_ok=True)
            result = result.model_copy(
                update={
                    "status": "failed",
                    "error_type": "NetworkAccessAttempt",
                    "message": "The stage attempted network access; output discarded.",
                    "network_attempts": len(guard.attempts),
                }
            )
        write_result(result, job.result_path)
    finally:
        guard.uninstall()
    return 0 if result.status == "completed" else EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess tests
    sys.exit(main())
