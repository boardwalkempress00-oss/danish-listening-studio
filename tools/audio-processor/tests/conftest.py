"""Shared fixtures.

Integration tests generate short synthetic audio (sine tones) with the locally installed
FFmpeg in pytest's temporary directories. No audio fixtures are stored in the repository.
"""

import os

# Defence in depth: tests must never download models. Set before huggingface_hub can be
# imported (it reads this variable at import time). The MLX backend additionally resolves
# models with local_files_only=True.
os.environ["HF_HUB_OFFLINE"] = "1"

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from audio_processor.ffmpeg import FfmpegTools

FFMPEG_PATH = shutil.which("ffmpeg")
HAS_FFMPEG = FFMPEG_PATH is not None and shutil.which("ffprobe") is not None

requires_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg and FFprobe are not installed")

SOURCE_SAMPLE_RATE = 44_100
SOURCE_DURATION_SECONDS = 2.0

# Encoder arguments per synthetic input format.
ENCODERS: dict[str, list[str]] = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3"],
    "wav": ["-c:a", "pcm_s16le", "-f", "wav"],
    "m4a": ["-c:a", "aac", "-b:a", "128k", "-f", "ipod"],
    "aac": ["-c:a", "aac", "-b:a", "128k", "-f", "adts"],
    "flac": ["-c:a", "flac", "-f", "flac"],
}

AudioFactory = Callable[..., Path]


@pytest.fixture
def make_audio(tmp_path: Path) -> AudioFactory:
    """Return a factory that writes a stereo 44.1 kHz sine tone in the requested format."""
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg and FFprobe are not installed")

    def factory(
        name: str,
        audio_format: str,
        *,
        directory: Path | None = None,
        duration: float = SOURCE_DURATION_SECONDS,
    ) -> Path:
        target = (directory or tmp_path) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        assert FFMPEG_PATH is not None
        subprocess.run(
            [
                FFMPEG_PATH,
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:sample_rate={SOURCE_SAMPLE_RATE}:duration={duration}",
                "-ac",
                "2",
                *ENCODERS[audio_format],
                f"file:{target}",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return target

    return factory


@pytest.fixture
def real_tools() -> FfmpegTools:
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg and FFprobe are not installed")
    return FfmpegTools.discover()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def partial_files(directory: Path) -> list[Path]:
    """Temporary conversion files left in ``directory`` (should always be empty)."""
    return sorted(directory.glob(".*.partial.wav"))


# --- Mocked subprocess support ------------------------------------------------------------

FAKE_TOOLS = FfmpegTools(ffmpeg=Path("/opt/fake/ffmpeg"), ffprobe=Path("/opt/fake/ffprobe"))


def ffprobe_json(
    *,
    format_name: str = "mp3",
    duration: str | None = "2.000000",
    codec_name: str = "mp3",
    sample_rate: str = "44100",
    channels: int | str = 2,
    codec_type: str = "audio",
    extra_streams: Sequence[dict[str, Any]] = (),
) -> str:
    stream: dict[str, Any] = {
        "index": 0,
        "codec_type": codec_type,
        "codec_name": codec_name,
        "sample_rate": sample_rate,
        "channels": channels,
        "sample_fmt": "fltp",
        "bit_rate": "128000",
    }
    document: dict[str, Any] = {
        "streams": [stream, *extra_streams],
        "format": {"format_name": format_name, "bit_rate": "128000"},
    }
    if duration is not None:
        document["format"]["duration"] = duration
    return json.dumps(document)


TARGET_PROBE = ffprobe_json(
    format_name="wav", codec_name="pcm_s16le", sample_rate="16000", channels=1
)
