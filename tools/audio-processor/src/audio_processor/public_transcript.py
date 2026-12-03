"""Public transcript data contract, version 1 (Python implementation).

The canonical, language-independent definition is the JSON Schema in
``packages/shared/schemas/transcript.v1.schema.json``. These Pydantic models implement
the same contract plus the relational invariants that JSON Schema cannot express
(ordering, containment, overlap and duration limits, sequential identifiers). Automated
contract tests keep the two in step.

These public models are deliberately separate from the internal transcription models:

- only normalized, validated segments are exported (via ``playback_segments()``);
- internal diagnostics are never exported, including Whisper decoding-window metrics
  (``avg_logprob``, ``no_speech_probability``, ``compression_ratio``, ``temperature``),
  timestamp reports and normalization actions, and local paths.
"""

import json
import re
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    Strict,
    StringConstraints,
    ValidationError,
    model_validator,
)

from audio_processor.errors import TranscriptContractError, UnsupportedSchemaVersionError
from audio_processor.transcript import contains_speech_text
from audio_processor.transcription import TranscriptionResult

#: Version written by this implementation.
SCHEMA_VERSION = "1.0.0"
#: Highest (major, minor) this reader accepts; any patch of an accepted minor is accepted.
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 0

#: Contract limits for relational invariants (fixed for schema 1.x).
MAX_OVERLAP_MS = 50
MAX_END_OVERSHOOT_MS = 500

#: Patterns shared verbatim with the JSON Schema (checked by contract tests).
SCHEMA_VERSION_PATTERN = r"^1\.0\.(0|[1-9][0-9]*)$"
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
LANGUAGE_PATTERN = r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$"
BACKEND_PATTERN = r"^[a-z0-9][a-z0-9.-]{0,63}$"
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$"
REVISION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$"

#: Namespace for transcript identifiers derived from content (UUID version 5).
TRANSCRIPT_ID_NAMESPACE = uuid.UUID("6f1e2c3a-9b7d-5e4f-8a1b-2c3d4e5f6a7b")

# Scalars are strict: integers reject "1", 1.0 and true; strings reject numbers. Arrays are
# accepted and stored as immutable tuples.
Milliseconds = Annotated[int, Strict(), Field(ge=0)]
StrictText = Annotated[str, Strict()]
NonEmptyText = Annotated[str, Strict(), StringConstraints(min_length=1)]
LanguageCode = Annotated[str, Strict(), StringConstraints(pattern=LANGUAGE_PATTERN)]
WordProbability = Annotated[float, Strict(), Field(ge=0.0, le=1.0, allow_inf_nan=False)]

_CLOSED = ConfigDict(frozen=True, extra="forbid")


class PublicTranslation(BaseModel):
    """A translation of one segment. Reserved for the translation step; not yet produced."""

    model_config = _CLOSED

    text: NonEmptyText


class PublicWord(BaseModel):
    """A recognised word with its timing in integer milliseconds."""

    model_config = _CLOSED

    text: NonEmptyText
    start_ms: Milliseconds
    end_ms: Milliseconds
    probability: WordProbability | None = Field(
        description="Model confidence in [0, 1], or null if the backend provides none. "
        "Not measured accuracy.",
    )


class PublicSegment(BaseModel):
    """A timed segment (roughly a phrase or sentence)."""

    model_config = _CLOSED

    id: Annotated[int, Strict(), Field(ge=0)]
    start_ms: Milliseconds
    end_ms: Milliseconds
    text: StrictText
    words: tuple[PublicWord, ...]
    translations: dict[LanguageCode, PublicTranslation]


class TranscriptionInfo(BaseModel):
    """Which recognition backend and model produced the transcript."""

    model_config = _CLOSED

    backend: Annotated[str, Strict(), StringConstraints(pattern=BACKEND_PATTERN)]
    model: Annotated[str, Strict(), StringConstraints(pattern=MODEL_PATTERN)]
    model_revision: Annotated[str, Strict(), StringConstraints(pattern=REVISION_PATTERN)] | None


