"""Batch processing: many Danish audio files into bilingual lessons, safely and idempotently.

Output layout (``OUTPUT_DIR`` must be outside the repository or ignored by Git)::

    OUTPUT_DIR/
      lessons/<lesson_id>/<profile fingerprint>/
        transcript.da.json   Danish transcript (stage 1, kept so a failed translation resumes)
        transcript.json      final transcript: Danish with English segment translations
        manifest.json        written last; its presence marks the lesson complete
      reports/batch-<UTC time>-<id>.json
      .staging/              private per-stage work files, removed after each stage
      .batch.lock

Identity and idempotency come from the **input**, not the output: ``lesson_id`` is derived
from the SHA-256 of the audio bytes, and the transcript identifier is a UUID derived from it.
Outputs are further keyed by the fingerprint of the **processing profile** (pipeline
version, resolved models and output-affecting settings), so a run with another model or
configuration never reuses outputs produced under a different one. A completed lesson is
skipped on later runs with the same profile (after checking its transcript hash), the same
recording under two names is processed once, and a run that was stopped resumes from the
last completed stage. Existing files are never overwritten. Because Whisper output can
differ between processes, comparing outputs would not be a reliable identity; the input hash
is.

Every model stage runs in a supervised child process (:mod:`audio_processor.batch_worker`)
under the production resource guard (:mod:`audio_processor.resources`). A resource stop ends
the batch (later files would meet the same conditions); other failures are recorded and the
batch continues. A stage whose process crashes is retried once.
"""

import contextlib
import fcntl
import hashlib
import json
import secrets
import shutil
import sys
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, ValidationError

from audio_processor import __version__
from audio_processor.batch_worker import ModelRecord, Stage, StageJob, StageResult
from audio_processor.benchmark.system import run_command
from audio_processor.errors import (
    AudioProcessingError,
    InputFileError,
    OutputFileError,
    ResourceLimitError,
)
from audio_processor.marian_backend import BACKEND_NAME as MARIAN_BACKEND
from audio_processor.marian_backend import (
    DEFAULT_MAX_NEW_TOKENS,
    DEFAULT_NUM_BEAMS,
    TRANSLATION_MODEL,
    MarianTranslationBackend,
    offline_environment,
)
from audio_processor.mlx_backend import MlxWhisperBackend
from audio_processor.preprocessing import SUPPORTED_EXTENSIONS, probe_audio
from audio_processor.public_transcript import PublicTranscript, loads
from audio_processor.resources import (
    INTERRUPTED,
    ResourceGuard,
    ResourceSummary,
    StageOutcome,
    supervise,
)
from audio_processor.safe_output import publish_without_overwrite, write_new_file
from audio_processor.transcript import contains_speech_text
from audio_processor.translation import TARGET_LANGUAGE

MANIFEST_VERSION: Literal[1] = 1
REPORT_VERSION: Literal[1] = 1
LESSONS_DIR = "lessons"
REPORTS_DIR = "reports"
STAGING_DIR = ".staging"
LOCK_NAME = ".batch.lock"
DANISH_FILE = "transcript.da.json"
FINAL_FILE = "transcript.json"
MANIFEST_FILE = "manifest.json"
#: Namespace of transcript identifiers derived from the audio content hash (UUID version 5).
LESSON_ID_NAMESPACE = uuid.UUID("0b4d0c1e-58a3-5e0a-9d55-6a3c1f2b7e41")
LESSON_ID_HEX = 32
PROFILE_FINGERPRINT_HEX = 16
#: Quality heuristics (warnings only; they never fail a lesson).
LONG_GAP_MS = 10_000
SPARSE_SEGMENT_MIN_MS = 8_000
SPARSE_WORDS_PER_SECOND = 0.5
#: Stage timeouts: a floor plus a multiple of the audio duration.
TIMEOUT_FLOOR_SECONDS = 600.0
TRANSCRIBE_TIMEOUT_FACTOR = 1.0
TRANSLATE_TIMEOUT_FACTOR = 0.5
MAX_ATTEMPTS = 2
_CHUNK = 1024 * 1024

