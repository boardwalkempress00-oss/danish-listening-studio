"""Tests for timestamp validation and normalization.

All transcriptions here are constructed by hand: no backend, model or AI inference is
involved, which also demonstrates that the timestamp layer is backend-independent.
"""

import json
import math
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from audio_processor.errors import TimestampValidationError, TranscriptionOutputError
from audio_processor.mlx_backend import _to_backend_transcription
from audio_processor.timestamps import (
    IssueCode,
    Severity,
    TimestampPolicy,
    TimestampStatus,
    normalize_timestamps,
    validate_timestamps,
)
from audio_processor.transcript import BackendTranscription, TranscribedWord, TranscriptSegment

Word = tuple[str, float, float] | tuple[str, float, float, float]
DURATION = 60.0


def segment(
    start: float, end: float, words: Sequence[Word] = (), text: str | None = None, index: int = 0
) -> TranscriptSegment:
    parsed = [
        TranscribedWord(text=w[0], start=w[1], end=w[2], probability=w[3] if len(w) == 4 else 0.9)
        for w in words
    ]
    return TranscriptSegment(
        index=index,
        start=start,
        end=end,
        text=text if text is not None else " ".join(w.text for w in parsed),
        words=tuple(parsed),
    )


def transcription(*segments: TranscriptSegment, text: str | None = None) -> BackendTranscription:
    return BackendTranscription(
        language="da",
        text=text if text is not None else " ".join(s.text for s in segments),
        segments=tuple(s.model_copy(update={"index": i}) for i, s in enumerate(segments)),
    )


def codes(report: Any) -> list[IssueCode]:
    return [issue.code for issue in report.issues]


VALID = transcription(
    segment(0.0, 1.0, [("Hej", 0.0, 0.4), ("verden.", 0.4, 1.0)]),
    segment(1.2, 2.0, [("Godmorgen.", 1.3, 1.9)]),
)


# --- Valid input ----------------------------------------------------------------------------


def test_valid_timestamps_pass_unchanged() -> None:
    analysis = normalize_timestamps(VALID, DURATION)

    assert analysis.raw_report.issues == ()
    assert analysis.status is TimestampStatus.VALID
    assert analysis.actions == ()
    assert analysis.normalized == VALID
    assert analysis.require_normalized() == VALID


def test_adjacent_words_and_segments_sharing_a_boundary_are_valid() -> None:
    touching = transcription(
        segment(0.0, 1.0, [("a", 0.0, 0.5), ("b", 0.5, 1.0)]),
        segment(1.0, 2.0, [("c", 1.0, 2.0)]),
    )

    assert validate_timestamps(touching, DURATION).issues == ()


# --- Per-value invariants (type level, L1) --------------------------------------------------


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf], ids=["nan", "inf", "-inf"])
@pytest.mark.parametrize("field", ["start", "end"])
def test_non_finite_timestamps_are_rejected(field: str, value: float) -> None:
    word = {"text": "x", "start": 0.0, "end": 1.0, "probability": 0.5, field: value}
    seg = {"index": 0, "text": "x", "start": 0.0, "end": 1.0, field: value}

    with pytest.raises(ValidationError):
        TranscribedWord.model_validate(word)
    with pytest.raises(ValidationError):
        TranscriptSegment.model_validate(seg)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, -0.01, 1.01])
def test_invalid_word_probabilities_are_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        TranscribedWord(text="x", start=0.0, end=1.0, probability=value)


@pytest.mark.parametrize("value", [math.nan, math.inf, -0.5, 1.5])
def test_invalid_no_speech_probability_is_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        TranscriptSegment(index=0, text="x", start=0.0, end=1.0, no_speech_probability=value)


def test_negative_timestamps_are_rejected() -> None:
    with pytest.raises(ValidationError):
        TranscribedWord(text="x", start=-0.1, end=1.0, probability=0.5)
    with pytest.raises(ValidationError):
        TranscriptSegment(index=0, text="x", start=-0.1, end=1.0)


