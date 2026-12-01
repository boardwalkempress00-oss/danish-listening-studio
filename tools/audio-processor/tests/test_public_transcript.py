"""Tests for exporting, serializing and reading public transcripts.

All transcripts here are synthetic: hand-built results or a mocked backend. No real
recording, model or AI inference is involved.
"""

import json
import random
import uuid
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from audio_processor.errors import TimestampValidationError, TranscriptContractError
from audio_processor.models import AudioMetadata
from audio_processor.public_transcript import (
    SCHEMA_VERSION,
    PublicTranscript,
    dumps,
    export_transcript,
    loads,
    seconds_to_ms,
)
from audio_processor.timestamps import TimestampPolicy, normalize_timestamps
from audio_processor.transcript import (
    BackendTranscription,
    TranscribedWord,
    TranscriptionOptions,
    TranscriptSegment,
)
from audio_processor.transcription import TranscriptionResult, transcribe_audio
from tests.conftest import AudioFactory, requires_ffmpeg
from tests.test_transcription import FakeBackend

SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "packages/shared/schemas/transcript.v1.schema.json"
)
VALIDATOR = Draft202012Validator(
    json.loads(SCHEMA_PATH.read_text()), format_checker=FormatChecker()
)
MODEL_ID = "mlx-community/whisper-small-mlx@45f3915923c7a79a5a5b5a7d909d39aeb0e5630e"
INTERNAL_METRICS = ("avg_logprob", "no_speech_probability", "compression_ratio", "temperature")


def word(text: str, start: float, end: float, probability: float = 0.9) -> TranscribedWord:
    return TranscribedWord(text=text, start=start, end=end, probability=probability)


def segment(
    index: int, start: float, end: float, words: list[TranscribedWord], text: str | None = None
) -> TranscriptSegment:
    return TranscriptSegment(
        index=index,
        start=start,
        end=end,
        words=tuple(words),
        text=text if text is not None else " ".join(w.text for w in words),
        avg_logprob=-0.25,
        no_speech_probability=0.02,
        compression_ratio=1.3,
        temperature=0.0,
    )


def make_result(
    segments: list[TranscriptSegment],
    duration: float = 60.0,
    *,
    model: str = MODEL_ID,
    policy: TimestampPolicy | None = None,
) -> TranscriptionResult:
    backend_output = BackendTranscription(
        language="da", text=" ".join(s.text for s in segments), segments=tuple(segments)
    )
    return TranscriptionResult(
        backend="mlx-whisper",
        model=model,
        options=TranscriptionOptions(),
        source_audio=AudioMetadata(
            format_name="wav",
            codec_name="pcm_s16le",
            duration_seconds=duration,
            sample_rate=16000,
            channels=1,
        ),
        audio_duration_seconds=duration,
        language="da",
        text=backend_output.text,
        segments=backend_output.segments,
        timestamps=normalize_timestamps(backend_output, duration, policy),
    )


OBSERVED = [  # timings modelled on the real Step 3.3B anomaly
    segment(0, 14.34, 23.42, [word("I", 14.34, 15.02, 0.99), word("Refled.", 22.86, 23.42, 0.36)]),
    segment(
        1,
        24.220000000000002,
        30.5,
        [word("Det", 24.060000000000002, 24.44, 0.97), word("med.", 30.0, 30.5, 0.8)],
    ),
]


def schema_valid(transcript: PublicTranscript) -> bool:
    return VALIDATOR.is_valid(json.loads(dumps(transcript)))


# --- Rounding -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "ms"),
    [
        (0.0, 0),
        (0.0004999, 0),
        (0.0005, 1),
        (1.0005, 1001),  # 1.0005 * 1000 is 1000.4999... in binary floating point
        (2.675, 2675),
        (24.060000000000002, 24060),
        (24.220000000000002, 24220),
        (59.535964, 59536),
        (3600.0, 3_600_000),
    ],
)
def test_seconds_to_ms_rounds_half_up_on_decimal_value(seconds: float, ms: int) -> None:
    assert seconds_to_ms(seconds) == ms


@pytest.mark.parametrize("seconds", [-0.001, float("nan"), float("inf"), float("-inf")])
def test_seconds_to_ms_rejects_invalid_values(seconds: float) -> None:
    with pytest.raises(TranscriptContractError, match="Cannot convert"):
        seconds_to_ms(seconds)


def test_seconds_to_ms_is_monotonic() -> None:
    rng = random.Random(20261201)  # noqa: S311 - deterministic test data, not security
    values = sorted(rng.uniform(0, 7200) for _ in range(5000)) + [x / 2000 for x in range(4000)]
    values.sort()

    converted = [seconds_to_ms(v) for v in values]

    assert converted == sorted(converted)


