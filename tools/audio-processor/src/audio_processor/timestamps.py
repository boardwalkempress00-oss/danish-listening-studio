"""Backend-independent timestamp validation and normalization.

Two separate, pure steps operate on a :class:`BackendTranscription`:

- :func:`validate_timestamps` checks relational invariants and returns a structured
  :class:`TimestampReport`. It never changes data.
- :func:`normalize_timestamps` applies the single permitted correction (see below),
  re-validates the result and returns a :class:`TimestampAnalysis` holding the raw
  report, every normalization action (applied or declined), and the normalized
  transcription, or ``None`` if errors remain.

Per-value invariants (finite, non-negative, end >= start, probability in [0, 1]) are type
invariants of :mod:`audio_processor.transcript` and cannot reach this module violated.

Normalization policy. The **only** permitted change is to expand a segment boundary so
that it contains one of its own words, when:

1. the word lies outside the segment by at most ``boundary_tolerance_seconds``;
2. the expanded segment would not overlap the previous or next segment; and
3. the expanded segment would not end after the processed audio duration.

Word timestamps are never changed. Nothing is clamped, reordered, discarded or invented.
Normalizing an already-normalized transcription changes nothing (idempotent), and the
same input always gives the same output (deterministic).
"""

import math
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from audio_processor.errors import TimestampValidationError
from audio_processor.transcript import BackendTranscription, TranscribedWord, TranscriptSegment

Tolerance = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]


class TimestampPolicy(BaseModel):
    """Configurable tolerances, in seconds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    boundary_tolerance_seconds: Tolerance = Field(
        default=0.25,
        description="Max distance a word may lie outside its segment for the segment "
        "boundary to be expanded to include it",
    )
    duration_tolerance_seconds: Tolerance = Field(
        default=0.5,
        description="Max amount a timestamp may exceed the processed audio duration and "
        "still count as a warning rather than an error",
    )
    overlap_tolerance_seconds: Tolerance = Field(
        default=0.05,
        description="Max overlap between consecutive words or segments that counts as a "
        "warning rather than an error (2.5x Whisper's 0.02 s timestamp resolution)",
    )


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class IssueCode(StrEnum):
    NO_SPEECH = "no_speech"
    TEXT_WITHOUT_SEGMENTS = "text_without_segments"
    SEGMENT_OUT_OF_ORDER = "segment_out_of_order"
    SEGMENT_OVERLAP = "segment_overlap"
    MINOR_SEGMENT_OVERLAP = "minor_segment_overlap"
    WORD_OUT_OF_ORDER = "word_out_of_order"
    WORD_OVERLAP = "word_overlap"
    MINOR_WORD_OVERLAP = "minor_word_overlap"
    WORD_OUTSIDE_SEGMENT = "word_outside_segment"
    SEGMENT_MISSING_WORDS = "segment_missing_words"
    NON_SPEECH_SEGMENT = "non_speech_segment"
    ZERO_DURATION_WORD = "zero_duration_word"
    ZERO_DURATION_SEGMENT = "zero_duration_segment"
    BEYOND_AUDIO_DURATION = "beyond_audio_duration"
    MINOR_BEYOND_AUDIO_DURATION = "minor_beyond_audio_duration"


SEVERITY: dict[IssueCode, Severity] = {
    IssueCode.NO_SPEECH: Severity.INFO,
    IssueCode.TEXT_WITHOUT_SEGMENTS: Severity.ERROR,
    IssueCode.SEGMENT_OUT_OF_ORDER: Severity.ERROR,
    IssueCode.SEGMENT_OVERLAP: Severity.ERROR,
    IssueCode.MINOR_SEGMENT_OVERLAP: Severity.WARNING,
    IssueCode.WORD_OUT_OF_ORDER: Severity.ERROR,
    IssueCode.WORD_OVERLAP: Severity.ERROR,
    IssueCode.MINOR_WORD_OVERLAP: Severity.WARNING,
    IssueCode.WORD_OUTSIDE_SEGMENT: Severity.ERROR,
    IssueCode.SEGMENT_MISSING_WORDS: Severity.ERROR,
    IssueCode.NON_SPEECH_SEGMENT: Severity.WARNING,
    IssueCode.ZERO_DURATION_WORD: Severity.WARNING,
    IssueCode.ZERO_DURATION_SEGMENT: Severity.WARNING,
    IssueCode.BEYOND_AUDIO_DURATION: Severity.ERROR,
    IssueCode.MINOR_BEYOND_AUDIO_DURATION: Severity.WARNING,
}


class TimestampIssue(BaseModel):
    """One structured validation finding. Positions are 0-based list positions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: IssueCode
    severity: Severity
    message: str
    segment: int | None = None
    word: int | None = Field(default=None, description="Position within the segment")
    seconds: float | None = Field(default=None, description="Size of the discrepancy")


