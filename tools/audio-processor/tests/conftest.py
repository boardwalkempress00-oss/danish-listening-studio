"""Shared fixtures, markers and test-isolation safeguards.

Integration tests generate short synthetic audio (sine tones) with the locally installed
FFmpeg in pytest's temporary directories. No audio fixtures are stored in the repository.

Isolation safeguards (see docs/architecture/testing-strategy.md):

- Hugging Face access is offline and redirected to a temporary, empty cache for the
  whole session, so tests can neither download models nor read or modify the real cache.
- In-process network guard: Python-level IPv4/IPv6 connections and DNS lookups are
  blocked and recorded; any attempt fails the session. It does **not** cover subprocesses
  (FFmpeg, child Python interpreters) or native code that bypasses Python's ``socket``.
- Repository write guard: the session fails if any file in the repository is created,
  removed or modified (size or modification time changed), outside ignored caches, virtual
  environments and report directories. It compares metadata only and covers the
  repository tree only, not other locations such as the home directory.
- Every test must leave environment variables and the working directory unchanged.
- ``AUDIO_PROCESSOR_REQUIRE_FFMPEG=1`` turns missing FFmpeg into a session error instead
  of skipped tests; ``AUDIO_PROCESSOR_REQUIRE_MLX=1`` does the same for the MLX extra.
"""

import os
import shutil
import tempfile
from pathlib import Path

# Must happen before huggingface_hub can be imported (it reads these at import time).
_HF_VARIABLES = ("HF_HUB_OFFLINE", "HF_HOME", "HF_HUB_CACHE", "HF_HUB_DISABLE_TELEMETRY")
_SAVED_HF_ENVIRONMENT = {name: os.environ.get(name) for name in _HF_VARIABLES}
_ISOLATED_HF_HOME = Path(tempfile.mkdtemp(prefix="audio-processor-tests-hf-"))
os.environ.update(
    HF_HUB_OFFLINE="1",
    HF_HOME=str(_ISOLATED_HF_HOME),
    HF_HUB_CACHE=str(_ISOLATED_HF_HOME / "hub"),
    HF_HUB_DISABLE_TELEMETRY="1",
)

import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from collections.abc import Callable, Iterator, Sequence  # noqa: E402
from types import ModuleType  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402

from audio_processor import model_registry  # noqa: E402
from audio_processor.ffmpeg import FfmpegTools  # noqa: E402
from audio_processor.mlx_backend import is_supported_platform  # noqa: E402
from tests.mlx_support import (  # noqa: E402
    FakeMlxCore,
    FakeMlxWhisper,
    RegistryHub,
    SyntheticRegistry,
    fake_numpy,
)

FFMPEG_PATH = shutil.which("ffmpeg")
HAS_FFMPEG = FFMPEG_PATH is not None and shutil.which("ffprobe") is not None
HAS_MLX = is_supported_platform() and importlib.util.find_spec("mlx_whisper") is not None
REQUIRE_FFMPEG = os.environ.get("AUDIO_PROCESSOR_REQUIRE_FFMPEG") == "1"
REQUIRE_MLX = os.environ.get("AUDIO_PROCESSOR_REQUIRE_MLX") == "1"

#: Marks a test that needs the real FFmpeg/FFprobe executables.
requires_ffmpeg = pytest.mark.ffmpeg
#: Fixtures that imply the ffmpeg marker.
_FFMPEG_FIXTURES = frozenset({"make_audio", "real_tools", "audio"})

REPO_ROOT = Path(__file__).resolve().parents[3]
#: Directory names ignored by the repository write guard (caches, environments, reports).
_UNGUARDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        "build",
        "htmlcov",
        "test-results",
    }
)

_NETWORK_ATTEMPTS: list[str] = []
_ORIGINAL_SOCKET_METHODS: dict[str, Callable[..., Any]] = {
    "connect": socket.socket.connect,
    "connect_ex": socket.socket.connect_ex,
}
_ORIGINAL_SOCKET_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "create_connection": socket.create_connection,
    "getaddrinfo": socket.getaddrinfo,
}
_INTERNET_FAMILIES = (socket.AF_INET, socket.AF_INET6)