def test_rounding_preserves_contract_invariants_for_valid_results() -> None:
    """Property check: any result valid under the default policy exports successfully."""
    rng = random.Random(7)  # noqa: S311 - deterministic test data, not security
    exported = 0
    for _ in range(300):
        cursor, segments = 0.0, []
        for index in range(rng.randint(1, 6)):
            words, start = [], round(cursor, 6)
            for _ in range(rng.randint(1, 5)):
                begin = round(
                    cursor + rng.choice([0.0, rng.uniform(0, 0.3)]), rng.choice([2, 4, 6])
                )
                begin = max(begin, start)
                end = max(begin, round(begin + rng.choice([0.0, rng.uniform(0.0001, 0.9)]), 6))
                words.append(word("ord", begin, end))
                cursor = end
            segments.append(segment(index, start, max(cursor, start), words))
            cursor += rng.uniform(0, 0.5)
        result = make_result(segments, duration=cursor + 1.0)
        if result.normalized_segments is None:
            continue  # the generator can produce out-of-order words; those are tested elsewhere

        transcript = export_transcript(result)

        assert schema_valid(transcript)
        exported += 1
    assert exported >= 200  # the property is exercised on most generated cases


# --- Export ---------------------------------------------------------------------------------


def test_export_uses_normalized_playback_segments() -> None:
    result = make_result(OBSERVED)

    transcript = export_transcript(result)

    assert result.segments[1].start == 24.220000000000002  # raw value kept internally
    assert transcript.segments[1].start_ms == 24060  # normalized boundary exported
    assert transcript.segments[1].words[0].start_ms == 24060
    assert transcript.schema_version == SCHEMA_VERSION
    assert transcript.duration_ms == 60000
    assert schema_valid(transcript)


def test_export_preserves_text_and_probabilities_exactly() -> None:
    transcript = export_transcript(make_result(OBSERVED))

    exported = [(w.text, w.probability) for s in transcript.segments for w in s.words]
    assert exported == [(w.text, w.probability) for s in OBSERVED for w in s.words]
    assert [s.text for s in transcript.segments] == [s.text for s in OBSERVED]


@pytest.mark.security
def test_export_rejects_unusable_timestamps() -> None:
    reversed_order = [
        OBSERVED[1].model_copy(update={"index": 0}),
        OBSERVED[0].model_copy(update={"index": 1}),
    ]

    with pytest.raises(TimestampValidationError, match="not usable for synchronized playback"):
        export_transcript(make_result(reversed_order))


@pytest.mark.security
def test_export_fails_closed_when_a_looser_policy_violates_the_contract() -> None:
    """Timestamps accepted under a looser custom policy still cannot weaken the contract."""
    overlapping = [segment(0, 0.0, 2.0, [word("a", 0.0, 1.0), word("b", 0.8, 2.0)])]
    loose = TimestampPolicy(overlap_tolerance_seconds=0.5)
    result = make_result(overlapping, policy=loose)
    assert result.normalized_segments is not None  # valid under the custom policy

    with pytest.raises(
        TranscriptContractError, match="overlaps the previous item by more than 50 ms"
    ):
        export_transcript(result)


def test_export_rejects_empty_word_text() -> None:
    result = make_result([segment(0, 0.0, 1.0, [word("", 0.0, 1.0)], text="x")])

    with pytest.raises(TranscriptContractError, match=r"segments\.0\.words\.0\.text"):
        export_transcript(result)


def test_silence_exports_empty_segments() -> None:
    silent = TranscriptionResult.model_validate(
        {
            **make_result(OBSERVED).model_dump(),
            "text": "",
            "segments": (),
            "timestamps": normalize_timestamps(
                BackendTranscription(language="da", text="", segments=()), 30.0
            ).model_dump(),
            "audio_duration_seconds": 30.0,
        }
    )

    transcript = export_transcript(silent)

    assert transcript.segments == ()
    assert transcript.duration_ms == 30000
    assert schema_valid(transcript)


def test_non_speech_segment_is_exported_without_words() -> None:
    segments = [segment(0, 0.0, 1.0, [], text="♪"), segment(1, 1.0, 2.0, [word("Hej", 1.1, 1.5)])]

    transcript = export_transcript(make_result(segments))

    assert transcript.segments[0].words == ()
    assert transcript.segments[0].text == "♪"
    assert schema_valid(transcript)


def test_null_probability_is_valid_and_round_trips() -> None:
    document = json.loads(dumps(export_transcript(make_result(OBSERVED))))
    document["segments"][0]["words"][0]["probability"] = None

    reread = loads(json.dumps(document))

    assert reread.segments[0].words[0].probability is None
    assert VALIDATOR.is_valid(document)
    assert json.loads(dumps(reread))["segments"][0]["words"][0]["probability"] is None


