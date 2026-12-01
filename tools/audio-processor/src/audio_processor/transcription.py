"""Backend-independent transcription interface and engine.

The engine preprocesses audio into a temporary mono 16 kHz PCM WAV, passes it to a
:class:`TranscriptionBackend`, validates the result and removes the temporary audio on
success and failure. Backends (such as :mod:`audio_processor.mlx_backend`) are imported
only by callers that use them, so this module has no Apple-specific dependencies.

Transcript models live in :mod:`audio_processor.transcript` (re-exported here) and
timestamp validation in :mod:`audio_processor.timestamps`. These are *internal* models;
the public transcript JSON schema is defined separately in a later step.
"""

import logging
import tempfile
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, PositiveFloat

from audio_processor.errors import (
    AudioProcessingError,
    InferenceError,
    TranscriptionOutputError,
)
from audio_processor.ffmpeg import FfmpegTools, redact_paths
from audio_processor.models import AudioMetadata
from audio_processor.preprocessing import preprocess_audio
from audio_processor.timestamps import TimestampAnalysis, TimestampPolicy, normalize_timestamps
from audio_processor.transcript import (
    DANISH,
    BackendTranscription,
    TranscribedWord,
    TranscriptionOptions,
    TranscriptSegment,
)

__all__ = [
    "DANISH",
    "BackendTranscription",
    "TranscribedWord",
    "TranscriptSegment",
    "TranscriptionBackend",
    "TranscriptionOptions",
    "TranscriptionResult",
    "transcribe_audio",
]

logger = logging.getLogger(__name__)


class TranscriptionResult(BaseModel):
    """Internal transcription result for one input file.

    ``segments`` are the **raw** AI-generated segments, kept unchanged for diagnostics.
    Timestamps for synchronized playback come from :meth:`playback_segments`, which
    returns the validated, normalized segments or raises if they are unusable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    options: TranscriptionOptions
    source_audio: AudioMetadata
    audio_duration_seconds: PositiveFloat
    language: str
    text: str
    segments: tuple[TranscriptSegment, ...]
    timestamps: TimestampAnalysis

    @property
    def words(self) -> tuple[TranscribedWord, ...]:
        """All raw words in order, across segments."""
        return tuple(word for segment in self.segments for word in segment.words)

    @property
    def normalized_segments(self) -> tuple[TranscriptSegment, ...] | None:
        """Normalized segments, or ``None`` if timestamp errors remain."""
        normalized = self.timestamps.normalized
        return None if normalized is None else normalized.segments

    def playback_segments(self) -> tuple[TranscriptSegment, ...]:
        """Normalized segments for synchronized playback.

        Raises:
            TimestampValidationError: Timestamps violate playback invariants.
        """
        return self.timestamps.require_normalized().segments


@runtime_checkable
class TranscriptionBackend(Protocol):
    """A speech recognition backend.

    ``prepare`` must check dependencies and model availability without downloading
    anything. ``transcribe`` receives a mono 16 kHz signed 16-bit PCM WAV file.
    """

    @property
    def name(self) -> str: ...

    @property
    def model_id(self) -> str: ...

    def prepare(self) -> None: ...

    def transcribe(
        self, audio_path: Path, options: TranscriptionOptions
    ) -> BackendTranscription: ...


def transcribe_audio(
    input_path: Path,
    backend: TranscriptionBackend,
    *,
    options: TranscriptionOptions | None = None,
    tools: FfmpegTools | None = None,
    work_dir: Path | None = None,
    timestamp_policy: TimestampPolicy | None = None,
) -> TranscriptionResult:
    """Preprocess ``input_path`` and transcribe it with ``backend``.

    The backend is prepared first, so a missing dependency or model is reported before
    any audio is converted. Preprocessed audio is written to a private temporary
    directory (inside ``work_dir`` if given) that is always removed.

    Timestamps are validated and normalized against the duration of the processed audio
    (see :mod:`audio_processor.timestamps`). Timestamp errors do **not** raise here, so
    the raw result and diagnostics stay available; :meth:`TranscriptionResult.playback_segments`
    raises if the timestamps are unusable.

    Raises:
        BackendUnavailableError, ModelNotAvailableError: From ``backend.prepare()``.
        InferenceError: The backend failed.
        TranscriptionOutputError: The backend output is invalid or in the wrong language.
        Any preprocessing error (see :func:`audio_processor.preprocessing.preprocess_audio`).
    """
    options = options or TranscriptionOptions()
    backend.prepare()

    with tempfile.TemporaryDirectory(prefix="audio-processor-", dir=work_dir) as temporary:
        prepared_path = Path(temporary) / "audio.16k.wav"
        preprocessed = preprocess_audio(input_path, prepared_path, tools=tools)
        try:
            transcription = backend.transcribe(prepared_path, options)
        except AudioProcessingError:
            raise
        except Exception as error:  # backend libraries raise arbitrary exception types
            detail = redact_paths(str(error), [input_path, prepared_path, Path(temporary)])
            raise InferenceError(
                f"{backend.name} failed to transcribe {input_path.name}: "
                f"{type(error).__name__}: {detail}"
            ) from error

    if transcription.language != options.language:
        raise TranscriptionOutputError(
            f"{backend.name} returned language '{transcription.language}', "
            f"expected '{options.language}'."
        )

    audio_duration = preprocessed.output.duration_seconds
    analysis = normalize_timestamps(transcription, audio_duration, timestamp_policy)

    logger.info(
        "audio.transcribe.completed",
        extra={
            "input_name": input_path.name,
            "backend": backend.name,
            "model": backend.model_id,
            "segments": len(transcription.segments),
            "timestamp_status": analysis.status.value,
            "timestamp_errors": len(analysis.normalized_report.errors),
            "timestamp_warnings": len(analysis.normalized_report.warnings),
            "normalization_actions_applied": sum(a.applied for a in analysis.actions),
        },
    )
    return TranscriptionResult(
        backend=backend.name,
        model=backend.model_id,
        options=options,
        source_audio=preprocessed.source,
        audio_duration_seconds=audio_duration,
        language=transcription.language,
        text=transcription.text,
        segments=transcription.segments,
        timestamps=analysis,
    )