def _guarded_connect(name: str) -> Callable[..., Any]:
    original = _ORIGINAL_SOCKET_METHODS[name]

    def guard(self: socket.socket, *args: Any, **kwargs: Any) -> Any:
        if self.family in _INTERNET_FAMILIES:
            _NETWORK_ATTEMPTS.append(f"socket.{name}")
            raise OSError(f"Network access is blocked during tests ({name}).")
        return original(self, *args, **kwargs)  # local (AF_UNIX) sockets are allowed

    return guard


def _blocked(name: str) -> Callable[..., Any]:
    def guard(*args: Any, **kwargs: Any) -> Any:
        _NETWORK_ATTEMPTS.append(f"socket.{name}")
        raise OSError(f"Network access is blocked during tests ({name}).")

    return guard


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _loopback_method(name: str) -> Callable[..., Any]:
    original = _ORIGINAL_SOCKET_METHODS[name]

    def guard(self: socket.socket, address: Any, *args: Any, **kwargs: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else None
        if self.family in _INTERNET_FAMILIES and host not in _LOOPBACK_HOSTS:
            _NETWORK_ATTEMPTS.append(f"socket.{name}")
            raise OSError(f"Network access is blocked during tests ({name}).")
        return original(self, address, *args, **kwargs)

    return guard


def _loopback_function(name: str) -> Callable[..., Any]:
    original = _ORIGINAL_SOCKET_FUNCTIONS[name]

    def guard(address: Any, *args: Any, **kwargs: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if host not in _LOOPBACK_HOSTS:
            _NETWORK_ATTEMPTS.append(f"socket.{name}")
            raise OSError(f"Network access is blocked during tests ({name}).")
        return original(address, *args, **kwargs)

    return guard


@pytest.fixture
def loopback_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allows connections to this machine's loopback interface only (for a local fake API).
    Every other address stays blocked and still fails the session."""
    for name in _ORIGINAL_SOCKET_METHODS:
        monkeypatch.setattr(socket.socket, name, _loopback_method(name))
    for name in _ORIGINAL_SOCKET_FUNCTIONS:
        monkeypatch.setattr(socket, name, _loopback_function(name))


def _repository_files() -> dict[str, tuple[int, int]]:
    """Relative path -> (size, modification time in ns). Metadata only; never reads files."""
    files: dict[str, tuple[int, int]] = {}
    for directory, subdirectories, names in os.walk(REPO_ROOT):
        subdirectories[:] = [d for d in subdirectories if d not in _UNGUARDED_DIRS]
        for name in names:
            if not name.startswith(".coverage") and name != ".DS_Store":
                path = os.path.join(directory, name)
                status = os.lstat(path)
                files[os.path.relpath(path, REPO_ROOT)] = (status.st_size, status.st_mtime_ns)
    return files


_REPOSITORY_BEFORE: dict[str, tuple[int, int]] = {}


def pytest_configure(config: pytest.Config) -> None:
    if REQUIRE_FFMPEG and not HAS_FFMPEG:
        raise pytest.UsageError(
            "AUDIO_PROCESSOR_REQUIRE_FFMPEG=1 but ffmpeg/ffprobe are not on PATH; "
            "FFmpeg integration tests would be skipped. Install FFmpeg."
        )
    if REQUIRE_MLX and not HAS_MLX:
        raise pytest.UsageError(
            "AUDIO_PROCESSOR_REQUIRE_MLX=1 but the MLX extra is not usable here "
            "(requires macOS arm64 and `uv sync --extra mlx`)."
        )
    for name in _ORIGINAL_SOCKET_METHODS:
        setattr(socket.socket, name, _guarded_connect(name))
    for name in _ORIGINAL_SOCKET_FUNCTIONS:
        setattr(socket, name, _blocked(name))


def pytest_unconfigure(config: pytest.Config) -> None:
    for name, method in _ORIGINAL_SOCKET_METHODS.items():
        setattr(socket.socket, name, method)
    for name, function in _ORIGINAL_SOCKET_FUNCTIONS.items():
        setattr(socket, name, function)
    for name, value in _SAVED_HF_ENVIRONMENT.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    shutil.rmtree(_ISOLATED_HF_HOME, ignore_errors=True)


def pytest_report_header(config: pytest.Config) -> list[str]:
    return [
        f"audio-processor: ffmpeg={'available' if HAS_FFMPEG else 'MISSING'} "
        f"(required={REQUIRE_FFMPEG}), mlx={'available' if HAS_MLX else 'unavailable'} "
        f"(required={REQUIRE_MLX})",
        "audio-processor: Hugging Face cache isolated; in-process network blocked",
    ]


def pytest_sessionstart(session: pytest.Session) -> None:
    _REPOSITORY_BEFORE.update(_repository_files())


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    after = _repository_files()
    created = sorted(after.keys() - _REPOSITORY_BEFORE.keys())
    removed = sorted(_REPOSITORY_BEFORE.keys() - after.keys())
    modified = sorted(
        path
        for path in after.keys() & _REPOSITORY_BEFORE.keys()
        if after[path] != _REPOSITORY_BEFORE[path]
    )
    problems = []
    if _NETWORK_ATTEMPTS:
        problems.append(f"network access attempted: {sorted(set(_NETWORK_ATTEMPTS))}")
    if created or removed or modified:
        problems.append(
            f"repository files changed: created={created[:10]} removed={removed[:10]} "
            f"modified={modified[:10]}"
        )
    if problems:
        print("\nTEST ISOLATION FAILURE: " + "; ".join(problems))
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if _FFMPEG_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.ffmpeg)
        if "batch_harness" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.subprocess)  # runs scripted batch worker processes
        if item.get_closest_marker("ffmpeg") and not HAS_FFMPEG:
            item.add_marker(pytest.mark.skip(reason="FFmpeg and FFprobe are not installed"))
        if item.get_closest_marker("mlx") and not HAS_MLX:
            item.add_marker(
                pytest.mark.skip(reason="MLX Whisper extra not installed on Apple Silicon")
            )


@pytest.fixture(autouse=True)
def _environment_and_cwd_unchanged() -> Iterator[None]:
    """Fail a test that leaks environment-variable or working-directory changes."""
    ignored = {"PYTEST_CURRENT_TEST"}
    before = {k: v for k, v in os.environ.items() if k not in ignored}
    cwd = os.getcwd()
    yield
    after = {k: v for k, v in os.environ.items() if k not in ignored}
    problems = []
    if after != before:
        changed = sorted({name for name, _ in set(before.items()) ^ set(after.items())})
        problems.append(f"environment variables {changed}")
        for name in changed:  # restore, so later tests are not affected
            if name in before:
                os.environ[name] = before[name]
            else:
                os.environ.pop(name, None)
    if os.getcwd() != cwd:
        problems.append("working directory")
        os.chdir(cwd)
    if problems:
        pytest.fail(f"Test leaked changes to: {', '.join(problems)} (restored).")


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


# --- Fake MLX modules and synthetic registered models (see tests/mlx_support.py) -----------


@pytest.fixture
def apple_silicon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")


@pytest.fixture
def fake_core(monkeypatch: pytest.MonkeyPatch) -> FakeMlxCore:
    core = FakeMlxCore()
    package = ModuleType("mlx")
    package.core = core  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mlx", package)
    monkeypatch.setitem(sys.modules, "mlx.core", core)
    return core


@pytest.fixture
def fake_mlx(
    monkeypatch: pytest.MonkeyPatch, apple_silicon: None, fake_core: FakeMlxCore
) -> FakeMlxWhisper:
    module = FakeMlxWhisper()
    monkeypatch.setitem(sys.modules, "mlx_whisper", module)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    return module


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SyntheticRegistry:
    """Install a synthetic registry as the backend default, with a matching offline hub."""
    synthetic = SyntheticRegistry(tmp_path / "hub")
    monkeypatch.setattr(model_registry, "TRUSTED_MODELS", tuple(synthetic.models))
    return synthetic


@pytest.fixture
def registry_hub(monkeypatch: pytest.MonkeyPatch, registry: SyntheticRegistry) -> RegistryHub:
    hub = RegistryHub(registry.cache_dir)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    return hub
