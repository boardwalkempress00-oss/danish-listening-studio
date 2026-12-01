"""Safe invocation of the FFmpeg and FFprobe executables.

Commands are always passed as argument lists (never through a shell), file paths are
passed as absolute ``file:`` URLs so that names beginning with ``-`` or containing ``:``
cannot be interpreted as options or protocols, stdin is closed, and every call has a
timeout. Error text is truncated and local paths are redacted to file names.
"""

import shutil
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from audio_processor.errors import ExecutableNotFoundError, ProcessTimeoutError

MAX_ERROR_DETAIL_CHARS = 500


@dataclass(frozen=True, slots=True)
class FfmpegTools:
    """Resolved paths of the FFmpeg and FFprobe executables."""

    ffmpeg: Path
    ffprobe: Path

    @classmethod
    def discover(cls) -> "FfmpegTools":
        """Locate ``ffmpeg`` and ``ffprobe`` on ``PATH``."""
        return cls(ffmpeg=_which("ffmpeg"), ffprobe=_which("ffprobe"))


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Captured result of a finished process."""

    returncode: int
    stdout: str
    stderr: str


def _which(name: str) -> Path:
    found = shutil.which(name)
    if found is None:
        raise ExecutableNotFoundError(
            f"{name} was not found on PATH. Install FFmpeg (which provides ffmpeg and ffprobe) "
            "and make sure both executables are on PATH."
        )
    return Path(found)


def file_url(path: Path) -> str:
    """Return an absolute ``file:`` URL understood by FFmpeg and FFprobe."""
    return f"file:{path.resolve()}"


def run_tool(arguments: Sequence[str], *, timeout_seconds: float) -> CommandResult:
    """Run an external tool without a shell and return its captured output.

    Raises:
        ExecutableNotFoundError: The executable could not be started.
        ProcessTimeoutError: The process exceeded ``timeout_seconds`` (it is killed).
    """
    executable_name = Path(arguments[0]).name
    try:
        completed = subprocess.run(  # noqa: S603 - argument list, shell=False, trusted executable
            list(arguments),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
            shell=False,
        )
    except FileNotFoundError as error:
        raise ExecutableNotFoundError(
            f"{executable_name} could not be started; check that FFmpeg is installed."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise ProcessTimeoutError(
            f"{executable_name} did not finish within {timeout_seconds:g} seconds."
        ) from error
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def redact_paths(text: str, paths: Iterable[Path]) -> str:
    """Replace full local paths in ``text`` with file names and truncate it."""
    replacements: dict[str, str] = {}
    for path in paths:
        for variant in {str(path), str(path.resolve()), file_url(path)}:
            replacements[variant] = path.name
    # Replace longer variants first so a "file:" URL is not partially replaced.
    for variant in sorted(replacements, key=len, reverse=True):
        text = text.replace(variant, replacements[variant])
    text = " ".join(text.split())
    if len(text) > MAX_ERROR_DETAIL_CHARS:
        text = "..." + text[-MAX_ERROR_DETAIL_CHARS:]
    return text