def test_reversed_timestamps_are_rejected() -> None:
    with pytest.raises(ValidationError, match="end must not be before start"):
        TranscribedWord(text="x", start=2.0, end=1.0, probability=0.5)
    with pytest.raises(ValidationError, match="end must not be before start"):
        TranscriptSegment(index=0, text="x", start=2.0, end=1.0)


def test_non_finite_backend_output_reports_structured_locations() -> None:
    raw = {
        "text": "Hej",
        "language": "da",
        "segments": [
            {
                "id": 0,
                "start": 0.0,
                "end": 1.0,
                "text": "Hej",
                "words": [{"word": "Hej", "start": 0.0, "end": math.inf, "probability": 0.9}],
            }
        ],
    }

    with pytest.raises(TranscriptionOutputError, match=r"segments\.0\.words\.0\.end: .*finite"):
        _to_backend_transcription(raw)


# --- Ordering and overlaps ------------------------------------------------------------------


def test_out_of_order_segments_are_errors() -> None:
    data = transcription(segment(5.0, 6.0, [("b", 5.0, 6.0)]), segment(1.0, 2.0, [("a", 1.0, 2.0)]))

    analysis = normalize_timestamps(data, DURATION)

    assert IssueCode.SEGMENT_OUT_OF_ORDER in codes(analysis.raw_report)
    assert IssueCode.WORD_OUT_OF_ORDER in codes(analysis.raw_report)
    assert analysis.status is TimestampStatus.INVALID
    assert analysis.normalized is None
    # Never reordered: the raw order is preserved.
    assert [s.start for s in data.segments] == [5.0, 1.0]


def test_out_of_order_words_are_errors() -> None:
    data = transcription(segment(0.0, 2.0, [("a", 1.0, 1.5), ("b", 0.2, 0.6)]))

    report = validate_timestamps(data, DURATION)

    [issue] = report.issues
    assert issue.code is IssueCode.WORD_OUT_OF_ORDER
    assert (issue.segment, issue.word) == (0, 1)
    assert issue.seconds == pytest.approx(0.8)


@pytest.mark.parametrize(
    ("overlap", "code", "severity"),
    [
        (0.03, IssueCode.MINOR_SEGMENT_OVERLAP, Severity.WARNING),
        (0.2, IssueCode.SEGMENT_OVERLAP, Severity.ERROR),
    ],
)
def test_overlapping_segments(overlap: float, code: IssueCode, severity: Severity) -> None:
    data = transcription(
        segment(0.0, 1.0, [("a", 0.0, 0.5)]),
        segment(1.0 - overlap, 2.0, [("b", 1.5, 2.0)]),
    )

    [issue] = validate_timestamps(data, DURATION).issues

    assert (issue.code, issue.severity, issue.segment) == (code, severity, 1)
    assert issue.seconds == pytest.approx(overlap)


@pytest.mark.parametrize(
    ("overlap", "code", "status"),
    [
        (0.04, IssueCode.MINOR_WORD_OVERLAP, TimestampStatus.VALID_WITH_WARNINGS),
        (0.3, IssueCode.WORD_OVERLAP, TimestampStatus.INVALID),
    ],
)
def test_overlapping_words(overlap: float, code: IssueCode, status: TimestampStatus) -> None:
    data = transcription(segment(0.0, 2.0, [("a", 0.0, 1.0), ("b", 1.0 - overlap, 2.0)]))

    analysis = normalize_timestamps(data, DURATION)

    assert codes(analysis.raw_report) == [code]
    assert analysis.status is status
    if status is TimestampStatus.VALID_WITH_WARNINGS:
        # Minor overlaps are kept as reported; word timestamps are never modified.
        assert analysis.require_normalized().words == data.words


def test_overlap_tolerance_is_configurable() -> None:
    data = transcription(segment(0.0, 2.0, [("a", 0.0, 1.0), ("b", 0.98, 2.0)]))

    strict = validate_timestamps(data, DURATION, TimestampPolicy(overlap_tolerance_seconds=0.0))

    assert codes(strict) == [IssueCode.WORD_OVERLAP]