#: Bump when a change to the processing code changes its output, so old outputs are not reused.
PIPELINE_VERSION = 1

FileStatus = Literal["completed", "skipped", "failed", "stopped", "not_started"]


# --- Models -----------------------------------------------------------------------------------


class Gap(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    after_segment: int | None = Field(description="Segment before the gap; None at the start.")
    start_ms: NonNegativeInt
    gap_ms: NonNegativeInt


class SparseSegment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    segment: NonNegativeInt
    duration_ms: NonNegativeInt
    words: NonNegativeInt


class QualityReport(BaseModel):
    """Heuristic warnings about possible omissions and unhighlightable words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    segments: NonNegativeInt
    words: NonNegativeInt
    zero_duration_words: NonNegativeInt
    long_gaps: tuple[Gap, ...]
    sparse_segments: tuple[SparseSegment, ...]
    copied_translations: NonNegativeInt = 0

    @property
    def warnings(self) -> list[str]:
        result = []
        if self.long_gaps:
            result.append(f"{len(self.long_gaps)} gap(s) of 10 s or more without speech")
        if self.sparse_segments:
            result.append(
                f"{len(self.sparse_segments)} long segment(s) with very few words "
                "(possible omitted speech)"
            )
        if self.zero_duration_words:
            result.append(f"{self.zero_duration_words} zero-duration word(s)")
        if self.copied_translations:
            result.append(
                f"{self.copied_translations} translation(s) identical to the Danish text "
                "(possibly untranslated)"
            )
        return result


class AudioRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: NonNegativeInt
    file_name: str
    duration_seconds: float = Field(ge=0)


class TranscriptionProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str = Field(description="owner/name@revision, or local:<directory name>.")


class TranslationProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    target_language: str
    num_beams: int
    max_new_tokens: int


class ProcessingProfile(BaseModel):
    """Everything that determines a lesson's outputs, apart from the audio itself.

    Deliberately excluded: the MLX cache limit and the translation device, which do not
    change what is computed, and file names. Local model directories are identified by
    name only (they are reported as unverified).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile_version: Literal[1] = 1
    pipeline_version: int = PIPELINE_VERSION
    transcription: TranscriptionProfile
    translation: TranslationProfile | None

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:PROFILE_FINGERPRINT_HEX]