class TimestampStatus(StrEnum):
    VALID = "valid"
    VALID_WITH_WARNINGS = "valid_with_warnings"
    NO_SPEECH = "no_speech"
    INVALID = "invalid"


class TimestampReport(BaseModel):
    """All findings for one transcription, in deterministic order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issues: tuple[TimestampIssue, ...] = ()

    @property
    def errors(self) -> tuple[TimestampIssue, ...]:
        return tuple(i for i in self.issues if i.severity is Severity.ERROR)

    @property
    def warnings(self) -> tuple[TimestampIssue, ...]:
        return tuple(i for i in self.issues if i.severity is Severity.WARNING)

    @property
    def status(self) -> TimestampStatus:
        if self.errors:
            return TimestampStatus.INVALID
        if any(i.code is IssueCode.NO_SPEECH for i in self.issues):
            return TimestampStatus.NO_SPEECH
        if self.warnings:
            return TimestampStatus.VALID_WITH_WARNINGS
        return TimestampStatus.VALID


ActionKind = Literal["expand_segment_start", "expand_segment_end"]
ActionReason = Literal[
    "within_boundary_tolerance",
    "exceeds_boundary_tolerance",
    "would_overlap_previous_segment",
    "would_overlap_next_segment",
    "would_exceed_audio_duration",
]


class NormalizationAction(BaseModel):
    """A boundary expansion that was applied, or considered and declined."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ActionKind
    applied: bool
    reason: ActionReason
    segment: int
    original_seconds: float
    proposed_seconds: float
    discrepancy_seconds: float


