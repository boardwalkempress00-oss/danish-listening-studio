"""Tests for the inspect and preprocess CLI commands."""

import json
import wave
from pathlib import Path

import pytest
from typer.testing import CliRunner

from audio_processor import cli
from tests.conftest import AudioFactory, partial_files, requires_ffmpeg, sha256

pytestmark = pytest.mark.cli

runner = CliRunner(env={"COLUMNS": "120", "NO_COLOR": "1", "TERM": "dumb"})
USAGE_ERROR = 2


def invoke(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args), prog_name=cli.PROG_NAME)
    return result.exit_code, result.output


@pytest.mark.parametrize("command", ["inspect", "preprocess"])
def test_command_help(command: str) -> None:
    exit_code, output = invoke(command, "--help")

    assert exit_code == 0
    assert f"Usage: audio-processor {command}" in output
    assert "INPUT" in output
    assert "MP3" in output
    assert "FLAC" in output


def test_preprocess_requires_output_option() -> None:
    exit_code, output = invoke("preprocess", "input.mp3")

    assert exit_code == USAGE_ERROR
    assert "--output" in output


@pytest.mark.parametrize("command", [["inspect"], ["preprocess", "--output", "out.wav"]])
@pytest.mark.security
def test_missing_input_exits_with_error(command: list[str], tmp_path: Path) -> None:
    exit_code, output = invoke(*command, str(tmp_path / "private" / "missing.mp3"))

    assert exit_code == 1
    assert "Error: Input file not found: missing.mp3" in output
    assert str(tmp_path) not in output


def test_missing_ffmpeg_exits_with_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("audio_processor.ffmpeg.shutil.which", lambda name: None)
    source = tmp_path / "input.mp3"
    source.write_bytes(b"data")

    exit_code, output = invoke("inspect", str(source))

    assert exit_code == 1
    assert "ffmpeg was not found on PATH" in output


@requires_ffmpeg
def test_inspect_prints_metadata(make_audio: AudioFactory) -> None:
    source = make_audio("Dansk lyd æøå.flac", "flac")

    exit_code, output = invoke("inspect", str(source))

    assert exit_code == 0
    assert "File: Dansk lyd æøå.flac" in output
    assert "Format:        flac" in output
    assert "Sample rate:   44100 Hz" in output
    assert "Channels:      2" in output
    assert str(source.parent) not in output


@requires_ffmpeg
def test_inspect_json_output(make_audio: AudioFactory) -> None:
    source = make_audio("tone.mp3", "mp3")

    exit_code, output = invoke("inspect", "--json", str(source))

    assert exit_code == 0
    data = json.loads(output)
    assert data["codec_name"] == "mp3"
    assert data["sample_rate"] == 44100
    assert data["channels"] == 2
    assert data["duration_seconds"] == pytest.approx(2.0, abs=0.1)


@requires_ffmpeg
def test_inspect_reports_unknown_optional_fields(make_audio: AudioFactory) -> None:
    exit_code, output = invoke("inspect", str(make_audio("tone.wav", "wav")))

    assert exit_code == 0
    assert "Codec:         pcm_s16le" in output
    assert "Bit rate:" in output


@requires_ffmpeg
def test_preprocess_converts_and_reports(make_audio: AudioFactory, tmp_path: Path) -> None:
    source = make_audio("lyd med mellemrum.m4a", "m4a")
    original_hash = sha256(source)
    output = tmp_path / "converted.wav"

    exit_code, text = invoke("preprocess", str(source), "-o", str(output))

    assert exit_code == 0, text
    assert "Converted lyd med mellemrum.m4a ->" in text
    assert "16000 Hz, 1 channel, pcm_s16le" in text
    with wave.open(str(output), "rb") as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
    assert sha256(source) == original_hash


@requires_ffmpeg
def test_preprocess_refuses_existing_output(make_audio: AudioFactory, tmp_path: Path) -> None:
    source = make_audio("tone.mp3", "mp3")
    output = tmp_path / "existing.wav"
    output.write_bytes(b"keep")

    exit_code, text = invoke("preprocess", str(source), "--output", str(output))

    assert exit_code == 1
    assert "already exists and will not be overwritten: existing.wav" in text
    assert output.read_bytes() == b"keep"
    assert partial_files(tmp_path) == []
