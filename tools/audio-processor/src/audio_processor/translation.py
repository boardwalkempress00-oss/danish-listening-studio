"""Segment-level translation of a public transcript (backend-independent).

Each speech segment of a Danish transcript is translated on its own and the result is stored
in the segment's ``translations`` map under the target language (``"en"``), which the public
transcript contract has reserved since version 1.0.0. Nothing else changes: the Danish text,
segment and word timestamps, word probabilities, identifiers and transcription metadata are
copied unchanged, so English translations stay aligned to the Danish segments by
construction. The result is validated against the full contract again.

Segments without speech (for example ``♪``) are not translated and keep an empty map.

The translation backend is an adapter behind :class:`TranslationBackend`; the production
adapter is :class:`audio_processor.marian_backend.MarianTranslationBackend`.
"""

import time
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict, NonNegativeFloat, NonNegativeInt

from audio_processor.errors import TranslationError, TranslationOutputError
from audio_processor.public_transcript import PublicTranscript, validate_data
from audio_processor.transcript import contains_speech_text

TARGET_LANGUAGE = "en"
SOURCE_LANGUAGE = "da"
DEFAULT_BATCH_SIZE = 16


class TranslationBackend(Protocol):
    """A local translation model."""

    @property
    def name(self) -> str:
        """Backend identifier, for example ``transformers-marian``."""
        ...

    @property
    def model_id(self) -> str:
        """Model identifier: ``repo@revision`` or a local name. Never a full local path."""
        ...

    @property
    def source_language(self) -> str: ...

    @property
    def target_language(self) -> str: ...

    def prepare(self) -> None:
        """Check dependencies and load the model, offline. Raises before any work."""
        ...

    def translate(self, texts: Sequence[str]) -> list[str]:
        """Translate each text independently; returns one translation per input, in order."""
        ...


class TranslationOutcome(BaseModel):
    """What a translation run did (no transcript text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_language: str
    segments_translated: NonNegativeInt
    segments_skipped: NonNegativeInt
    processing_seconds: NonNegativeFloat


def translate_transcript(
    transcript: PublicTranscript,
    backend: TranslationBackend,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> tuple[PublicTranscript, TranslationOutcome]:
    """Return a copy of ``transcript`` with a translation of every speech segment.

    The backend must already be prepared.

    Raises:
        TranslationError: Language mismatch, or the target translation already exists.
        TranslationOutputError: The backend returned the wrong number of texts or an empty one.
        TranscriptContractError: The translated document violates the contract.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    target = backend.target_language
    if transcript.language != backend.source_language:
        raise TranslationError(
            f"Transcript language '{transcript.language}' does not match the translation "
            f"model's source language '{backend.source_language}'."
        )
    if target == transcript.language:
        raise TranslationError("Target language must differ from the transcript language.")
    if any(target in segment.translations for segment in transcript.segments):
        raise TranslationError(
            f"Transcript already contains '{target}' translations; refusing to replace them."
        )

    started = time.perf_counter()
    indices = [i for i, s in enumerate(transcript.segments) if contains_speech_text(s.text)]
    sources = [transcript.segments[i].text.strip() for i in indices]
    translations: list[str] = []
    for offset in range(0, len(sources), batch_size):
        batch = sources[offset : offset + batch_size]
        result = backend.translate(batch)
        if len(result) != len(batch):
            raise TranslationOutputError(
                f"Translation backend returned {len(result)} texts for {len(batch)} segments."
            )
        for position, text in enumerate(result):
            cleaned = text.strip() if isinstance(text, str) else ""
            if not cleaned:
                raise TranslationOutputError(
                    f"Translation backend returned an empty translation for segment "
                    f"{indices[offset + position]}."
                )
            translations.append(cleaned)

    data = transcript.model_dump(mode="json")
    for index, text in zip(indices, translations, strict=True):
        data["segments"][index]["translations"][target] = {"text": text}
    translated = validate_data(data, "Translated transcript")
    return translated, TranslationOutcome(
        target_language=target,
        segments_translated=len(indices),
        segments_skipped=len(transcript.segments) - len(indices),
        processing_seconds=time.perf_counter() - started,
    )
