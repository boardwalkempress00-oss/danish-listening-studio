"""Integration tests using the real FFmpeg/FFprobe and locally generated synthetic audio."""

import errno
import os
import wave
from pathlib import Path

import pytest

from audio_processor.errors import (
    InputFileError,
    InvalidAudioError,
    OutputExistsError,
    OutputFileError,
    OutputPublicationError,
    UnsupportedFormatError,
)
from audio_processor.ffmpeg import FfmpegTools
from audio_processor.models import TARGET_CHANNELS, TARGET_CODEC, TARGET_SAMPLE_RATE
from audio_processor.preprocessing import preprocess_audio, probe_audio
from tests.conftest import (
    SOURCE_DURATION_SECONDS,
    SOURCE_SAMPLE_RATE,
    AudioFactory,
    partial_files,
    requires_ffmpeg,
    sha256,
)

pytestmark = requires_ffmpeg

EXPECTED_SOURCE = {
    "mp3": ("mp3", "mp3"),
    "wav": ("wav", "pcm_s16le"),
    "m4a": ("mov,mp4,m4a,3gp,3g2,mj2", "aac"),
    "aac": ("aac", "aac"),
    "flac": ("flac", "flac"),
}

# File names exercising spaces, Unicode, shell metacharacters, a leading dash and a colon.
TRICKY_NAMES = {
    "mp3": "Dansk lyd – æøå 'citat' & $(echo x);.mp3",  # noqa: RUF001 - deliberate Unicode dash
    "wav": "-starts-with-dash.wav",
    "m4a": "two  spaces [brackets] (1).m4a",
    "aac": "colon:in:name.aac",
    "flac": "emoji 🎧 #hash%percent.flac",
}


def assert_target_wav(path: Path) -> None:
    """Independently verify the WAV header with the standard library."""
    with wave.open(str(path), "rb") as wav:
        assert wav.getnchannels() == TARGET_CHANNELS
        assert wav.getframerate() == TARGET_SAMPLE_RATE
        assert wav.getsampwidth() == 2  # signed 16-bit
        assert wav.getcomptype() == "NONE"  # uncompressed PCM
        seconds = wav.getnframes() / wav.getframerate()
    assert seconds == pytest.approx(SOURCE_DURATION_SECONDS, abs=0.1)


@pytest.mark.parametrize("audio_format", sorted(EXPECTED_SOURCE))
def test_probe_reports_source_metadata(make_audio: AudioFactory, audio_format: str) -> None:
    source = make_audio(TRICKY_NAMES[audio_format], audio_format)

    metadata = probe_audio(source)

    expected_format, expected_codec = EXPECTED_SOURCE[audio_format]
    assert metadata.format_name == expected_format
    assert metadata.codec_name == expected_codec
    assert metadata.sample_rate == SOURCE_SAMPLE_RATE
    assert metadata.channels == 2
    # Raw ADTS AAC has no duration header, so FFprobe estimates it from the bit rate.
    estimated = audio_format == "aac"
    assert metadata.duration_estimated is estimated
    assert metadata.duration_seconds == pytest.approx(
        SOURCE_DURATION_SECONDS, abs=0.5 if estimated else 0.1
    )
    assert metadata.audio_stream_count == 1
    assert not metadata.is_speech_recognition_ready


@pytest.mark.parametrize("audio_format", sorted(EXPECTED_SOURCE))
@pytest.mark.security
def test_preprocess_converts_to_target_and_preserves_original(
    make_audio: AudioFactory, tmp_path: Path, audio_format: str
) -> None:
    source = make_audio(TRICKY_NAMES[audio_format], audio_format)
    source_hash, source_stat = sha256(source), source.stat()
    output_dir = tmp_path / "out put æ"
    output_dir.mkdir()
    output = output_dir / f"converted {audio_format} ø.wav"

    result = preprocess_audio(source, output)

    assert result.output_path == output
    assert result.output.format_name == "wav"
    assert result.output.codec_name == TARGET_CODEC
    assert result.output.sample_rate == TARGET_SAMPLE_RATE
    assert result.output.channels == TARGET_CHANNELS
    assert result.output.is_speech_recognition_ready
    assert result.source.sample_rate == SOURCE_SAMPLE_RATE
    assert_target_wav(output)
    # The original is unchanged.
    assert sha256(source) == source_hash
    assert source.stat().st_mtime_ns == source_stat.st_mtime_ns
    assert source.stat().st_size == source_stat.st_size
    assert partial_files(output_dir) == []