class TimestampAnalysis(BaseModel):
    """Raw diagnostics, normalization actions and the normalized transcription."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: TimestampPolicy
    audio_duration_seconds: float
    raw_report: TimestampReport
    actions: tuple[NormalizationAction, ...]
    normalized_report: TimestampReport
    normalized: BackendTranscription | None = Field(
        description="None when errors remain after normalization"
    )

    @property
    def status(self) -> TimestampStatus:
        return self.normalized_report.status

    def require_normalized(self) -> BackendTranscription:
        """Return the normalized transcription or raise if timestamps are unusable."""
        if self.normalized is None:
            summary = "; ".join(issue.message for issue in self.normalized_report.errors[:5])
            raise TimestampValidationError(
                f"Timestamps are not usable for synchronized playback "
                f"({len(self.normalized_report.errors)} error(s)): {summary}"
            )
        return self.normalized


# --- Validation -----------------------------------------------------------------------------


def validate_timestamps(
    transcription: BackendTranscription,
    audio_duration_seconds: float,
    policy: TimestampPolicy | None = None,
) -> TimestampReport:
    """Check relational timestamp invariants. Pure: never changes ``transcription``."""
    policy = policy or TimestampPolicy()
    _check_duration(audio_duration_seconds)
    issues: list[TimestampIssue] = []

    if not transcription.segments:
        if _has_speech(transcription.text):
            issues.append(
                _issue(
                    IssueCode.TEXT_WITHOUT_SEGMENTS,
                    "Transcript text is present but there are no timed segments.",
                )
            )
        else:
            issues.append(
                _issue(IssueCode.NO_SPEECH, "No speech was recognised (empty transcript).")
            )
        return TimestampReport(issues=tuple(issues))

    previous_segment: TranscriptSegment | None = None
    previous_word: TranscribedWord | None = None
    for s, segment in enumerate(transcription.segments):
        if segment.end == segment.start:
            issues.append(
                _issue(
                    IssueCode.ZERO_DURATION_SEGMENT,
                    f"Segment {s} has zero duration at {segment.start:.3f} s.",
                    s,
                )
            )
        issues.extend(
            _beyond_duration(segment.end, audio_duration_seconds, policy, f"Segment {s}", s)
        )
        if previous_segment is not None:
            issues.extend(
                _ordering(
                    previous_segment.start,
                    previous_segment.end,
                    segment.start,
                    policy,
                    f"Segment {s}",
                    s,
                    None,
                    IssueCode.SEGMENT_OUT_OF_ORDER,
                    IssueCode.SEGMENT_OVERLAP,
                    IssueCode.MINOR_SEGMENT_OVERLAP,
                )
            )
        previous_segment = segment

        if not segment.words:
            if _has_speech(segment.text):
                issues.append(
                    _issue(
                        IssueCode.SEGMENT_MISSING_WORDS,
                        f"Segment {s} has text but no word timestamps.",
                        s,
                    )
                )
            else:
                issues.append(
                    _issue(
                        IssueCode.NON_SPEECH_SEGMENT,
                        f"Segment {s} has no words and no speech text.",
                        s,
                    )
                )

        for w, word in enumerate(segment.words):
            label = f"Word {w} of segment {s} ('{word.text}')"
            if word.end == word.start:
                issues.append(
                    _issue(
                        IssueCode.ZERO_DURATION_WORD,
                        f"{label} has zero duration at {word.start:.3f} s.",
                        s,
                        w,
                    )
                )
            outside = max(segment.start - word.start, word.end - segment.end)
            if outside > 0:
                issues.append(
                    _issue(
                        IssueCode.WORD_OUTSIDE_SEGMENT,
                        f"{label} at {word.start:.3f}-{word.end:.3f} s lies "
                        f"{outside:.3f} s outside its segment "
                        f"{segment.start:.3f}-{segment.end:.3f} s.",
                        s,
                        w,
                        outside,
                    )
                )
            issues.extend(_beyond_duration(word.end, audio_duration_seconds, policy, label, s, w))
            if previous_word is not None:
                issues.extend(
                    _ordering(
                        previous_word.start,
                        previous_word.end,
                        word.start,
                        policy,
                        label,
                        s,
                        w,
                        IssueCode.WORD_OUT_OF_ORDER,
                        IssueCode.WORD_OVERLAP,
                        IssueCode.MINOR_WORD_OVERLAP,
                    )
                )
            previous_word = word

    return TimestampReport(issues=tuple(issues))


def _check_duration(audio_duration_seconds: float) -> None:
    if not math.isfinite(audio_duration_seconds) or audio_duration_seconds <= 0:
        raise ValueError("audio_duration_seconds must be a finite positive number")


def _has_speech(text: str) -> bool:
    return any(character.isalnum() for character in text)


def _issue(
    code: IssueCode,
    message: str,
    segment: int | None = None,
    word: int | None = None,
    seconds: float | None = None,
) -> TimestampIssue:
    return TimestampIssue(
        code=code,
        severity=SEVERITY[code],
        message=message,
        segment=segment,
        word=word,
        seconds=seconds,
    )


def _beyond_duration(
    end: float, duration: float, policy: TimestampPolicy, label: str, s: int, w: int | None = None
) -> list[TimestampIssue]:
    excess = end - duration
    if excess <= 0:
        return []
    code = (
        IssueCode.MINOR_BEYOND_AUDIO_DURATION
        if excess <= policy.duration_tolerance_seconds
        else IssueCode.BEYOND_AUDIO_DURATION
    )
    return [
        _issue(
            code,
            f"{label} ends at {end:.3f} s, {excess:.3f} s after the audio ends ({duration:.3f} s).",
            s,
            w,
            excess,
        )
    ]


def _ordering(
    previous_start: float,
    previous_end: float,
    start: float,
    policy: TimestampPolicy,
    label: str,
    s: int,
    w: int | None,
    out_of_order: IssueCode,
    overlap: IssueCode,
    minor_overlap: IssueCode,
) -> list[TimestampIssue]:
    if start < previous_start:
        return [
            _issue(
                out_of_order,
                f"{label} starts at {start:.3f} s, before the previous one "
                f"({previous_start:.3f} s).",
                s,
                w,
                previous_start - start,
            )
        ]
    amount = previous_end - start
    if amount <= 0:
        return []
    code = minor_overlap if amount <= policy.overlap_tolerance_seconds else overlap
    return [_issue(code, f"{label} overlaps the previous one by {amount:.3f} s.", s, w, amount)]


# --- Normalization --------------------------------------------------------------------------


def normalize_timestamps(
    transcription: BackendTranscription,
    audio_duration_seconds: float,
    policy: TimestampPolicy | None = None,
) -> TimestampAnalysis:
    """Validate, apply the permitted boundary expansions, and re-validate.

    The input is not mutated. The normalized transcription is ``None`` if any error
    remains; the raw report and every action are kept for diagnostics.
    """
    policy = policy or TimestampPolicy()
    raw_report = validate_timestamps(transcription, audio_duration_seconds, policy)

    segments = list(transcription.segments)
    actions: list[NormalizationAction] = []
    reason: ActionReason
    for s, segment in enumerate(segments):
        if not segment.words:
            continue
        start, end = segment.start, segment.end
        earliest = min(word.start for word in segment.words)
        latest = max(word.end for word in segment.words)

        if earliest < start:
            previous_end = segments[s - 1].end if s > 0 else None
            if start - earliest > policy.boundary_tolerance_seconds:
                reason = "exceeds_boundary_tolerance"
            elif previous_end is not None and earliest < previous_end:
                reason = "would_overlap_previous_segment"
            else:
                reason = "within_boundary_tolerance"
            applied = reason == "within_boundary_tolerance"
            actions.append(
                NormalizationAction(
                    kind="expand_segment_start",
                    applied=applied,
                    reason=reason,
                    segment=s,
                    original_seconds=start,
                    proposed_seconds=earliest,
                    discrepancy_seconds=start - earliest,
                )
            )
            if applied:
                start = earliest

        if latest > end:
            next_start = segments[s + 1].start if s + 1 < len(segments) else None
            if latest - end > policy.boundary_tolerance_seconds:
                reason = "exceeds_boundary_tolerance"
            elif next_start is not None and latest > next_start:
                reason = "would_overlap_next_segment"
            elif latest > audio_duration_seconds:
                reason = "would_exceed_audio_duration"
            else:
                reason = "within_boundary_tolerance"
            applied = reason == "within_boundary_tolerance"
            actions.append(
                NormalizationAction(
                    kind="expand_segment_end",
                    applied=applied,
                    reason=reason,
                    segment=s,
                    original_seconds=end,
                    proposed_seconds=latest,
                    discrepancy_seconds=latest - end,
                )
            )
            if applied:
                end = latest

        if (start, end) != (segment.start, segment.end):
            segments[s] = TranscriptSegment.model_validate(
                {**segment.model_dump(), "start": start, "end": end}
            )

    candidate = BackendTranscription.model_validate(
        {**transcription.model_dump(), "segments": [seg.model_dump() for seg in segments]}
    )
    normalized_report = validate_timestamps(candidate, audio_duration_seconds, policy)
    return TimestampAnalysis(
        policy=policy,
        audio_duration_seconds=audio_duration_seconds,
        raw_report=raw_report,
        actions=tuple(actions),
        normalized_report=normalized_report,
        normalized=None if normalized_report.errors else candidate,
    )
