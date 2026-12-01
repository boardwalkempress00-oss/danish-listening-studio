"""Tests for the end-to-end pipeline function (mocked backend, real FFmpeg)."""

from pathlib import Path

import pytest

from audio_processor import pipeline
from audio_processor.errors import TranscriptContractError
from audio_processor.public_transcript import PublicTranscript, loads
from audio_processor.timestamps import TimestampStatus
from tests.conftest import AudioFactory, requires_ffmpeg
from tests.test_transcription import FakeBackend


@requires_ffmpeg
def test_outcome_reports_transcript_and_timestamp_status(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    output = tmp_path / "t.json"

    outcome = pipeline.transcribe_to_file(make_audio("in.wav", "wav"), output, FakeBackend())

    assert outcome.transcript == loads(output.read_bytes())
    assert outcome.timestamp_status is TimestampStatus.VALID
    assert (outcome.timestamp_warnings, outcome.normalization_actions_applied) == (0, 0)
    assert outcome.processing_seconds > 0


@requires_ffmpeg
def test_written_bytes_must_match_the_export(
    make_audio: AudioFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Safety net: content read back from disk must equal what was exported."""
    from audio_processor.public_transcript import loads as real_loads

    def corrupted(document: str | bytes) -> PublicTranscript:
        parsed = real_loads(document)
        return parsed.model_copy(update={"duration_ms": parsed.duration_ms + 1})

    monkeypatch.setattr("audio_processor.pipeline.loads", corrupted)

    with pytest.raises(TranscriptContractError, match="does not match"):
        pipeline.transcribe_to_file(make_audio("in.wav", "wav"), tmp_path / "t.json", FakeBackend())

    assert not (tmp_path / "t.json").exists()
    assert list(tmp_path.glob(".*.partial*")) == []