# --- Silence, empty transcripts and missing words -------------------------------------------


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_transcript_is_valid_silence(text: str) -> None:
    analysis = normalize_timestamps(
        BackendTranscription(language="da", text=text, segments=()), DURATION
    )

    assert codes(analysis.raw_report) == [IssueCode.NO_SPEECH]
    assert analysis.raw_report.issues[0].severity is Severity.INFO
    assert analysis.status is TimestampStatus.NO_SPEECH
    assert analysis.require_normalized().segments == ()


def test_text_without_segments_is_malformed() -> None:
    data = BackendTranscription(language="da", text="Hej verden", segments=())

    analysis = normalize_timestamps(data, DURATION)

    assert codes(analysis.raw_report) == [IssueCode.TEXT_WITHOUT_SEGMENTS]
    assert analysis.status is TimestampStatus.INVALID
    with pytest.raises(TimestampValidationError, match="no timed segments"):
        analysis.require_normalized()


def test_speech_segment_without_words_is_an_error_and_nothing_is_fabricated() -> None:
    data = transcription(segment(0.0, 2.0, text="Hej verden"))

    analysis = normalize_timestamps(data, DURATION)

    assert codes(analysis.raw_report) == [IssueCode.SEGMENT_MISSING_WORDS]
    assert analysis.normalized is None
    assert data.segments[0].words == ()


@pytest.mark.parametrize("text", ["", "♪", " ... "])
def test_non_speech_segment_without_words_is_a_warning(text: str) -> None:
    data = transcription(segment(0.0, 2.0, text=text), segment(2.0, 3.0, [("Hej", 2.1, 2.5)]))

    analysis = normalize_timestamps(data, DURATION)

    assert codes(analysis.raw_report) == [IssueCode.NON_SPEECH_SEGMENT]
    assert analysis.status is TimestampStatus.VALID_WITH_WARNINGS
    assert analysis.require_normalized().segments[0].words == ()


# --- Audio duration -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        (60.0, []),
        (60.3, [IssueCode.MINOR_BEYOND_AUDIO_DURATION, IssueCode.MINOR_BEYOND_AUDIO_DURATION]),
        (60.8, [IssueCode.BEYOND_AUDIO_DURATION, IssueCode.BEYOND_AUDIO_DURATION]),
    ],
    ids=["at-end", "within-tolerance", "beyond-tolerance"],
)
def test_audio_duration_boundary(end: float, expected: list[IssueCode]) -> None:
    data = transcription(segment(59.0, end, [("slut", 59.5, end)]))

    report = validate_timestamps(data, DURATION)

    assert codes(report) == expected  # segment end and word end are reported separately
    if expected:
        assert report.issues[0].seconds == pytest.approx(end - DURATION)


@pytest.mark.parametrize("duration", [0.0, -1.0, math.nan, math.inf])
def test_invalid_audio_duration_is_rejected(duration: float) -> None:
    with pytest.raises(ValueError, match="finite positive"):
        validate_timestamps(VALID, duration)


@pytest.mark.parametrize("value", [-0.1, math.nan, math.inf])
def test_policy_rejects_invalid_tolerances(value: float) -> None:
    with pytest.raises(ValidationError):
        TimestampPolicy(boundary_tolerance_seconds=value)


# --- Segment boundary normalization ---------------------------------------------------------


def test_observed_0_16_second_discrepancy_is_normalized() -> None:
    """Real Step 3.3B values: a word started 0.16 s before its segment."""
    data = transcription(
        segment(14.34, 23.42, [("I", 14.34, 15.02), ("Refled.", 22.86, 23.42)]),
        segment(24.22, 30.5, [("Det", 24.060000000000002, 24.44), ("med.", 30.0, 30.5)]),
    )

    analysis = normalize_timestamps(data, DURATION)

    [raw_issue] = analysis.raw_report.issues
    assert raw_issue.code is IssueCode.WORD_OUTSIDE_SEGMENT
    assert (raw_issue.segment, raw_issue.word) == (1, 0)
    assert raw_issue.seconds == pytest.approx(0.16)
    [action] = analysis.actions
    assert action.kind == "expand_segment_start"
    assert action.applied
    assert action.reason == "within_boundary_tolerance"
    assert (action.original_seconds, action.proposed_seconds) == (24.22, 24.060000000000002)
    normalized = analysis.require_normalized()
    assert normalized.segments[1].start == 24.060000000000002
    assert normalized.segments[1].end == 30.5
    assert analysis.status is TimestampStatus.VALID
    # Raw result untouched; words, text and probabilities identical.
    assert data.segments[1].start == 24.22
    assert normalized.words == data.words
    assert normalized.text == data.text