def test_preprocess_accepts_uppercase_extension(make_audio: AudioFactory, tmp_path: Path) -> None:
    source = make_audio("UPPER.MP3", "mp3")

    result = preprocess_audio(source, tmp_path / "upper.WAV")

    assert result.output.is_speech_recognition_ready


@pytest.mark.security
def test_preprocess_refuses_to_overwrite_existing_output(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("input.mp3", "mp3")
    output = tmp_path / "existing.wav"
    output.write_bytes(b"keep me")

    with pytest.raises(OutputExistsError, match=r"existing\.wav"):
        preprocess_audio(source, output)

    assert output.read_bytes() == b"keep me"
    assert partial_files(tmp_path) == []


@pytest.mark.security
def test_preprocess_refuses_output_equal_to_input(make_audio: AudioFactory) -> None:
    source = make_audio("same.wav", "wav")
    source_hash = sha256(source)

    with pytest.raises(OutputExistsError):
        preprocess_audio(source, source)

    assert sha256(source) == source_hash


@pytest.mark.security
def test_preprocess_refuses_dangling_symlink_output(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("input.flac", "flac")
    link = tmp_path / "link.wav"
    os.symlink(tmp_path / "missing-target.wav", link)

    with pytest.raises(OutputExistsError):
        preprocess_audio(source, link)

    assert not (tmp_path / "missing-target.wav").exists()


def test_preprocess_requires_existing_output_directory(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("input.mp3", "mp3")

    with pytest.raises(OutputFileError, match="directory does not exist"):
        preprocess_audio(source, tmp_path / "missing-dir" / "out.wav")


def test_preprocess_requires_wav_output(make_audio: AudioFactory, tmp_path: Path) -> None:
    source = make_audio("input.mp3", "mp3")

    with pytest.raises(OutputFileError, match=r"\.wav extension"):
        preprocess_audio(source, tmp_path / "out.mp3")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("random-bytes.mp3", os.urandom(4096)),
        ("text-file.wav", b"this is not audio\n" * 50),
        ("empty.flac", b""),
    ],
)
def test_corrupted_audio_is_rejected_without_output(
    real_tools: FfmpegTools, tmp_path: Path, name: str, content: bytes
) -> None:
    corrupted = tmp_path / name
    corrupted.write_bytes(content)
    output = tmp_path / "out.wav"

    with pytest.raises(InvalidAudioError, match=name):
        preprocess_audio(corrupted, output, tools=real_tools)

    assert not output.exists()
    assert partial_files(tmp_path) == []
    assert corrupted.read_bytes() == content


def test_missing_input_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(InputFileError, match=r"not found: missing\.mp3"):
        probe_audio(tmp_path / "missing.mp3")


def test_directory_input_is_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "folder.mp3"
    directory.mkdir()

    with pytest.raises(InputFileError, match="not a regular file"):
        preprocess_audio(directory, tmp_path / "out.wav")


def test_unsupported_extension_is_rejected_before_probing(tmp_path: Path) -> None:
    unsupported = tmp_path / "speech.ogg"
    unsupported.write_bytes(b"OggS")

    with pytest.raises(UnsupportedFormatError, match="Supported extensions"):
        preprocess_audio(unsupported, tmp_path / "out.wav")


@pytest.mark.security
def test_real_conversion_fails_closed_without_hard_links(
    make_audio: AudioFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_audio("input.flac", "flac")
    source_hash = sha256(source)
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    def no_links(src: Path, dst: Path) -> None:
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr("audio_processor.safe_output.os.link", no_links)

    with pytest.raises(OutputPublicationError, match="does not support hard links"):
        preprocess_audio(source, output_dir / "out.wav")

    assert list(output_dir.iterdir()) == []  # neither output nor temporary file remains
    assert sha256(source) == source_hash


@pytest.mark.security
def test_real_file_created_just_before_publication_is_kept(
    make_audio: AudioFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A destination created after validation is protected by the atomic hard link itself."""
    source = make_audio("input.mp3", "mp3")
    output = tmp_path / "out.wav"
    real_link = os.link

    def create_destination_then_link(src: Path, dst: Path) -> None:
        output.write_bytes(b"written by another process")
        real_link(src, dst)  # the real OS call must refuse with FileExistsError

    monkeypatch.setattr("audio_processor.safe_output.os.link", create_destination_then_link)

    with pytest.raises(OutputExistsError):
        preprocess_audio(source, output)

    assert output.read_bytes() == b"written by another process"
    assert partial_files(tmp_path) == []