class PublicTranscript(BaseModel):
    """Root document of the public transcript contract, schema version 1."""

    model_config = _CLOSED

    schema_version: Annotated[str, Strict(), StringConstraints(pattern=SCHEMA_VERSION_PATTERN)]
    transcript_id: Annotated[str, Strict(), StringConstraints(pattern=UUID_PATTERN)]
    language: LanguageCode
    duration_ms: Annotated[int, Strict(), Field(ge=1)]
    transcription: TranscriptionInfo
    segments: tuple[PublicSegment, ...]

    @model_validator(mode="after")
    def _relational_invariants(self) -> Self:
        problems = _relational_problems(self)
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _relational_problems(doc: PublicTranscript) -> list[str]:
    """Invariants JSON Schema cannot express. Returns human-readable violations."""
    problems: list[str] = []
    limit = doc.duration_ms + MAX_END_OVERSHOOT_MS
    previous_segment: PublicSegment | None = None
    previous_word: PublicWord | None = None
    for position, segment in enumerate(doc.segments):
        where = f"segment {position}"
        if segment.id != position:
            problems.append(f"{where}: id {segment.id} must equal its position {position}")
        if segment.end_ms < segment.start_ms:
            problems.append(f"{where}: end_ms before start_ms")
        if segment.end_ms > limit:
            problems.append(f"{where}: ends more than {MAX_END_OVERSHOOT_MS} ms after duration_ms")
        if previous_segment is not None:
            problems.extend(
                _order_problems(
                    previous_segment.start_ms, previous_segment.end_ms, segment.start_ms, where
                )
            )
        previous_segment = segment
        if not segment.words and contains_speech_text(segment.text):
            problems.append(f"{where}: speech text without word timestamps")
        for language in segment.translations:
            if language == doc.language:
                problems.append(f"{where}: translation key '{language}' equals the source language")
        for index, word in enumerate(segment.words):
            here = f"{where} word {index}"
            if word.end_ms < word.start_ms:
                problems.append(f"{here}: end_ms before start_ms")
            if word.start_ms < segment.start_ms or word.end_ms > segment.end_ms:
                problems.append(f"{here}: outside its segment")
            if previous_word is not None:
                problems.extend(
                    _order_problems(
                        previous_word.start_ms, previous_word.end_ms, word.start_ms, here
                    )
                )
            previous_word = word
    return problems


def _order_problems(previous_start: int, previous_end: int, start: int, where: str) -> list[str]:
    if start < previous_start:
        return [f"{where}: starts before the previous item"]
    if previous_end - start > MAX_OVERLAP_MS:
        return [f"{where}: overlaps the previous item by more than {MAX_OVERLAP_MS} ms"]
    return []


# --- Conversion -----------------------------------------------------------------------------


