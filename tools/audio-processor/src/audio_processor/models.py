"""Pydantic models for audio metadata and preprocessing results."""

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, field_validator

# Target format for speech recognition: mono, 16 kHz, signed 16-bit little-endian PCM WAV.
TARGET_SAMPLE_RATE = 16_000
TARGET_CHANNELS = 1
TARGET_CODEC = "pcm_s16le"
TARGET_FORMAT = "wav"


class AudioMetadata(BaseModel):
    """Validated metadata for the primary audio stream of a file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format_name: str = Field(min_length=1, description="FFprobe container format name")
    codec_name: str = Field(min_length=1, description="Codec of the first audio stream")
    duration_seconds: PositiveFloat
    duration_estimated: bool = Field(
        default=False,
        description="True when FFprobe estimated the duration from the bit rate (e.g. raw AAC)",
    )
    sample_rate: PositiveInt = Field(description="Samples per second (Hz)")
    channels: PositiveInt
    sample_format: str | None = None
    bit_rate: PositiveInt | None = Field(default=None, description="Bits per second")
    audio_stream_count: PositiveInt = 1

    @property
    def is_speech_recognition_ready(self) -> bool:
        """Whether the audio already matches the preprocessing target format."""
        return (
            self.format_name == TARGET_FORMAT
            and self.codec_name == TARGET_CODEC
            and self.sample_rate == TARGET_SAMPLE_RATE
            and self.channels == TARGET_CHANNELS
        )


class PreprocessingResult(BaseModel):
    """Outcome of a successful preprocessing run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output_path: Path
    source: AudioMetadata
    output: AudioMetadata


# --- Raw FFprobe JSON ---------------------------------------------------------------------
# FFprobe reports most numbers as strings and uses "N/A" for unknown values. These models
# accept that shape and ignore fields the package does not use.


def _not_available_to_none(value: Any) -> Any:
    if isinstance(value, str) and value.strip().upper() in {"", "N/A"}:
        return None
    return value


class FfprobeStream(BaseModel):
    """A single stream from ``ffprobe -show_streams``."""

    model_config = ConfigDict(extra="ignore")

    index: int
    codec_type: str | None = None
    codec_name: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    sample_fmt: str | None = None
    duration: float | None = None
    bit_rate: int | None = None

    _normalize = field_validator(
        "sample_rate", "channels", "duration", "bit_rate", "codec_name", "sample_fmt", mode="before"
    )(_not_available_to_none)


class FfprobeFormat(BaseModel):
    """The container section from ``ffprobe -show_format``."""

    model_config = ConfigDict(extra="ignore")

    format_name: str
    duration: float | None = None
    bit_rate: int | None = None

    _normalize = field_validator("duration", "bit_rate", mode="before")(_not_available_to_none)


class FfprobeOutput(BaseModel):
    """Top-level FFprobe JSON document."""

    model_config = ConfigDict(extra="ignore")

    streams: list[FfprobeStream] = Field(default_factory=list)
    format: FfprobeFormat