@pytest.mark.parametrize(
    ("model_id", "model", "revision"),
    [
        (MODEL_ID, "mlx-community/whisper-small-mlx", "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e"),
        ("someone/whisper-da", "someone/whisper-da", None),
        ("local:whisper-small-mlx", "local:whisper-small-mlx", None),
    ],
)
def test_model_identifier_is_split_into_model_and_revision(
    model_id: str, model: str, revision: str | None
) -> None:
    transcript = export_transcript(make_result(OBSERVED, model=model_id))

    assert transcript.transcription.model == model
    assert transcript.transcription.model_revision == revision
    assert transcript.transcription.backend == "mlx-whisper"


# --- Identifiers ----------------------------------------------------------------------------


def test_derived_identifier_is_stable_and_content_based() -> None:
    first = export_transcript(make_result(OBSERVED))
    second = export_transcript(make_result(OBSERVED))
    different = export_transcript(make_result(OBSERVED[:1]))

    assert first.transcript_id == second.transcript_id
    assert first.transcript_id != different.transcript_id
    assert uuid.UUID(first.transcript_id).version == 5


@pytest.mark.parametrize(
    "supplied",
    [uuid.UUID("7c9e6679-7425-40de-944b-e07fc1f90ae7"), "7C9E6679-7425-40DE-944B-E07FC1F90AE7"],
    ids=["uuid-object", "uppercase-string"],
)
def test_caller_supplied_identifier_is_used_in_canonical_form(supplied: uuid.UUID | str) -> None:
    transcript = export_transcript(make_result(OBSERVED), transcript_id=supplied)

    assert transcript.transcript_id == "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def test_invalid_caller_identifier_is_rejected() -> None:
    with pytest.raises(TranscriptContractError, match="Invalid transcript_id"):
        export_transcript(make_result(OBSERVED), transcript_id="not-a-uuid")


# --- Serialization --------------------------------------------------------------------------


def test_serialization_is_deterministic_and_round_trips() -> None:
    transcript = export_transcript(make_result(OBSERVED))

    text = dumps(transcript)

    assert text == dumps(transcript)
    assert text.endswith("}\n")
    assert loads(text) == transcript
    assert dumps(loads(text)) == text
    assert loads(text.encode("utf-8")) == transcript
    keys = list(json.loads(text))
    assert keys == sorted(keys)


def test_serialization_keeps_unicode_readable() -> None:
    transcript = export_transcript(make_result([segment(0, 0.0, 1.0, [word("Øresund", 0.0, 1.0)])]))

    assert "Øresund" in dumps(transcript)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
@pytest.mark.security
def test_non_standard_json_numbers_are_rejected(constant: str) -> None:
    text = dumps(export_transcript(make_result(OBSERVED))).replace(
        '"probability": 0.97', f'"probability": {constant}'
    )
    assert constant in text

    with pytest.raises(TranscriptContractError, match="not valid standard JSON"):
        loads(text)


@pytest.mark.parametrize(
    "document", ["{", "[]", "null", b"\xff\xfe"], ids=["truncated", "array", "null", "bad-utf8"]
)
def test_malformed_documents_are_rejected(document: str | bytes) -> None:
    with pytest.raises(TranscriptContractError):
        loads(document)


def test_contract_errors_name_the_invalid_field() -> None:
    document = json.loads(dumps(export_transcript(make_result(OBSERVED))))
    document["segments"][0]["words"][0]["probability"] = 2

    with pytest.raises(TranscriptContractError, match=r"segments\.0\.words\.0\.probability"):
        loads(json.dumps(document))


# --- Privacy and M2 -------------------------------------------------------------------------


@requires_ffmpeg
@pytest.mark.security
def test_exported_json_has_no_paths_or_internal_diagnostics(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("Privat optagelse æøå.wav", "wav", directory=tmp_path / "private folder")
    result = transcribe_audio(source, FakeBackend(), work_dir=tmp_path)

    text = dumps(export_transcript(result))

    assert str(tmp_path) not in text
    assert "Privat optagelse" not in text
    assert "/" not in json.loads(text)["transcription"]["backend"]
    for name in (
        *INTERNAL_METRICS,
        "raw_report",
        "normalized_report",
        "actions",
        "policy",
        "source_audio",
        "index",
        "seconds",
    ):
        assert f'"{name}"' not in text, name


@pytest.mark.security
def test_public_models_do_not_define_decoding_window_metrics() -> None:
    fields: set[str] = set()
    for model in (PublicTranscript,):
        schema: dict[str, Any] = model.model_json_schema()
        fields |= set(schema["properties"])
        for definition in schema.get("$defs", {}).values():
            fields |= set(definition.get("properties", {}))

    assert not fields & set(INTERNAL_METRICS)
