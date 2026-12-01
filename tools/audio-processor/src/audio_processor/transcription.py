"""Backend-independent transcription interface and engine.

The engine preprocesses audio into a temporary mono 16 kHz PCM WAV, passes it to a
:class:`TranscriptionBackend`, validates the result and removes the temporary audio on
success and failure. Backends (such as :mod:`audio_processor.mlx_backend`) are imported
only by callers that use them, so this module has no Apple-specific dependencies.

The models here are the *internal* transcription result. The public transcript JSON
schema is defined separately in a later step.
"""

import logging
import tempfile
from pathlib import Path
from typing import Literal, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    model_validator,
)

from audio_processor.errors import (
    AudioProcessingError,
    InferenceError,
    TranscriptionOutputError,
)
from audio_processor.ffmpeg import FfmpegTools, redact_paths
from audio_processor.models import AudioMetadata
from audio_processor.preprocessing import preprocess_audio

logger = logging.getLogger(__name__)

DANISH: Literal["da"] = "da"

_Probability = float  # documented range [0, 1], enforced with Field(ge=0, le=1)


class TranscriptionOptions(BaseModel):
    """Recognition settings. Fixed to Danish transcription with word timestamps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    language: Literal["da"] = DANISH
    task: Literal["transcribe"] = "transcribe"
    word_timestamps: Literal[True] = True


class _Timed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: NonNegativeFloat = Field(description="Seconds from the start of the audio")
    end: NonNegativeFloat = Field(description="Seconds from the start of the audio")

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Self:
        if self.end < self.start:
            raise ValueError("end must not be before start")
        return self


class TranscribedWord(_Timed):
    """A recognised word with its timing and model confidence."""

    text: str
    probability: _Probability = Field(ge=0.0, le=1.0)


class TranscriptSegment(_Timed):
    """A recognised segment (roughly a phrase or sentence) and its words."""

    index: NonNegativeInt
    text: str
    words: tuple[TranscribedWord, ...] = ()
    avg_logprob: float | None = None
    no_speech_probability: _Probability | None = Field(default=None, ge=0.0, le=1.0)
    compression_ratio: float | None = None
    temperature: float | None = None


class BackendTranscription(BaseModel):
    """What a backend returns for one audio file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    language: str
    text: str
    segments: tuple[TranscriptSegment, ...]


class TranscriptionResult(BaseModel):
    """Internal transcription result for one input file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    options: TranscriptionOptions
    source_audio: AudioMetadata
    language: str
    text: str
    segments: tuple[TranscriptSegment, ...]

    @property
    def words(self) -> tuple[TranscribedWord, ...]:
        """All words in order, across segments."""
        return tuple(word for segment in self.segments for word in segment.words)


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
) -> TranscriptionResult:
    """Preprocess ``input_path`` and transcribe it with ``backend``.

    The backend is prepared first, so a missing dependency or model is reported before
    any audio is converted. Preprocessed audio is written to a private temporary
    directory (inside ``work_dir`` if given) that is always removed.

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

    logger.info(
        "audio.transcribe.completed",
        extra={
            "input_name": input_path.name,
            "backend": backend.name,
            "model": backend.model_id,
            "segments": len(transcription.segments),
        },
    )
    return TranscriptionResult(
        backend=backend.name,
        model=backend.model_id,
        options=options,
        source_audio=preprocessed.source,
        language=transcription.language,
        text=transcription.text,
        segments=transcription.segments,
    )