class LessonManifest(BaseModel):
    """Processing record of one completed lesson (private; no paths, no transcript text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest_version: Literal[1] = MANIFEST_VERSION
    lesson_id: str
    transcript_id: str
    created_at: str
    processor_version: str
    audio: AudioRecord
    profile: ProcessingProfile
    profile_fingerprint: str
    transcript_file: str
    transcript_sha256: str
    transcription: ModelRecord
    translation: ModelRecord | None
    target_languages: tuple[str, ...]
    quality: QualityReport


class StageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Stage
    status: Literal["completed", "reused", "failed", "stopped"]
    attempts: NonNegativeInt = 0
    wall_seconds: float | None = None
    error_type: str | None = None
    message: str | None = None
    resources: ResourceSummary | None = None


class FileResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_name: str
    status: FileStatus
    lesson_id: str | None = None
    audio_sha256: str | None = None
    profile_fingerprint: str | None = None
    reason: str | None = None
    stages: list[StageRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BatchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_version: Literal[1] = REPORT_VERSION
    batch_id: str
    started_at: str
    finished_at: str | None = None
    processor_version: str = __version__
    status: Literal["running", "completed", "completed_with_failures", "stopped"] = "running"
    stop_reason: str | None = None
    stop_detail: str | None = None
    translate: bool
    profile: ProcessingProfile | None = None
    profile_fingerprint: str | None = None
    files: list[FileResult] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(("completed", "skipped", "failed", "stopped", "not_started"), 0)
        for item in self.files:
            counts[item.status] += 1
        return counts


@dataclass(frozen=True)
class BatchOptions:
    output_dir: Path
    translate: bool = True
    model: str | None = None
    model_revision: str | None = None
    model_path: Path | None = None
    mlx_cache_limit_mib: int | None = 1024
    translation_model_path: Path | None = None
    translation_device: Literal["auto", "cpu", "mps"] = "auto"


# --- Helpers ----------------------------------------------------------------------------------


def discover_inputs(paths: Sequence[Path], *, recursive: bool = False) -> list[Path]:
    """Supported audio files from files and directories, sorted, without duplicates.

    Hidden files are ignored. Raises ``InputFileError`` for a missing path.
    """
    found: dict[Path, None] = {}
    for path in paths:
        if path.is_file():
            if path.suffix.lower() in SUPPORTED_EXTENSIONS:
                found[path] = None
            continue
        if not path.is_dir():
            raise InputFileError(f"Input does not exist: {path.name}")
        pattern = path.rglob("*") if recursive else path.iterdir()
        for candidate in sorted(pattern):
            if (
                candidate.is_file()
                and not candidate.name.startswith(".")
                and candidate.suffix.lower() in SUPPORTED_EXTENSIONS
            ):
                found[candidate] = None
    return sorted(found, key=lambda item: (item.name.lower(), str(item)))


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def lesson_identity(audio_sha256: str) -> tuple[str, str]:
    """``(lesson_id, transcript_id)`` derived from the audio content hash."""
    return audio_sha256[:LESSON_ID_HEX], str(
        uuid.uuid5(LESSON_ID_NAMESPACE, f"audio-sha256:{audio_sha256}")
    )


def assess_quality(transcript: PublicTranscript) -> QualityReport:
    """Heuristics for silent failure modes (warnings, never errors).

    - Long gaps between segments, or at the start or end, may be omitted speech (or music).
    - Long segments with very few words are how the suspected Whisper Medium omission on
      long audio appeared (about 25 s replaced by 2 words).
    - Zero-duration words cannot be highlighted for any visible time.
    - An English text equal to the Danish text may mean the model copied its input.
    """
    gaps: list[Gap] = []
    previous_end, previous_index = 0, None
    for segment in transcript.segments:
        if segment.start_ms - previous_end >= LONG_GAP_MS:
            gaps.append(
                Gap(
                    after_segment=previous_index,
                    start_ms=previous_end,
                    gap_ms=segment.start_ms - previous_end,
                )
            )
        previous_end, previous_index = max(previous_end, segment.end_ms), segment.id
    if transcript.duration_ms - previous_end >= LONG_GAP_MS:
        gaps.append(
            Gap(
                after_segment=previous_index,
                start_ms=previous_end,
                gap_ms=transcript.duration_ms - previous_end,
            )
        )
    sparse = [
        SparseSegment(segment=s.id, duration_ms=s.end_ms - s.start_ms, words=len(s.words))
        for s in transcript.segments
        if s.end_ms - s.start_ms >= SPARSE_SEGMENT_MIN_MS
        and len(s.words) < SPARSE_WORDS_PER_SECOND * (s.end_ms - s.start_ms) / 1000
    ]
    words = [word for segment in transcript.segments for word in segment.words]
    return QualityReport(
        segments=len(transcript.segments),
        words=len(words),
        zero_duration_words=sum(word.start_ms == word.end_ms for word in words),
        long_gaps=tuple(gaps),
        sparse_segments=tuple(sparse),
        copied_translations=sum(
            _comparable(translation.text) == _comparable(segment.text)
            for segment in transcript.segments
            for translation in segment.translations.values()
            if any(character.isalpha() for character in segment.text)
        ),
    )


def _check_completed_lesson(
    manifest: LessonManifest, lesson_dir: Path, lesson_id: str, profile: ProcessingProfile
) -> None:
    """Refuse a completed lesson whose record does not match this run or its own files."""
    if (
        manifest.lesson_id != lesson_id
        or manifest.profile_fingerprint != profile.fingerprint
        or manifest.profile != profile
    ):
        raise OutputFileError(
            f"Lesson {lesson_id}: {MANIFEST_FILE} does not match this audio and processing "
            "profile; inspect it manually."
        )
    final = lesson_dir / manifest.transcript_file
    if manifest.transcript_file != FINAL_FILE or not final.is_file():
        raise OutputFileError(f"Lesson {lesson_id}: {FINAL_FILE} is missing; inspect it manually.")
    if sha256_of(final) != manifest.transcript_sha256:
        raise OutputFileError(
            f"Lesson {lesson_id}: {FINAL_FILE} was modified after completion; inspect it manually."
        )


def _missing_translation(document: PublicTranscript) -> bool:
    return any(
        contains_speech_text(segment.text) and TARGET_LANGUAGE not in segment.translations
        for segment in document.segments
    )


def _comparable(text: str) -> str:
    return " ".join("".join(c for c in text.casefold() if c.isalnum() or c.isspace()).split())


def processing_profile(options: BatchOptions) -> ProcessingProfile:
    """The processing profile of ``options``. Loads nothing; validates the model options.

    Raises:
        BackendConfigurationError: Invalid or incompatible model options.
    """
    whisper = MlxWhisperBackend(
        options.model,
        revision=options.model_revision,
        model_path=options.model_path,
        mlx_cache_limit_mib=options.mlx_cache_limit_mib,
    )
    translation = None
    if options.translate:
        marian = MarianTranslationBackend(
            model_path=options.translation_model_path, device=options.translation_device
        )
        translation = TranslationProfile(
            backend=marian.name,
            model=marian.model_id,
            target_language=marian.target_language,
            num_beams=DEFAULT_NUM_BEAMS,
            max_new_tokens=DEFAULT_MAX_NEW_TOKENS,
        )
    return ProcessingProfile(
        transcription=TranscriptionProfile(backend=whisper.name, model=whisper.model_id),
        translation=translation,
    )


def check_output_location(output_dir: Path, runner: Callable[[Sequence[str]], str | None]) -> None:
    """Refuse an output directory inside a Git work tree unless Git ignores it."""
    git = shutil.which("git")
    if git is None:
        raise OutputFileError("Git is not available, so ignore rules cannot be verified.")
    top = runner([git, "-C", str(output_dir), "rev-parse", "--show-toplevel"])
    if top is None:
        return
    probe = output_dir.absolute() / LESSONS_DIR / "probe" / FINAL_FILE
    if runner([git, "-C", top, "check-ignore", "--quiet", str(probe)]) is None:
        raise OutputFileError(
            f"Output directory {output_dir.name}/ is inside the repository but not ignored by "
            "Git. Use data/transcripts/ (ignored) so private transcripts are never committed."
        )


@contextlib.contextmanager
def exclusive_lock(output_dir: Path) -> Iterator[None]:
    with (output_dir / LOCK_NAME).open("a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OutputFileError(
                "Another batch is already running on this output directory."
            ) from error
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_manifest(path: Path) -> LessonManifest | None:
    try:
        return LessonManifest.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError):
        return None


def worker_command(job_path: Path) -> list[str]:
    return [sys.executable, "-m", "audio_processor.batch_worker", str(job_path)]


def timeout_for(stage: Stage, duration_seconds: float) -> float:
    factor = TRANSCRIBE_TIMEOUT_FACTOR if stage == "transcribe" else TRANSLATE_TIMEOUT_FACTOR
    return TIMEOUT_FLOOR_SECONDS + factor * duration_seconds


# --- Runner -----------------------------------------------------------------------------------


class BatchStoppedError(Exception):
    """A resource limit or interruption stopped the batch."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass
