"""Typed transcript models shared by backends, the timestamp layer and the engine.

Per-value timestamp invariants are enforced here, when backend output is parsed, so
malformed values cannot be represented at all:

- every timestamp is a finite number (no NaN, +inf or -inf) and is not negative;
- every ``end`` is greater than or equal to its ``start`` (zero duration is allowed);
- every word probability is a finite number between 0 and 1 inclusive.

Relational invariants (ordering, overlaps, word containment, audio duration, silence)
are checked separately by :mod:`audio_processor.timestamps`, which reports issues without
changing data. These models are internal; the public transcript schema is defined later.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

DANISH: Literal["da"] = "da"

#: A finite, non-negative number of seconds from the start of the processed audio.
Seconds = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
#: A finite model confidence between 0 and 1. Not a measure of accuracy.
Probability = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


def contains_speech_text(text: str) -> bool:
    """Whether ``text`` contains speech content (any letter or digit).

    Used to distinguish speech segments, which must have word timestamps, from
    non-speech segments such as ``♪`` or ``...``.
    """
    return any(character.isalnum() for character in text)


class TranscriptionOptions(BaseModel):
    """Recognition settings. Fixed to Danish transcription with word timestamps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    language: Literal["da"] = DANISH
    task: Literal["transcribe"] = "transcribe"
    word_timestamps: Literal[True] = True


class _Timed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: Seconds = Field(description="Seconds from the start of the processed audio")
    end: Seconds = Field(description="Seconds from the start of the processed audio")

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Self:
        if self.end < self.start:
            raise ValueError("end must not be before start")
        return self


class TranscribedWord(_Timed):
    """A recognised word with its timing and model confidence."""

    text: str
    probability: Probability


class TranscriptSegment(_Timed):
    """A recognised segment (roughly a phrase or sentence) and its words.

    ``avg_logprob``, ``no_speech_probability``, ``compression_ratio`` and ``temperature``
    are Whisper *decoding-window* metrics: they describe the 30-second window the segment
    was decoded in and repeat across segments of the same window. They are not
    per-sentence confidence.
    """

    index: NonNegativeInt
    text: str
    words: tuple[TranscribedWord, ...] = ()
    avg_logprob: float | None = None
    no_speech_probability: Probability | None = None
    compression_ratio: float | None = None
    temperature: float | None = None


class BackendTranscription(BaseModel):
    """What a backend returns for one audio file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    language: str
    text: str
    segments: tuple[TranscriptSegment, ...]

    @property
    def words(self) -> tuple[TranscribedWord, ...]:
        """All words in order, across segments."""
        return tuple(word for segment in self.segments for word in segment.words)
