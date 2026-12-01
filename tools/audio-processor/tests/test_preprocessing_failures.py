"""Failure scenarios using mocked subprocess responses (no FFmpeg required)."""

import errno
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from audio_processor import ffmpeg as ffmpeg_module
from audio_processor import preprocessing
from audio_processor.errors import (
    ConversionError,
    ExecutableNotFoundError,
    InvalidAudioError,
    OutputExistsError,
    OutputPublicationError,
    OutputValidationError,
    ProcessTimeoutError,
    UnsupportedFormatError,
)
from audio_processor.preprocessing import preprocess_audio, probe_audio
from tests.conftest import FAKE_TOOLS, TARGET_PROBE, ffprobe_json, partial_files

Handler = Callable[[list[str]], subprocess.CompletedProcess[str]]


Outcome = subprocess.CompletedProcess[str] | BaseException


def completed(
    stdout: str = "", stderr: str = "", returncode: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def target_of(args: list[str]) -> Path:
    """Path from the trailing ``file:`` URL argument."""
    return Path(args[-1].removeprefix("file:"))


@dataclass
class FakeSubprocess:
    """Stand-in for ``subprocess.run`` that dispatches on the executable name."""

    probe: list[Outcome] = field(default_factory=list)  # results for successive ffprobe calls
    convert: Handler | None = None
    calls: list[list[str]] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        self.kwargs.append(kwargs)
        if Path(args[0]).name == "ffprobe":
            outcome = self.probe.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        assert self.convert is not None, "unexpected ffmpeg call"
        return self.convert(args)


def write_output(args: list[str]) -> subprocess.CompletedProcess[str]:
    target_of(args).write_bytes(b"RIFF fake wav")
    return completed()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "input.mp3"
    path.write_bytes(b"pretend mp3 data")
    return path


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeSubprocess:
    instance = FakeSubprocess()
    monkeypatch.setattr("audio_processor.ffmpeg.subprocess.run", instance)
    return instance


# --- Executables ----------------------------------------------------------------------------


def test_discover_reports_missing_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("audio_processor.ffmpeg.shutil.which", lambda name: None)

    with pytest.raises(ExecutableNotFoundError, match="ffmpeg was not found on PATH"):
        ffmpeg_module.FfmpegTools.discover()


def test_discover_reports_missing_ffprobe_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "audio_processor.ffmpeg.shutil.which",
        lambda name: None if name == "ffprobe" else f"/bin/{name}",
    )

    with pytest.raises(ExecutableNotFoundError, match="ffprobe was not found"):
        ffmpeg_module.FfmpegTools.discover()