class BatchRunner:
    options: BatchOptions
    guard: ResourceGuard = field(default_factory=ResourceGuard)
    command_factory: Callable[[Path], list[str]] = worker_command
    duration_probe: Callable[[Path], float] = lambda path: probe_audio(path).duration_seconds
    progress: Callable[[str], None] = lambda message: None
    command_runner: Callable[[Sequence[str]], str | None] = run_command
    _staging_root: Path | None = None
    _profile: ProcessingProfile | None = None

    @property
    def output_dir(self) -> Path:
        return self.options.output_dir

    def run(self, inputs: Sequence[Path]) -> tuple[BatchReport, Path]:
        """Process ``inputs`` and write the batch report. Returns the report and its path.

        Raises:
            OutputFileError: Unusable output directory, or another batch holds the lock.
            ResourceLimitError: Memory cannot be monitored at all.
        """
        if not self.output_dir.is_dir():
            raise OutputFileError(f"Output directory {self.output_dir.name}/ does not exist.")
        check_output_location(self.output_dir, self.command_runner)
        self._profile = processing_profile(self.options)
        report = BatchReport(
            batch_id=secrets.token_hex(4),
            started_at=_now(),
            translate=self.options.translate,
            profile=self._profile,
            profile_fingerprint=self._profile.fingerprint,
        )
        with exclusive_lock(self.output_dir):
            for name in (LESSONS_DIR, REPORTS_DIR, STAGING_DIR):
                (self.output_dir / name).mkdir(exist_ok=True)
            self._staging_root = self.output_dir / STAGING_DIR / report.batch_id
            self._staging_root.mkdir()
            try:
                self.guard.start_session()
                self._run_files(inputs, report)
            finally:
                shutil.rmtree(self._staging_root, ignore_errors=True)
            report.finished_at = _now()
            if report.status == "running":
                failed = any(item.status == "failed" for item in report.files)
                report.status = "completed_with_failures" if failed else "completed"
            path = self._write_report(report)
        return report, path

    def _run_files(self, inputs: Sequence[Path], report: BatchReport) -> None:
        seen: dict[str, str] = {}
        for index, path in enumerate(inputs):
            if report.status == "stopped":
                report.files.append(FileResult(input_name=path.name, status="not_started"))
                continue
            self.progress(f"[{index + 1}/{len(inputs)}] {path.name}")
            result = FileResult(input_name=path.name, status="failed")
            report.files.append(result)
            try:
                self._process_file(path, result, seen)
            except BatchStoppedError as stop:
                result.status, result.reason = "stopped", stop.reason
                report.status, report.stop_reason, report.stop_detail = (
                    "stopped",
                    stop.reason,
                    stop.detail,
                )
                self.progress(f"  stopped: {stop.detail}")
            except KeyboardInterrupt:
                result.status, result.reason = "stopped", INTERRUPTED
                report.status, report.stop_reason = "stopped", INTERRUPTED
                report.stop_detail = "interrupted by the operator"
            except AudioProcessingError as error:
                result.status, result.reason = "failed", f"{type(error).__name__}: {error}"[:500]
                self.progress(f"  failed: {result.reason}")

    def _process_file(self, path: Path, result: FileResult, seen: dict[str, str]) -> None:
        if not path.is_file():
            raise OutputFileError(f"Input disappeared: {path.name}")
        audio_sha256 = sha256_of(path)
        lesson_id, transcript_id = lesson_identity(audio_sha256)
        result.audio_sha256, result.lesson_id = audio_sha256, lesson_id
        if audio_sha256 in seen:
            result.status = "skipped"
            result.reason = f"same audio as {seen[audio_sha256]} in this batch"
            return
        seen[audio_sha256] = path.name
        profile = self._require_profile()
        fingerprint = profile.fingerprint
        result.profile_fingerprint = fingerprint
        lesson_dir = self.output_dir / LESSONS_DIR / lesson_id / fingerprint
        manifest_path = lesson_dir / MANIFEST_FILE
        if manifest_path.exists():
            manifest = _read_manifest(manifest_path)
            if manifest is None:
                raise OutputFileError(
                    f"Lesson {lesson_id} has an unreadable {MANIFEST_FILE}; inspect it manually."
                )
            _check_completed_lesson(manifest, lesson_dir, lesson_id, profile)
            result.status, result.reason = "skipped", "already completed"
            result.warnings = manifest.quality.warnings
            self.progress("  skipped: already completed")
            return
        lesson_dir.mkdir(parents=True, exist_ok=True)
        duration = self.duration_probe(path)

        danish = lesson_dir / DANISH_FILE
        transcription = self._ensure_stage(
            "transcribe",
            source=path,
            target=danish,
            duration=duration,
            result=result,
            extra={"transcript_id": transcript_id},
        )
        danish_doc = loads(danish.read_bytes())
        if danish_doc.transcript_id != transcript_id:
            raise OutputFileError(
                f"{DANISH_FILE} of lesson {lesson_id} does not belong to this audio; "
                "inspect it manually."
            )

        final = lesson_dir / FINAL_FILE
        translation: ModelRecord | None = None
        if self.options.translate:
            translation = self._ensure_stage(
                "translate", source=danish, target=final, duration=duration, result=result
            )
        elif not final.exists():
            write_new_file(final, danish.read_bytes(), validate=_validate_transcript)
        final_doc = loads(final.read_bytes())
        if final_doc.transcript_id != transcript_id:
            raise OutputFileError(f"{FINAL_FILE} of lesson {lesson_id} does not match its audio.")
        if self.options.translate and _missing_translation(final_doc):
            raise OutputFileError(
                f"{FINAL_FILE} of lesson {lesson_id} has no English translation (left by an "
                "interrupted --no-translate run). Remove it or use another output directory."
            )

        quality = assess_quality(final_doc)
        targets = sorted({key for s in final_doc.segments for key in s.translations})
        manifest = LessonManifest(
            lesson_id=lesson_id,
            transcript_id=transcript_id,
            created_at=_now(),
            processor_version=__version__,
            profile=profile,
            profile_fingerprint=fingerprint,
            audio=AudioRecord(
                sha256=audio_sha256,
                size_bytes=path.stat().st_size,
                file_name=path.name,
                duration_seconds=round(duration, 3),
            ),
            transcript_file=FINAL_FILE,
            transcript_sha256=sha256_of(final),
            transcription=transcription
            or ModelRecord(
                backend=final_doc.transcription.backend,
                model=final_doc.transcription.model,
                revision=final_doc.transcription.model_revision,
            ),
            translation=translation,
            target_languages=tuple(targets),
            quality=quality,
        )
        write_new_file(manifest_path, manifest.model_dump_json(indent=2).encode("utf-8"))
        result.status, result.warnings = "completed", quality.warnings
        for warning in quality.warnings:
            self.progress(f"  warning: {warning}")
        self.progress("  completed")

    def _ensure_stage(
        self,
        stage: Stage,
        *,
        source: Path,
        target: Path,
        duration: float,
        result: FileResult,
        extra: dict[str, str] | None = None,
    ) -> ModelRecord | None:
        """Run ``stage`` unless ``target`` already exists (then reuse it after validation)."""
        if target.exists():
            loads(target.read_bytes())  # an invalid leftover fails the file, never overwritten
            result.stages.append(StageRecord(stage=stage, status="reused"))
            self.progress(f"  {stage}: reusing existing output")
            return self._recorded_model(stage, target.parent)
        record = StageRecord(stage=stage, status="failed")
        result.stages.append(record)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            record.attempts = attempt
            self.progress(f"  {stage}: running (attempt {attempt})")
            outcome, stage_result, staged = self._run_stage(stage, source, duration, extra)
            record.wall_seconds = round(outcome.wall_seconds, 3)
            record.resources = outcome.resources
            if outcome.abort_reason is not None:
                record.status = "stopped"
                record.message = outcome.detail
                raise BatchStoppedError(
                    outcome.abort_reason, outcome.detail or outcome.abort_reason
                )
            if stage_result is not None and stage_result.status == "completed":
                loads(staged.read_bytes())
                publish_without_overwrite(staged, target)
                record.status = "completed"
                return stage_result.model
            if stage_result is not None:  # a reported failure is not retried
                record.error_type, record.message = stage_result.error_type, stage_result.message
                raise StageFailedError(
                    f"{stage} failed: {stage_result.error_type}: {stage_result.message}"
                )
            record.error_type = "WorkerCrashed"
            record.message = f"worker exited with code {outcome.exit_code} without a result"
        raise StageFailedError(f"{stage} failed: {record.message}")

    def _run_stage(
        self, stage: Stage, source: Path, duration: float, extra: dict[str, str] | None
    ) -> tuple[StageOutcome, StageResult | None, Path]:
        if self._staging_root is None:
            raise RuntimeError("BatchRunner.run() must be used to process files.")
        work = self._staging_root / f"{stage}-{secrets.token_hex(4)}"
        work.mkdir()
        staged = work / ("output.json")
        job = StageJob(
            stage=stage,
            input_path=source.absolute(),
            output_path=staged.absolute(),
            result_path=(work / "result.json").absolute(),
            model=self.options.model,
            model_revision=self.options.model_revision,
            model_path=self.options.model_path,
            mlx_cache_limit_mib=self.options.mlx_cache_limit_mib,
            translation_model_path=self.options.translation_model_path,
            translation_device=self.options.translation_device,
            **(extra or {}),
        )
        job_path = work / "job.json"
        job_path.write_text(job.model_dump_json(), encoding="utf-8")
        try:
            baseline = self.guard.preflight(self.output_dir)
        except ResourceLimitError as error:
            raise BatchStoppedError(error.reason, str(error)) from error
        outcome = supervise(
            self.command_factory(job_path),
            guard=self.guard,
            stage_baseline=baseline,
            environment=offline_environment(),
            timeout_seconds=timeout_for(stage, duration),
            log_path=work / "worker.log",
        )
        stage_result: StageResult | None = None
        with contextlib.suppress(OSError, ValidationError, ValueError):
            stage_result = StageResult.model_validate_json(job.result_path.read_bytes())
        if stage_result is not None and stage_result.status == "completed" and not staged.is_file():
            stage_result = None
        return outcome, stage_result, staged

    def _require_profile(self) -> ProcessingProfile:
        if self._profile is None:
            raise RuntimeError("BatchRunner.run() must be used to process files.")
        return self._profile

    def _recorded_model(self, stage: Stage, lesson_dir: Path) -> ModelRecord | None:
        """Model of a reused stage. The transcript records the Whisper model. A translation
        published by an interrupted earlier run used this profile's model (the directory is
        keyed by the profile), but it is not re-verified (integrity ``unknown``)."""
        if stage == "translate":
            local = self.options.translation_model_path
            return ModelRecord(
                backend=MARIAN_BACKEND,
                model=f"local:{local.name}" if local else TRANSLATION_MODEL.repo,
                revision=None if local else TRANSLATION_MODEL.revision,
                integrity="unknown",
            )
        document = loads((lesson_dir / DANISH_FILE).read_bytes())
        info = document.transcription
        return ModelRecord(backend=info.backend, model=info.model, revision=info.model_revision)

    def _write_report(self, report: BatchReport) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = self.output_dir / REPORTS_DIR / f"batch-{stamp}-{report.batch_id}.json"
        data = json.dumps(
            {**report.model_dump(mode="json"), "counts": report.counts()},
            indent=2,
            ensure_ascii=False,
        )
        write_new_file(path, data.encode("utf-8"))
        return path


def _validate_transcript(data: bytes) -> None:
    loads(data)


class StageFailedError(AudioProcessingError):
    """A stage reported a processing failure (recorded; the batch continues)."""