def test_minor_end_discrepancy_is_normalized() -> None:
    data = transcription(segment(0.0, 1.0, [("a", 0.2, 1.1)]), segment(2.0, 3.0, [("b", 2.0, 3.0)]))

    analysis = normalize_timestamps(data, DURATION)

    [action] = analysis.actions
    assert (action.kind, action.applied) == ("expand_segment_end", True)
    assert analysis.require_normalized().segments[0].end == 1.1


@pytest.mark.parametrize(
    ("data", "kind", "reason"),
    [
        (
            transcription(segment(2.0, 3.0, [("a", 0.8, 2.5)])),
            "expand_segment_start",
            "exceeds_boundary_tolerance",
        ),
        (
            transcription(segment(0.0, 1.0, [("a", 0.0, 2.2)])),
            "expand_segment_end",
            "exceeds_boundary_tolerance",
        ),
        (
            transcription(
                segment(0.0, 1.0, [("a", 0.0, 1.0)]), segment(1.1, 2.0, [("b", 0.95, 1.5)])
            ),
            "expand_segment_start",
            "would_overlap_previous_segment",
        ),
        (
            transcription(
                segment(0.0, 1.0, [("a", 0.5, 1.1)]), segment(1.05, 2.0, [("b", 1.2, 2.0)])
            ),
            "expand_segment_end",
            "would_overlap_next_segment",
        ),
        (
            transcription(segment(59.0, 59.9, [("slut", 59.2, 60.1)])),
            "expand_segment_end",
            "would_exceed_audio_duration",
        ),
    ],
    ids=["severe-start", "severe-end", "new-overlap-previous", "new-overlap-next", "beyond-audio"],
)
def test_expansion_is_declined_and_error_reported(
    data: BackendTranscription, kind: str, reason: str
) -> None:
    analysis = normalize_timestamps(data, DURATION)

    declined = [a for a in analysis.actions if not a.applied]
    assert [(a.kind, a.reason) for a in declined] == [(kind, reason)]
    assert IssueCode.WORD_OUTSIDE_SEGMENT in codes(analysis.normalized_report)
    assert analysis.normalized is None
    with pytest.raises(TimestampValidationError, match="outside its segment"):
        analysis.require_normalized()


@pytest.mark.parametrize(
    ("data", "index", "expected"),
    [
        # Real podcast values: a sentence-final word ending 0.62 s after its segment ...
        (
            transcription(
                segment(204.0, 208.0, [("Det", 204.0, 204.3), ("dyrt.", 207.92, 208.62)]),
                segment(208.8, 212.0, [("Men", 208.8, 209.1)]),
            ),
            0,
            (204.0, 208.62),
        ),
        # ... and a sentence-initial word starting 0.25 s before its segment.
        (
            transcription(
                segment(410.0, 421.3, [("slut.", 420.9, 421.3)]),
                segment(421.72, 432.58, [("Og", 421.47, 422.02), ("så.", 432.2, 432.58)]),
            ),
            1,
            (421.47, 432.58),
        ),
    ],
    ids=["end-0.62s", "start-0.25s"],
)
def test_observed_podcast_discrepancies_are_normalized(
    data: BackendTranscription, index: int, expected: tuple[float, float]
) -> None:
    analysis = normalize_timestamps(data, 600.0)

    assert [(a.applied, a.reason) for a in analysis.actions] == [
        (True, "within_boundary_tolerance")
    ]
    normalized = analysis.require_normalized()
    assert (normalized.segments[index].start, normalized.segments[index].end) == expected
    assert normalized.words == data.words
    assert analysis.status is TimestampStatus.VALID


def test_boundary_tolerance_is_configurable() -> None:
    data = transcription(segment(24.22, 30.5, [("Det", 24.06, 24.44)]))

    analysis = normalize_timestamps(data, DURATION, TimestampPolicy(boundary_tolerance_seconds=0.1))

    assert [a.reason for a in analysis.actions] == ["exceeds_boundary_tolerance"]
    assert analysis.status is TimestampStatus.INVALID