def test_probe_uses_discovery_when_no_tools_given(
    monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.setattr("audio_processor.ffmpeg.shutil.which", lambda name: None)

    with pytest.raises(ExecutableNotFoundError):
        probe_audio(source)


def test_executable_that_cannot_start(fake: FakeSubprocess, source: Path) -> None:
    fake.probe = [FileNotFoundError(errno.ENOENT, "No such file")]

    with pytest.raises(ExecutableNotFoundError, match="ffprobe could not be started"):
        probe_audio(source, tools=FAKE_TOOLS)


# --- Subprocess invocation ------------------------------------------------------------------


@pytest.mark.security
def test_subprocess_is_invoked_safely(fake: FakeSubprocess, source: Path, tmp_path: Path) -> None:
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = write_output

    preprocess_audio(source, tmp_path / "out.wav", tools=FAKE_TOOLS)

    assert len(fake.calls) == 3
    for args, kwargs in zip(fake.calls, fake.kwargs, strict=True):
        assert isinstance(args, list)
        assert kwargs["shell"] is False
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["timeout"] > 0
        # Paths are passed as absolute file: URLs, never as bare names.
        assert args[-1].startswith("file:/")
    ffmpeg_args = fake.calls[1]
    assert ffmpeg_args[ffmpeg_args.index("-ar") + 1] == "16000"
    assert ffmpeg_args[ffmpeg_args.index("-ac") + 1] == "1"
    assert ffmpeg_args[ffmpeg_args.index("-c:a") + 1] == "pcm_s16le"
    assert "-n" in ffmpeg_args
    assert "-nostdin" in ffmpeg_args


def test_conversion_timeout_scales_with_duration(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    long_probe = ffprobe_json(duration="3600.0")
    fake.probe = [
        completed(long_probe),
        completed(
            ffprobe_json(
                format_name="wav",
                codec_name="pcm_s16le",
                sample_rate="16000",
                channels=1,
                duration="3600.0",
            )
        ),
    ]
    fake.convert = write_output

    preprocess_audio(source, tmp_path / "out.wav", tools=FAKE_TOOLS)

    assert fake.kwargs[0]["timeout"] == preprocessing.DEFAULT_PROBE_TIMEOUT_SECONDS
    assert fake.kwargs[1]["timeout"] == 3600.0


def test_conversion_timeout_has_a_minimum_and_can_be_overridden(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)] * 2
    fake.convert = write_output

    preprocess_audio(source, tmp_path / "a.wav", tools=FAKE_TOOLS)
    preprocess_audio(source, tmp_path / "b.wav", tools=FAKE_TOOLS, conversion_timeout_seconds=7)

    assert fake.kwargs[1]["timeout"] == preprocessing.MIN_CONVERSION_TIMEOUT_SECONDS
    assert fake.kwargs[4]["timeout"] == 7


# --- Timeouts -------------------------------------------------------------------------------


def test_probe_timeout(fake: FakeSubprocess, source: Path) -> None:
    fake.probe = [subprocess.TimeoutExpired(cmd="ffprobe", timeout=30)]

    with pytest.raises(ProcessTimeoutError, match="ffprobe did not finish within 30 seconds"):
        probe_audio(source, tools=FAKE_TOOLS)


@pytest.mark.security
def test_conversion_timeout_cleans_up_partial_output(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    def write_then_time_out(args: list[str]) -> subprocess.CompletedProcess[str]:
        target_of(args).write_bytes(b"half written")
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=120)

    fake.probe = [completed(ffprobe_json())]
    fake.convert = write_then_time_out
    output = tmp_path / "out.wav"

    with pytest.raises(ProcessTimeoutError, match="ffmpeg did not finish"):
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert not output.exists()
    assert partial_files(tmp_path) == []


# --- Invalid or corrupted input -------------------------------------------------------------


@pytest.mark.security
def test_ffprobe_failure_is_reported_without_full_path(fake: FakeSubprocess, source: Path) -> None:
    fake.probe = [
        completed(
            stderr=f"file:{source.resolve()}: Invalid data found when processing input",
            returncode=1,
        )
    ]

    with pytest.raises(InvalidAudioError) as exc_info:
        probe_audio(source, tools=FAKE_TOOLS)

    message = str(exc_info.value)
    assert "input.mp3: could not read audio" in message
    assert "Invalid data found" in message
    assert str(source.parent) not in message


def test_ffprobe_failure_without_stderr_reports_exit_code(
    fake: FakeSubprocess, source: Path
) -> None:
    fake.probe = [completed(returncode=183)]

    with pytest.raises(InvalidAudioError, match="exit code 183"):
        probe_audio(source, tools=FAKE_TOOLS)


@pytest.mark.parametrize(
    ("stdout", "match"),
    [
        ("not json", "invalid metadata"),
        ('{"streams": []}', "invalid metadata"),  # missing format section
        ('{"streams": [{"index": "x"}], "format": {"format_name": "mp3"}}', "invalid metadata"),
        (ffprobe_json(sample_rate="abc"), "invalid metadata"),
        (ffprobe_json(codec_type="video"), "no audio stream"),
        (ffprobe_json(duration=None), r"missing or invalid \(duration_seconds\)"),
        (ffprobe_json(duration="N/A"), r"missing or invalid \(duration_seconds\)"),
        (ffprobe_json(duration="0.0"), r"missing or invalid \(duration_seconds\)"),
        (ffprobe_json(channels=0), r"missing or invalid \(channels\)"),
        (ffprobe_json(sample_rate="N/A"), r"missing or invalid \(sample_rate\)"),
        (ffprobe_json(codec_name="N/A"), r"missing or invalid \(codec_name\)"),
    ],
    ids=[
        "not-json",
        "missing-format",
        "invalid-stream",
        "non-numeric-sample-rate",
        "no-audio-stream",
        "missing-duration",
        "duration-not-available",
        "zero-duration",
        "zero-channels",
        "sample-rate-not-available",
        "codec-not-available",
    ],
)
def test_invalid_metadata_is_rejected(
    fake: FakeSubprocess, source: Path, stdout: str, match: str
) -> None:
    fake.probe = [completed(stdout)]

    with pytest.raises(InvalidAudioError, match=match):
        probe_audio(source, tools=FAKE_TOOLS)


def test_stream_duration_is_used_when_format_duration_missing(
    fake: FakeSubprocess, source: Path
) -> None:
    video = {"index": 1, "codec_type": "video", "codec_name": "mjpeg"}
    second_audio = {
        "index": 2,
        "codec_type": "audio",
        "codec_name": "mp3",
        "sample_rate": "8000",
        "channels": 1,
    }
    document = ffprobe_json(duration=None, extra_streams=[video, second_audio])
    document = document.replace(
        '"bit_rate": "128000"}', '"bit_rate": "128000", "duration": "5.5"}', 1
    )
    fake.probe = [completed(document)]

    metadata = probe_audio(source, tools=FAKE_TOOLS)

    assert metadata.duration_seconds == 5.5
    assert metadata.audio_stream_count == 2
    assert metadata.sample_rate == 44100  # first audio stream is used


def test_unsupported_container_is_rejected(fake: FakeSubprocess, source: Path) -> None:
    fake.probe = [completed(ffprobe_json(format_name="ogg", codec_name="vorbis"))]

    with pytest.raises(UnsupportedFormatError, match="container format 'ogg'"):
        probe_audio(source, tools=FAKE_TOOLS)


# --- Conversion and output validation -------------------------------------------------------


@pytest.mark.security
def test_ffmpeg_failure_cleans_up_and_redacts(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    def fail(args: list[str]) -> subprocess.CompletedProcess[str]:
        target = target_of(args)
        target.write_bytes(b"partial")
        return completed(stderr=f"Error while decoding {args[args.index('-i') + 1]}", returncode=1)

    fake.probe = [completed(ffprobe_json())]
    fake.convert = fail
    output = tmp_path / "out.wav"

    with pytest.raises(ConversionError, match=r"could not convert input\.mp3") as exc_info:
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert str(tmp_path) not in str(exc_info.value)
    assert not output.exists()
    assert partial_files(tmp_path) == []


def test_ffmpeg_failure_without_stderr_reports_exit_code(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    fake.probe = [completed(ffprobe_json())]
    fake.convert = lambda args: completed(returncode=69)

    with pytest.raises(ConversionError, match="exit code 69"):
        preprocess_audio(source, tmp_path / "out.wav", tools=FAKE_TOOLS)


@pytest.mark.parametrize(
    ("output_probe", "match"),
    [
        (
            ffprobe_json(
                format_name="wav", codec_name="pcm_s16le", sample_rate="44100", channels=1
            ),
            "sample rate 44100 Hz",
        ),
        (
            ffprobe_json(
                format_name="wav", codec_name="pcm_s16le", sample_rate="16000", channels=2
            ),
            "2 channels",
        ),
        (
            ffprobe_json(
                format_name="wav", codec_name="pcm_f32le", sample_rate="16000", channels=1
            ),
            "codec pcm_f32le",
        ),
        (
            ffprobe_json(
                format_name="aiff", codec_name="pcm_s16le", sample_rate="16000", channels=1
            ),
            "format aiff",
        ),
        (
            ffprobe_json(
                format_name="wav",
                codec_name="pcm_s16le",
                sample_rate="16000",
                channels=1,
                duration="1.0",
            ),
            "duration 1.000 s differs",
        ),
    ],
    ids=["sample-rate", "channels", "codec", "format", "truncated"],
)
def test_invalid_output_is_rejected_and_removed(
    fake: FakeSubprocess, source: Path, tmp_path: Path, output_probe: str, match: str
) -> None:
    fake.probe = [completed(ffprobe_json()), completed(output_probe)]
    fake.convert = write_output
    output = tmp_path / "out.wav"

    with pytest.raises(OutputValidationError, match=match):
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert not output.exists()
    assert partial_files(tmp_path) == []


def test_estimated_source_duration_is_not_compared(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    """An FFprobe duration estimate (raw AAC) must not cause a false validation failure."""
    estimate_warning = "Estimating duration from bitrate, this may be inaccurate"
    fake.probe = [
        completed(
            ffprobe_json(format_name="aac", codec_name="aac", duration="3000.0"),
            stderr=estimate_warning,
        ),
        completed(
            ffprobe_json(
                format_name="wav",
                codec_name="pcm_s16le",
                sample_rate="16000",
                channels=1,
                duration="2600.0",
            )
        ),
    ]
    fake.convert = write_output

    result = preprocess_audio(
        source.rename(tmp_path / "input.aac"), tmp_path / "out.wav", tools=FAKE_TOOLS
    )

    assert result.source.duration_estimated is True
    assert result.output.duration_estimated is False
    assert result.output.duration_seconds == 2600.0


@pytest.mark.security
def test_output_created_concurrently_is_not_overwritten(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out.wav"

    def race(args: list[str]) -> subprocess.CompletedProcess[str]:
        output.write_bytes(b"created by someone else")
        return write_output(args)

    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = race

    with pytest.raises(OutputExistsError):
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert output.read_bytes() == b"created by someone else"
    assert partial_files(tmp_path) == []


@pytest.fixture
def forbid_rename(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if any overwriting move operation is used for publication."""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("rename/replace/move must never be used to publish output")

    for target in (
        "os.rename",
        "os.replace",
        "pathlib.Path.rename",
        "pathlib.Path.replace",
        "shutil.move",
    ):
        monkeypatch.setattr(target, forbidden)


@pytest.mark.usefixtures("forbid_rename")
@pytest.mark.parametrize(
    "error_number",
    [errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS],
    ids=["EPERM", "ENOTSUP", "EOPNOTSUPP", "ENOSYS"],
)
@pytest.mark.security
def test_unsupported_hard_links_fail_closed(
    fake: FakeSubprocess,
    monkeypatch: pytest.MonkeyPatch,
    source: Path,
    tmp_path: Path,
    error_number: int,
) -> None:
    def no_links(src: Path, dst: Path) -> None:
        raise OSError(error_number, os.strerror(error_number))

    monkeypatch.setattr("audio_processor.safe_output.os.link", no_links)
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = write_output
    output = tmp_path / "out.wav"

    with pytest.raises(OutputPublicationError, match="does not support hard links") as exc_info:
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert "out.wav" in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)
    assert not output.exists()
    assert partial_files(tmp_path) == []


@pytest.mark.usefixtures("forbid_rename")
@pytest.mark.security
def test_other_link_failures_fail_closed_without_file_system_hint(
    fake: FakeSubprocess, monkeypatch: pytest.MonkeyPatch, source: Path, tmp_path: Path
) -> None:
    def denied(src: Path, dst: Path) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("audio_processor.safe_output.os.link", denied)
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = write_output
    output = tmp_path / "out.wav"

    with pytest.raises(OutputPublicationError, match=r"published safely: out\.wav \(EACCES\)\.$"):
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert not output.exists()
    assert partial_files(tmp_path) == []


@pytest.mark.usefixtures("forbid_rename")
@pytest.mark.security
def test_destination_created_while_hard_links_unsupported_is_never_overwritten(
    fake: FakeSubprocess, monkeypatch: pytest.MonkeyPatch, source: Path, tmp_path: Path
) -> None:
    """Regression: the removed check-then-rename fallback could replace this file."""
    output = tmp_path / "out.wav"

    def concurrent_writer_then_unsupported(src: Path, dst: Path) -> None:
        output.write_bytes(b"created concurrently")
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr("audio_processor.safe_output.os.link", concurrent_writer_then_unsupported)
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = write_output

    with pytest.raises(OutputPublicationError):
        preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert output.read_bytes() == b"created concurrently"
    assert partial_files(tmp_path) == []


@pytest.mark.usefixtures("forbid_rename")
@pytest.mark.security
def test_successful_publication_uses_only_a_hard_link(
    fake: FakeSubprocess, source: Path, tmp_path: Path
) -> None:
    fake.probe = [completed(ffprobe_json()), completed(TARGET_PROBE)]
    fake.convert = write_output
    output = tmp_path / "out.wav"

    preprocess_audio(source, output, tools=FAKE_TOOLS)

    assert output.read_bytes() == b"RIFF fake wav"
    assert output.stat().st_nlink == 1  # temporary link removed
    assert partial_files(tmp_path) == []