def seconds_to_ms(seconds: float) -> int:
    """Convert seconds to integer milliseconds, rounding half up.

    The value is taken from its shortest round-tripping decimal form (``repr``) before
    scaling, so binary floating-point noise does not affect the result: ``24.060000000000002``
    gives 24060 and ``1.0005`` gives 1001. Monotonic: ``a <= b`` implies
    ``seconds_to_ms(a) <= seconds_to_ms(b)``.
    """
    value = Decimal(repr(float(seconds)))
    if not value.is_finite() or value < 0:
        raise TranscriptContractError(f"Cannot convert {seconds!r} seconds to milliseconds.")
    return int((value * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def export_transcript(
    result: TranscriptionResult, *, transcript_id: uuid.UUID | str | None = None
) -> PublicTranscript:
    """Convert a validated transcription result into the public contract.

    Segments come from ``result.playback_segments()``, so export fails closed with
    ``TimestampValidationError`` when timestamp errors remain. The identifier is the
    caller's if given; otherwise a UUID version 5 derived from the exported content, so
    exporting the same transcript again gives the same identifier.

    Raises:
        TimestampValidationError: The timestamps are not usable for playback.
        TranscriptContractError: The converted data violates the public contract.
    """
    segments = result.playback_segments()
    model, revision = split_model_id(result.model)
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "language": result.language,
        "duration_ms": seconds_to_ms(result.audio_duration_seconds),
        "transcription": {"backend": result.backend, "model": model, "model_revision": revision},
        "segments": [
            {
                "id": position,
                "start_ms": seconds_to_ms(segment.start),
                "end_ms": seconds_to_ms(segment.end),
                "text": segment.text,
                "words": [
                    {
                        "text": word.text,
                        "start_ms": seconds_to_ms(word.start),
                        "end_ms": seconds_to_ms(word.end),
                        "probability": word.probability,
                    }
                    for word in segment.words
                ],
                "translations": {},
            }
            for position, segment in enumerate(segments)
        ],
    }
    if transcript_id is None:
        identifier = uuid.uuid5(TRANSCRIPT_ID_NAMESPACE, _canonical_json(body))
    else:
        try:
            identifier = uuid.UUID(str(transcript_id))
        except ValueError as error:
            raise TranscriptContractError(f"Invalid transcript_id: {transcript_id!r}") from error
    return _validate({**body, "transcript_id": str(identifier)}, "Export")


def split_model_id(model_id: str) -> tuple[str, str | None]:
    """``owner/name@revision`` -> (``owner/name``, ``revision``); others have no revision."""
    model, separator, revision = model_id.rpartition("@")
    return (model, revision) if separator and model else (model_id, None)


def check_transcription_info(backend: str, model_id: str) -> TranscriptionInfo:
    """Check that a backend name and model identifier are valid public contract values.

    Lets callers reject an unusable configuration (for example a local model directory
    whose name contains spaces) before running a long transcription.

    Raises:
        TranscriptContractError: The values cannot appear in a public transcript.
    """
    model, revision = split_model_id(model_id)
    try:
        return TranscriptionInfo.model_validate(
            {"backend": backend, "model": model, "model_revision": revision}
        )
    except ValidationError as error:
        fields = ", ".join(sorted({str(item["loc"][0]) for item in error.errors()}))
        raise TranscriptContractError(
            f"Backend or model identifier cannot be used in a transcript ({fields}): use ASCII "
            "letters, digits, '.', '_', '-' (and '/', ':' in model identifiers)."
        ) from error


# --- Serialization --------------------------------------------------------------------------


def dumps(transcript: PublicTranscript) -> str:
    """Deterministic JSON: sorted keys, 2-space indent, UTF-8 text, trailing newline."""
    return _canonical_json(transcript.model_dump(mode="json"), indent=2) + "\n"


def loads(document: str | bytes) -> PublicTranscript:
    """Parse and validate a transcript document.

    Raises:
        UnsupportedSchemaVersionError: Missing, malformed or unsupported ``schema_version``.
        TranscriptContractError: Invalid JSON, non-standard numbers (NaN, Infinity) or any
            contract violation.
    """
    try:
        data = json.loads(document, parse_constant=_reject_constant)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
        raise TranscriptContractError(f"Transcript is not valid standard JSON: {error}") from error
    if not isinstance(data, dict):
        raise TranscriptContractError("Transcript document must be a JSON object.")
    check_schema_version(data.get("schema_version"))
    return _validate(data, "Transcript")


def check_schema_version(version: object) -> None:
    """Accept ``1.0.x``; reject other majors and newer minors with a clear message."""
    if not isinstance(version, str):
        raise UnsupportedSchemaVersionError("Transcript has no schema_version string.")
    match = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version)
    if match is None:
        raise UnsupportedSchemaVersionError(f"Malformed schema_version '{version[:40]}'.")
    major, minor = int(match[1]), int(match[2])
    if major != SUPPORTED_MAJOR or minor > SUPPORTED_MINOR:
        raise UnsupportedSchemaVersionError(
            f"Transcript schema_version {version} is not supported; this reader supports "
            f"{SUPPORTED_MAJOR}.0 to {SUPPORTED_MAJOR}.{SUPPORTED_MINOR} (any patch)."
        )


def validate_data(data: dict[str, Any], label: str = "Transcript") -> PublicTranscript:
    """Validate an already-parsed document (schema rules and relational invariants).

    Raises:
        UnsupportedSchemaVersionError, TranscriptContractError: As for :func:`loads`.
    """
    check_schema_version(data.get("schema_version"))
    return _validate(data, label)


def _validate(data: dict[str, Any], label: str) -> PublicTranscript:
    try:
        return PublicTranscript.model_validate(data)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'document'}: {item['msg']}"
            for item in error.errors()[:10]
        )
        raise TranscriptContractError(
            f"{label} violates the transcript contract: {problems}"
        ) from error


def _canonical_json(data: Any, indent: int | None = None) -> str:
    separators = None if indent else (",", ":")
    return json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        indent=indent,
        separators=separators,
    )


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON number {name} is not allowed")