# --- Zero-duration words and segments -------------------------------------------------------


def test_zero_duration_word_is_a_warning_and_kept() -> None:
    data = transcription(segment(0.0, 1.0, [("og", 0.5, 0.5), ("så", 0.5, 1.0)]))

    analysis = normalize_timestamps(data, DURATION)

    [issue] = analysis.raw_report.issues
    assert (issue.code, issue.severity, issue.word) == (
        IssueCode.ZERO_DURATION_WORD,
        Severity.WARNING,
        0,
    )
    assert analysis.require_normalized().segments[0].words[0].end == 0.5


def test_zero_duration_segment_is_a_warning() -> None:
    data = transcription(segment(1.0, 1.0, [("ja", 1.0, 1.0)]))

    report = validate_timestamps(data, DURATION)

    assert codes(report) == [IssueCode.ZERO_DURATION_SEGMENT, IssueCode.ZERO_DURATION_WORD]
    assert report.status is TimestampStatus.VALID_WITH_WARNINGS


# --- Preservation, determinism, idempotency and structure -----------------------------------


NEEDS_FIX = transcription(
    segment(0.0, 1.0, [("a", 0.0, 1.0)]),
    segment(1.5, 2.5, [("b", 1.4, 2.0), ("c", 2.0, 2.6)]),
)


def test_original_result_is_not_mutated() -> None:
    before = json.dumps(NEEDS_FIX.model_dump(mode="json"), sort_keys=True)

    analysis = normalize_timestamps(NEEDS_FIX, DURATION)

    assert json.dumps(NEEDS_FIX.model_dump(mode="json"), sort_keys=True) == before
    assert analysis.normalized is not NEEDS_FIX
    assert analysis.require_normalized().segments[1].start == 1.4
    assert NEEDS_FIX.segments[1].start == 1.5


def test_normalization_is_deterministic_and_idempotent() -> None:
    first = normalize_timestamps(NEEDS_FIX, DURATION)
    second = normalize_timestamps(NEEDS_FIX, DURATION)
    again = normalize_timestamps(first.require_normalized(), DURATION)

    assert first == second
    assert len(first.actions) == 2
    assert again.actions == ()
    assert again.raw_report.issues == ()
    assert again.normalized == first.normalized


def test_diagnostics_are_structured_and_serializable() -> None:
    analysis = normalize_timestamps(NEEDS_FIX, DURATION)

    document = json.loads(analysis.model_dump_json())

    assert document["policy"] == {
        "boundary_tolerance_seconds": 1.0,
        "duration_tolerance_seconds": 0.5,
        "overlap_tolerance_seconds": 0.05,
    }
    assert {issue["code"] for issue in document["raw_report"]["issues"]} == {"word_outside_segment"}
    first_issue = document["raw_report"]["issues"][0]
    assert set(first_issue) == {"code", "severity", "message", "segment", "word", "seconds"}
    assert first_issue["severity"] == "error"
    assert [a["kind"] for a in document["actions"]] == [
        "expand_segment_start",
        "expand_segment_end",
    ]
    assert all(a["applied"] for a in document["actions"])
    assert document["normalized_report"]["issues"] == []


def test_multiple_independent_problems_are_all_reported_in_order() -> None:
    data = transcription(
        segment(0.0, 1.0, [("a", 0.0, 0.0)]),
        segment(0.5, 2.0, text="tekst uden ord"),
        segment(2.0, 61.0, [("b", 2.0, 61.0)]),
    )

    report = validate_timestamps(data, DURATION)

    assert codes(report) == [
        IssueCode.ZERO_DURATION_WORD,
        IssueCode.SEGMENT_OVERLAP,
        IssueCode.SEGMENT_MISSING_WORDS,
        IssueCode.BEYOND_AUDIO_DURATION,
        IssueCode.BEYOND_AUDIO_DURATION,
    ]
    assert [i.segment for i in report.issues] == [0, 1, 1, 2, 2]
