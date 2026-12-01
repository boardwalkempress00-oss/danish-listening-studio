"""Unit tests for the FFmpeg helpers and metadata models."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from audio_processor.ffmpeg import MAX_ERROR_DETAIL_CHARS, file_url, redact_paths
from audio_processor.models import AudioMetadata, FfprobeStream


@pytest.mark.security
def test_file_url_is_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    assert file_url(Path("-dash name.wav")) == f"file:{tmp_path.resolve()}/-dash name.wav"


@pytest.mark.security
def test_redact_paths_replaces_all_path_forms(tmp_path: Path) -> None:
    path = tmp_path / "private" / "lyd æ.mp3"
    text = f"{path}: error\nfile:{path.resolve()}: error\n{path.resolve()}"

    redacted = redact_paths(text, [path])

    assert str(tmp_path) not in redacted
    assert redacted == "lyd æ.mp3: error lyd æ.mp3: error lyd æ.mp3"


def test_redact_paths_truncates_long_output(tmp_path: Path) -> None:
    redacted = redact_paths("x" * 5000, [tmp_path / "a.wav"])

    assert len(redacted) == MAX_ERROR_DETAIL_CHARS + 3
    assert redacted.startswith("...")


def test_audio_metadata_is_immutable_and_strict() -> None:
    metadata = AudioMetadata(
        format_name="wav",
        codec_name="pcm_s16le",
        duration_seconds=1.0,
        sample_rate=16000,
        channels=1,
    )

    assert metadata.is_speech_recognition_ready
    with pytest.raises(ValidationError):
        metadata.channels = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        AudioMetadata.model_validate({**metadata.model_dump(), "unexpected": True})


@pytest.mark.parametrize(
    ("changes", "ready"),
    [
        ({}, True),
        ({"sample_rate": 44100}, False),
        ({"channels": 2}, False),
        ({"codec_name": "pcm_f32le"}, False),
        ({"format_name": "aiff"}, False),
    ],
)
def test_speech_recognition_readiness(changes: dict[str, object], ready: bool) -> None:
    base: dict[str, object] = {
        "format_name": "wav",
        "codec_name": "pcm_s16le",
        "duration_seconds": 1.0,
        "sample_rate": 16000,
        "channels": 1,
    }

    assert AudioMetadata.model_validate({**base, **changes}).is_speech_recognition_ready is ready


def test_ffprobe_stream_maps_not_available_to_none() -> None:
    stream = FfprobeStream.model_validate(
        {"index": 0, "sample_rate": "N/A", "duration": " ", "codec_name": "n/a", "channels": 2}
    )

    assert stream.sample_rate is None
    assert stream.duration is None
    assert stream.codec_name is None
    assert stream.channels == 2
