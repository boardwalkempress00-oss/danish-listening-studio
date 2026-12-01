"""Audio inspection and preprocessing with FFprobe and FFmpeg.

Public interface:

- :func:`probe_audio` inspects a supported audio file and returns :class:`AudioMetadata`.
- :func:`preprocess_audio` converts it to mono, 16 kHz, signed 16-bit PCM WAV (the input
  format expected by speech recognition models such as Whisper) and returns a
  :class:`PreprocessingResult`.

All processing is local. The input file is only read. The output is written to a
temporary file in the destination directory, validated, and then published with an
atomic hard link that never overwrites an existing file. If the output directory's file
system does not support hard links, preprocessing fails closed with
:class:`OutputPublicationError`. Temporary files are removed on every failure path.
"""

import errno
import json
import logging
import os
import uuid
from pathlib import Path

from pydantic import ValidationError

from audio_processor.errors import (
    ConversionError,
    InputFileError,
    InvalidAudioError,
    OutputExistsError,
    OutputFileError,
    OutputPublicationError,
    OutputValidationError,
    UnsupportedFormatError,
)
from audio_processor.ffmpeg import FfmpegTools, file_url, redact_paths, run_tool
from audio_processor.models import (
    TARGET_CHANNELS,
    TARGET_CODEC,
    TARGET_FORMAT,
    TARGET_SAMPLE_RATE,
    AudioMetadata,
    FfprobeOutput,
    PreprocessingResult,
)

logger = logging.getLogger(__name__)

#: Accepted input file extensions (case-insensitive).
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".wav", ".m4a", ".aac", ".flac"})

#: FFprobe container format names accepted for the supported extensions.
SUPPORTED_CONTAINER_FORMATS: frozenset[str] = frozenset(
    {"mp3", "wav", "aac", "flac", "mov,mp4,m4a,3gp,3g2,mj2"}
)

DEFAULT_PROBE_TIMEOUT_SECONDS = 30.0
#: Conversion timeout is max(minimum, audio duration x factor), i.e. at least real time.
MIN_CONVERSION_TIMEOUT_SECONDS = 120.0
CONVERSION_TIMEOUT_FACTOR = 1.0

#: Allowed difference between input and output duration before the output is rejected.
#: Not applied when the input duration is only an FFprobe estimate.
DURATION_TOLERANCE_SECONDS = 0.5
DURATION_TOLERANCE_RATIO = 0.02

#: errno values meaning the file system does not support hard links.
_HARD_LINK_UNSUPPORTED_ERRNOS: frozenset[int] = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
)

#: FFprobe warning emitted when a duration is derived from the bit rate rather than read.
_ESTIMATED_DURATION_WARNING = "estimating duration from bitrate"


def probe_audio(
    input_path: Path,
    *,
    tools: FfmpegTools | None = None,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> AudioMetadata:
    """Inspect a supported audio file and return validated metadata.

    Raises:
        InputFileError: The path does not exist or is not a regular file.
        UnsupportedFormatError: The extension or container format is not supported.
        InvalidAudioError: The file is corrupted, has no audio stream or invalid metadata.
        ExecutableNotFoundError, ProcessTimeoutError: FFprobe could not run in time.
    """
    _validate_input_file(input_path)
    metadata = _probe(input_path, tools or FfmpegTools.discover(), timeout_seconds)
    if metadata.format_name not in SUPPORTED_CONTAINER_FORMATS:
        raise UnsupportedFormatError(
            f"{input_path.name}: container format '{metadata.format_name}' is not supported."
        )
    return metadata


def preprocess_audio(
    input_path: Path,
    output_path: Path,
    *,
    tools: FfmpegTools | None = None,
    probe_timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    conversion_timeout_seconds: float | None = None,
) -> PreprocessingResult:
    """Convert a supported audio file to mono 16 kHz signed 16-bit PCM WAV.

    The input file is never modified. ``output_path`` must end in ``.wav``, its directory
    must exist, and it must not already exist.

    Raises:
        OutputExistsError: ``output_path`` already exists.
        OutputFileError: ``output_path`` is not a usable ``.wav`` path.
        ConversionError: FFmpeg failed.
        OutputValidationError: The converted file does not meet the target specification.
        Any error raised by :func:`probe_audio`.
    """
    # Validate both paths before looking for executables, so path errors are reported first.
    _validate_output_path(output_path)
    _validate_input_file(input_path)
    tools = tools or FfmpegTools.discover()
    source = probe_audio(input_path, tools=tools, timeout_seconds=probe_timeout_seconds)

    timeout = conversion_timeout_seconds or max(
        MIN_CONVERSION_TIMEOUT_SECONDS, source.duration_seconds * CONVERSION_TIMEOUT_FACTOR
    )
    temporary_path = output_path.parent / f".{output_path.stem}.{uuid.uuid4().hex}.partial.wav"
    try:
        _convert(input_path, temporary_path, tools, timeout)
        output = _probe(temporary_path, tools, probe_timeout_seconds)
        _validate_output_metadata(source, output, output_path.name)
        _publish_without_overwrite(temporary_path, output_path)
    finally:
        temporary_path.unlink(missing_ok=True)

    logger.info(
        "audio.preprocess.completed",
        extra={
            "input_name": input_path.name,
            "output_name": output_path.name,
            "duration_seconds": round(output.duration_seconds, 3),
        },
    )
    return PreprocessingResult(output_path=output_path, source=source, output=output)


# --- Validation -----------------------------------------------------------------------------


def _validate_input_file(input_path: Path) -> None:
    if not input_path.exists():
        raise InputFileError(f"Input file not found: {input_path.name}")
    if not input_path.is_file():
        raise InputFileError(f"Input is not a regular file: {input_path.name}")
    if input_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise UnsupportedFormatError(
            f"{input_path.name}: unsupported file type. Supported extensions: {supported}."
        )


def _validate_output_path(output_path: Path) -> None:
    if output_path.suffix.lower() != ".wav":
        raise OutputFileError(f"Output file must have a .wav extension: {output_path.name}")
    if output_path.exists() or output_path.is_symlink():
        raise OutputExistsError(
            f"Output file already exists and will not be overwritten: {output_path.name}"
        )
    if not output_path.parent.is_dir():
        raise OutputFileError(f"Output directory does not exist for: {output_path.name}")


def _validate_output_metadata(source: AudioMetadata, output: AudioMetadata, name: str) -> None:
    problems: list[str] = []
    if output.format_name != TARGET_FORMAT:
        problems.append(f"format {output.format_name} (expected {TARGET_FORMAT})")
    if output.codec_name != TARGET_CODEC:
        problems.append(f"codec {output.codec_name} (expected {TARGET_CODEC})")
    if output.sample_rate != TARGET_SAMPLE_RATE:
        problems.append(f"sample rate {output.sample_rate} Hz (expected {TARGET_SAMPLE_RATE} Hz)")
    if output.channels != TARGET_CHANNELS:
        problems.append(f"{output.channels} channels (expected {TARGET_CHANNELS})")
    tolerance = max(DURATION_TOLERANCE_SECONDS, source.duration_seconds * DURATION_TOLERANCE_RATIO)
    if (
        not source.duration_estimated
        and abs(output.duration_seconds - source.duration_seconds) > tolerance
    ):
        problems.append(
            f"duration {output.duration_seconds:.3f} s differs from input "
            f"{source.duration_seconds:.3f} s"
        )
    if problems:
        raise OutputValidationError(f"Converted output {name} is invalid: {'; '.join(problems)}.")


# --- FFprobe / FFmpeg -----------------------------------------------------------------------


def _probe(path: Path, tools: FfmpegTools, timeout_seconds: float) -> AudioMetadata:
    result = run_tool(
        [
            str(tools.ffprobe),
            "-hide_banner",
            "-v",
            "warning",  # warnings are needed to detect estimated durations
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            file_url(path),
        ],
        timeout_seconds=timeout_seconds,
    )
    if result.returncode != 0:
        detail = redact_paths(result.stderr, [path]) or f"exit code {result.returncode}"
        raise InvalidAudioError(f"{path.name}: could not read audio ({detail}).")

    try:
        report = FfprobeOutput.model_validate(json.loads(result.stdout))
    except (json.JSONDecodeError, ValidationError) as error:
        raise InvalidAudioError(f"{path.name}: FFprobe returned invalid metadata.") from error

    audio_streams = [stream for stream in report.streams if stream.codec_type == "audio"]
    if not audio_streams:
        raise InvalidAudioError(f"{path.name}: no audio stream found.")
    stream = audio_streams[0]

    try:
        return AudioMetadata(
            format_name=report.format.format_name,
            codec_name=stream.codec_name or "",
            duration_seconds=report.format.duration or stream.duration or 0.0,
            duration_estimated=_ESTIMATED_DURATION_WARNING in result.stderr.lower(),
            sample_rate=stream.sample_rate or 0,
            channels=stream.channels or 0,
            sample_format=stream.sample_fmt,
            bit_rate=stream.bit_rate or report.format.bit_rate,
            audio_stream_count=len(audio_streams),
        )
    except ValidationError as error:
        fields = ", ".join(sorted({str(item["loc"][0]) for item in error.errors()}))
        raise InvalidAudioError(
            f"{path.name}: audio metadata is missing or invalid ({fields})."
        ) from error


def _convert(input_path: Path, output_path: Path, tools: FfmpegTools, timeout: float) -> None:
    result = run_tool(
        [
            str(tools.ffmpeg),
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-n",  # never overwrite
            "-i",
            file_url(input_path),
            "-map",
            "0:a:0",  # first audio stream only
            "-vn",
            "-sn",
            "-dn",
            "-map_metadata",
            "-1",  # do not copy tags into the output
            "-ac",
            str(TARGET_CHANNELS),
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-c:a",
            TARGET_CODEC,
            "-f",
            TARGET_FORMAT,
            file_url(output_path),
        ],
        timeout_seconds=timeout,
    )
    if result.returncode != 0:
        detail = redact_paths(result.stderr, [input_path, output_path])
        detail = detail or f"exit code {result.returncode}"
        raise ConversionError(f"FFmpeg could not convert {input_path.name}: {detail}")


def _publish_without_overwrite(temporary_path: Path, output_path: Path) -> None:
    """Publish the finished file at ``output_path`` atomically, never replacing a file.

    Creating a hard link is atomic and fails if the destination exists, so a file created
    concurrently at ``output_path`` is never replaced. There is deliberately no fallback:
    ``rename``/``replace`` would overwrite a destination created after any existence check.
    If the link cannot be created, publication fails closed and the caller removes the
    temporary file.
    """
    try:
        os.link(temporary_path, output_path)
    except FileExistsError as error:
        raise OutputExistsError(
            f"Output file already exists and will not be overwritten: {output_path.name}"
        ) from error
    except OSError as error:
        reason = errno.errorcode.get(error.errno or 0, "unknown error")
        hint = (
            " The output directory's file system does not support hard links, which are "
            "required for safe, non-overwriting output. Choose an output directory on a local "
            "file system such as APFS or ext4."
            if error.errno in _HARD_LINK_UNSUPPORTED_ERRNOS
            else ""
        )
        raise OutputPublicationError(
            f"Output file could not be published safely: {output_path.name} ({reason}).{hint}"
        ) from error
