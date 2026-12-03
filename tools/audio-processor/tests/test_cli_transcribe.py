"""Tests for ``audio-processor transcribe``.

The backend is the mocked FakeBackend (no model, no inference, no Apple Silicon needed);
preprocessing uses the real FFmpeg on synthetic audio.
"""

import errno
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from typer.testing import CliRunner

from audio_processor import cli
from audio_processor.mlx_backend import (
    DEFAULT_MODEL_REPO,
    DEFAULT_MODEL_REVISION,
    MlxWhisperBackend,
    ModelProvenance,
)
from audio_processor.public_transcript import loads
from audio_processor.transcript import BackendTranscription
from tests.conftest import AudioFactory, requires_ffmpeg, sha256
from tests.test_benchmark_cli import ANSI_SGR, COLOUR_VARIABLES, strip_ansi
from tests.test_transcription import MOCK_TRANSCRIPTION, FakeBackend

pytestmark = pytest.mark.cli

runner = CliRunner(env={"COLUMNS": "120", "NO_COLOR": "1", "TERM": "dumb"})
SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[3] / "packages/shared/schemas/transcript.v1.schema.json"
    ).read_text()
)
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


class Result:
    def __init__(self, exit_code: int, stdout: str, stderr: str) -> None:
        self.exit_code, self.stdout, self.stderr = exit_code, stdout, stderr

    def summary(self) -> dict[str, Any]:
        assert self.stdout.count("\n") == 1, "stdout must hold exactly one JSON line"
        document: dict[str, Any] = json.loads(self.stdout)
        return document


#: Rich panel and rule characters that frame help and usage-error text.
_RICH_BORDERS = re.compile(r"[│╭╮╰╯─]")


def rendered_text(text: str) -> str:
    """Words of Rich-rendered output, independent of styling, borders and line wrapping.

    Typer renders help and usage errors in Rich panels wrapped at the console width. When a
    terminal is forced (``GITHUB_ACTIONS``, ``FORCE_COLOR`` or ``PY_COLORS``) and ``TERM`` is
    ``dumb``, Rich uses 80 columns regardless of ``COLUMNS``, so a phrase can be split across
    panel lines. ANSI styling is removed too, as for the benchmark CLI.
    """
    return " ".join(_RICH_BORDERS.sub(" ", strip_ansi(text)).split())


def invoke(*args: str) -> Result:
    result = runner.invoke(cli.app, list(args), prog_name=cli.PROG_NAME)
    return Result(result.exit_code, result.stdout, result.stderr)


def leftovers(directory: Path) -> list[Path]:
    return sorted(directory.glob(".*.partial*"))


@pytest.fixture
def fake_backend(monkeypatch: pytest.MonkeyPatch) -> FakeBackend:
    backend = FakeBackend()
    calls: list[dict[str, Any]] = []

    def create(selected: cli.Backend, **options: Any) -> FakeBackend:
        calls.append({"backend": selected, **options})
        return backend

    monkeypatch.setattr(cli, "create_backend", create)
    backend.creation_calls = calls  # type: ignore[attr-defined]
    return backend


@pytest.fixture
def audio(make_audio: AudioFactory) -> Path:
    return make_audio("Dansk lyd æøå.wav", "wav")


# --- Help and arguments ---------------------------------------------------------------------


def test_transcribe_help_documents_options() -> None:
    result = invoke("transcribe", "--help")
    help_text = rendered_text(result.stdout)

    assert result.exit_code == 0
    for option in (
        "--output",
        "--backend",
        "--model",
        "--model-revision",
        "--model-path",
        "--transcript-id",
        "--quiet",
        "--json",
        "mlx-whisper",
        "--mlx-cache-limit-mib",
        "--no-mlx-cache-limit",
        "small, medium; default: medium",
    ):
        assert option in help_text


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--model-path", ".", "--model", "a/b"], "--model-path"),
        (["--model-path", ".", "--model-revision", "main"], "--model-path"),
        (["--transcript-id", "not-a-uuid"], "--transcript-id"),
        (["--model", "/Users/someone/model"], "not a Hugging Face repository ID"),
        (["--model", "./owner/name"], "not a Hugging Face repository ID"),
        (["--model-revision", "bad revision"], "Invalid value for --model-revision"),
        (["--backend", "whisper-cpp"], "--backend"),
        (["--model", "large-v3"], "reserved for benchmarking"),
        (["--model", "tiny"], "'tiny' is not a Hugging Face repository ID"),
        (["--model", "medium", "--model-revision", "main"], "--model-revision"),
        (["--model-revision", "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e"], "--model small"),
        (["--mlx-cache-limit-mib", "0"], "--mlx-cache-limit-mib"),
        (["--mlx-cache-limit-mib", "65537"], "--mlx-cache-limit-mib"),
        (["--mlx-cache-limit-mib", "lots"], "--mlx-cache-limit-mib"),
        (["--mlx-cache-limit-mib", "512", "--no-mlx-cache-limit"], "--no-mlx-cache-limit"),
    ],
    ids=[
        "path+model",
        "path+revision",
        "bad-uuid",
        "absolute-path-model",
        "relative-path-model",
        "bad-revision",
        "unknown-backend",
        "benchmark-only-alias",
        "unknown-alias",
        "alias+revision",
        "fallback-pin-without-model",
        "cache-zero",
        "cache-too-large",
        "cache-not-a-number",
        "cache-conflict",
    ],
)
def test_invalid_arguments_exit_2_without_stdout(
    tmp_path: Path, args: list[str], message: str
) -> None:
    result = invoke(
        "transcribe", str(tmp_path / "in.wav"), "-o", str(tmp_path / "o.json"), "--json", *args
    )

    assert result.exit_code == 2
    assert result.stdout == ""
    assert message in rendered_text(result.stderr)
    assert list(tmp_path.iterdir()) == []


# --- Regression: Rich wrapping when a terminal is forced (CI run #36) ----------------------

#: Multi-word phrases that a forced 80-column dumb terminal splits across panel lines.
HELP_PHRASE = "small, medium; default: medium"
ERROR_PHRASE = "reserved for benchmarking"


def test_rendered_text_joins_wrapped_panel_lines_and_removes_styling() -> None:
    wrapped = (
        "╭─ Error ─────╮\n│ Model alias 'large-v3' is \x1b[1mreserved\x1b[0m for   │\n"
        "│ benchmarking; production │\n╰─────────────╯\n"
    )

    assert rendered_text(wrapped) == (
        "Error Model alias 'large-v3' is reserved for benchmarking; production"
    )


@pytest.mark.parametrize(
    ("term", "dumb"),
    [("dumb", True), ("xterm-256color", False)],
    ids=["dumb-terminal-80-columns", "styled-terminal"],
)
def test_forced_terminal_output_is_checked_independently_of_wrapping_and_styling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, term: str, dumb: bool
) -> None:
    """In-process reproduction: Typer forces a terminal, as with GITHUB_ACTIONS or FORCE_COLOR.

    With TERM=dumb (the CLI test runner's setting) Rich ignores COLUMNS, uses 80 columns and
    no styling: the CI failure. With a capable TERM it honours COLUMNS but adds ANSI styling.
    """
    monkeypatch.setattr("typer.rich_utils.FORCE_TERMINAL", True)
    forced = CliRunner(env={"COLUMNS": "120", "TERM": term, "NO_COLOR": None})

    help_result = forced.invoke(cli.app, ["transcribe", "--help"], prog_name=cli.PROG_NAME)
    error = forced.invoke(
        cli.app,
        [
            "transcribe",
            str(tmp_path / "in.wav"),
            "-o",
            str(tmp_path / "o.json"),
            "--model",
            "large-v3",
        ],
        prog_name=cli.PROG_NAME,
    )

    # The condition is really reproduced.
    width = max(len(line) for line in strip_ansi(help_result.stdout).splitlines())
    assert width == (80 if dumb else 120)
    assert (ANSI_SGR.search(help_result.stdout) is None) is dumb
    if dumb:
        assert HELP_PHRASE not in help_result.stdout
        assert ERROR_PHRASE not in error.stderr
    # The guarantees still hold and are checked on the rendered words.
    assert help_result.exit_code == 0
    assert HELP_PHRASE in rendered_text(help_result.stdout)
    assert (error.exit_code, error.stdout) == (2, "")
    assert ERROR_PHRASE in rendered_text(error.stderr)
    assert "Invalid value for --model" in rendered_text(error.stderr)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("colour_environment", "forced"),
    [
        ({}, False),
        ({"GITHUB_ACTIONS": "true"}, True),
        ({"FORCE_COLOR": "1"}, True),
        ({"PY_COLORS": "1"}, True),
    ],
    ids=["plain", "github-actions", "force-color", "py-colors"],
)
def test_cli_text_is_readable_in_ci_like_terminal_environments(
    tmp_path: Path, colour_environment: dict[str, str], forced: bool
) -> None:
    """End-to-end in a fresh interpreter, as CI runs it (Typer reads these at import)."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in COLOUR_VARIABLES and not key.startswith("_TYPER")
    }
    environment.update({"COLUMNS": "120", "TERM": "dumb", **colour_environment})

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "audio_processor", *args],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=60,
        )

    help_result = run("transcribe", "--help")
    error = run(
        "transcribe",
        str(tmp_path / "in.wav"),
        "-o",
        str(tmp_path / "o.json"),
        "--model",
        "large-v3",
    )

    assert help_result.returncode == 0
    assert HELP_PHRASE in rendered_text(help_result.stdout)
    assert (error.returncode, error.stdout) == (2, "")
    assert ERROR_PHRASE in rendered_text(error.stderr)
    # The unnormalised check fails exactly when a dumb terminal is forced (the CI condition).
    assert (HELP_PHRASE in help_result.stdout) is not forced
    assert list(tmp_path.iterdir()) == []


def test_missing_output_option_exits_2() -> None:
    result = invoke("transcribe", "in.wav")

    assert result.exit_code == 2
    assert "--output" in rendered_text(result.stderr)


def test_model_options_are_passed_to_backend_factory(
    fake_backend: FakeBackend, tmp_path: Path
) -> None:
    invoke(
        "transcribe",
        str(tmp_path / "missing.wav"),
        "-o",
        str(tmp_path / "o.json"),
        "--model",
        "someone/whisper-da",
        "--model-revision",
        "v2",
    )

    assert fake_backend.creation_calls == [  # type: ignore[attr-defined]
        {
            "backend": cli.Backend.MLX_WHISPER,
            "model": "someone/whisper-da",
            "revision": "v2",
            "model_path": None,
            "mlx_cache_limit_mib": 1024,
        }
    ]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], {"model": None, "revision": None, "mlx_cache_limit_mib": 1024}),
        (["--model", "small"], {"model": "small", "revision": None, "mlx_cache_limit_mib": 1024}),
        (["--mlx-cache-limit-mib", "2048"], {"model": None, "mlx_cache_limit_mib": 2048}),
        (["--no-mlx-cache-limit"], {"model": None, "mlx_cache_limit_mib": None}),
        (
            ["--model-path", "models/x", "--no-mlx-cache-limit"],
            {"model": None, "model_path": Path("models/x"), "mlx_cache_limit_mib": None},
        ),
    ],
    ids=["defaults", "fallback-alias", "cache-limit", "cache-unchanged", "local-path"],
)
def test_selection_and_cache_options_are_passed_to_backend_factory(
    fake_backend: FakeBackend, tmp_path: Path, args: list[str], expected: dict[str, Any]
) -> None:
    invoke("transcribe", str(tmp_path / "missing.wav"), "-o", str(tmp_path / "o.json"), *args)

    [call] = fake_backend.creation_calls  # type: ignore[attr-defined]
    assert {key: call[key] for key in expected} == expected


def test_default_backend_is_pinned_mlx_whisper_medium() -> None:
    backend = cli.create_backend(
        cli.Backend.MLX_WHISPER, model=None, revision=None, model_path=None
    )

    assert isinstance(backend, MlxWhisperBackend)
    assert backend.model_id == f"{DEFAULT_MODEL_REPO}@{DEFAULT_MODEL_REVISION}"
    assert DEFAULT_MODEL_REPO == "mlx-community/whisper-medium-mlx"
    assert backend.provenance.alias == "medium"
    assert backend.provenance.mlx_cache_limit_mib == 1024


# --- Successful transcription (mocked backend) ----------------------------------------------


@requires_ffmpeg
@pytest.mark.security
def test_transcribe_writes_valid_transcript(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    original = sha256(audio)
    output = tmp_path / "out" / "lesson.json"
    output.parent.mkdir()

    result = invoke("transcribe", str(audio), "-o", str(output))

    assert result.exit_code == 0, result.stderr
    assert "Transcribed Dansk lyd æøå.wav -> lesson.json" in result.stdout
    assert "Schema version:   1.0.0" in result.stdout
    assert "Segments / words: 2 / 3" in result.stdout
    assert "not measured accuracy" in result.stdout
    assert "Transcribing Dansk lyd æøå.wav" in result.stderr
    assert str(tmp_path) not in result.stdout + result.stderr  # names only, no paths
    transcript = loads(output.read_bytes())
    assert [s.text for s in transcript.segments] == ["Hej verden.", "Godmorgen."]
    assert VALIDATOR.is_valid(json.loads(output.read_text()))
    assert sha256(audio) == original
    assert leftovers(output.parent) == []


@requires_ffmpeg
def test_json_mode_prints_exactly_one_summary_document(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    result = invoke("transcribe", str(audio), "-o", str(tmp_path / "t.json"), "--json")

    assert result.exit_code == 0
    summary = result.summary()
    assert summary["summary_version"] == 1
    assert summary["command"] == "transcribe"
    assert summary["status"] == "succeeded"
    assert (summary["input"], summary["output"]) == ("Dansk lyd æøå.wav", "t.json")
    assert summary["transcript"]["segment_count"] == 2
    assert summary["transcript"]["word_count"] == 3
    assert summary["transcript"]["schema_version"] == "1.0.0"
    # Version 1 fields are unchanged; the provenance fields are optional additions that
    # are null for a backend without provenance.
    assert summary["model"] == {
        "backend": "fake",
        "model": "fake/model",
        "model_revision": "test",
        "alias": None,
        "integrity": None,
        "mlx_cache_limit_mib": None,
        "mlx_cache_setting": None,
    }
    assert summary["timestamps"] == {
        "status": "valid",
        "warnings": 0,
        "normalization_actions_applied": 0,
    }
    assert summary["error"] is None
    assert summary["processing_seconds"] > 0
    assert "Transcribing" in result.stderr  # progress goes to stderr only


@requires_ffmpeg
def test_quiet_json_mode_has_empty_stderr(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    result = invoke("transcribe", str(audio), "-o", str(tmp_path / "t.json"), "--json", "--quiet")

    assert result.exit_code == 0
    assert result.summary()["status"] == "succeeded"
    assert result.stderr == ""


@requires_ffmpeg
def test_quiet_human_mode_prints_nothing(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    result = invoke("transcribe", str(audio), "-o", str(tmp_path / "t.json"), "-q")

    assert result.exit_code == 0
    assert (result.stdout, result.stderr) == ("", "")
    assert (tmp_path / "t.json").is_file()


@requires_ffmpeg
def test_caller_supplied_transcript_id_is_used(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    result = invoke(
        "transcribe",
        str(audio),
        "-o",
        str(tmp_path / "t.json"),
        "--json",
        "--transcript-id",
        "7C9E6679-7425-40DE-944B-E07FC1F90AE7",
    )

    expected = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    assert result.summary()["transcript"]["transcript_id"] == expected
    assert loads((tmp_path / "t.json").read_bytes()).transcript_id == expected


@requires_ffmpeg
def test_repeated_transcription_is_deterministic(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"

    invoke("transcribe", str(audio), "-o", str(first), "-q")
    invoke("transcribe", str(audio), "-o", str(second), "-q")

    assert first.read_bytes() == second.read_bytes()
    assert uuid.UUID(loads(first.read_bytes()).transcript_id).version == 5


@requires_ffmpeg
def test_valid_silence_is_exported(fake_backend: FakeBackend, audio: Path, tmp_path: Path) -> None:
    fake_backend.result = BackendTranscription(language="da", text="", segments=())

    result = invoke("transcribe", str(audio), "-o", str(tmp_path / "t.json"), "--json")

    assert result.exit_code == 0
    assert result.summary()["timestamps"]["status"] == "no_speech"
    assert result.summary()["transcript"]["segment_count"] == 0
    assert loads((tmp_path / "t.json").read_bytes()).segments == ()


# --- Failures (exit 1, no output, no temporary files) ---------------------------------------


@requires_ffmpeg
@pytest.mark.security
def test_invalid_timestamps_are_rejected(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    fake_backend.result = MOCK_TRANSCRIPTION.model_copy(
        update={"segments": tuple(reversed(MOCK_TRANSCRIPTION.segments))}
    )

    result = invoke("transcribe", str(audio), "-o", str(tmp_path / "t.json"), "--json")

    assert result.exit_code == 1
    summary = result.summary()
    assert summary["status"] == "failed"
    assert summary["error"]["type"] == "TimestampValidationError"
    assert summary["transcript"] is None
    assert "Error:" in result.stderr
    assert not (tmp_path / "t.json").exists()
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize(
    ("output_name", "error_type"),
    [("t.txt", "OutputFileError"), ("missing-dir/t.json", "OutputFileError")],
)
def test_invalid_output_is_rejected_before_transcription(
    fake_backend: FakeBackend, tmp_path: Path, output_name: str, error_type: str
) -> None:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF")

    result = invoke("transcribe", str(source), "-o", str(tmp_path / output_name), "--json")

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == error_type
    assert fake_backend.calls == []


def test_missing_input_is_reported(fake_backend: FakeBackend, tmp_path: Path) -> None:
    result = invoke(
        "transcribe", str(tmp_path / "missing.wav"), "-o", str(tmp_path / "t.json"), "--json"
    )

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == "InputFileError"
    assert not (tmp_path / "t.json").exists()


@pytest.mark.security
def test_existing_output_is_never_modified(fake_backend: FakeBackend, tmp_path: Path) -> None:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF")
    existing = tmp_path / "t.json"
    existing.write_text("keep me")

    result = invoke("transcribe", str(source), "-o", str(existing), "--json")

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == "OutputExistsError"
    assert existing.read_text() == "keep me"
    assert fake_backend.calls == []


@pytest.mark.security
def test_output_symlinked_to_input_is_rejected(fake_backend: FakeBackend, tmp_path: Path) -> None:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF")
    (tmp_path / "t.json").symlink_to(source)

    result = invoke("transcribe", str(source), "-o", str(tmp_path / "t.json"), "--json")

    assert result.exit_code == 1
    assert "same file as the input" in result.summary()["error"]["message"]
    assert source.read_bytes() == b"RIFF"


@requires_ffmpeg
@pytest.mark.security
def test_concurrently_created_output_is_kept(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "t.json"
    real_link = os.link

    def race(source: Path, target: Path) -> None:
        if Path(target) == output:
            output.write_text("written by another process")
        real_link(source, target)

    monkeypatch.setattr("audio_processor.safe_output.os.link", race)

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == "OutputExistsError"
    assert output.read_text() == "written by another process"
    assert leftovers(tmp_path) == []


@requires_ffmpeg
@pytest.mark.security
def test_unsupported_file_system_fails_closed(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "t.json"
    real_link = os.link

    def no_links_for_json(source: Path, target: Path) -> None:
        if str(target).endswith(".json"):
            raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))
        real_link(source, target)  # preprocessing's WAV publication still works

    monkeypatch.setattr("audio_processor.safe_output.os.link", no_links_for_json)

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == "OutputPublicationError"
    assert not output.exists()
    assert leftovers(tmp_path) == []


@requires_ffmpeg
@pytest.mark.security
def test_interruption_exits_130_and_cleans_up(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path
) -> None:
    fake_backend.error = KeyboardInterrupt()
    work = tmp_path / "out"
    work.mkdir()

    result = invoke("transcribe", str(audio), "-o", str(work / "t.json"), "--json")

    assert result.exit_code == 130
    assert result.summary()["status"] == "interrupted"
    assert result.summary()["error"]["type"] == "KeyboardInterrupt"
    assert result.summary()["output"] is None
    assert "Interrupted before publication; nothing was published" in result.stderr
    assert list(work.iterdir()) == []


@pytest.mark.security
@requires_ffmpeg
def test_interruption_after_recorded_publication_reports_the_output(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C after this run published (and recorded) the file: it is complete and reported."""
    from audio_processor.safe_output import write_new_file as real_write_new_file

    output = tmp_path / "t.json"

    def publish_then_interrupt(*args: Any, **kwargs: Any) -> None:
        real_write_new_file(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr("audio_processor.pipeline.write_new_file", publish_then_interrupt)

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 130
    assert result.summary()["status"] == "interrupted"
    assert result.summary()["output"] == "t.json"
    assert "t.json was published by this run and is complete" in result.stderr
    assert loads(output.read_bytes()).segments  # complete and valid
    assert leftovers(tmp_path) == []


@pytest.mark.security
@requires_ffmpeg
def test_interruption_at_the_publication_moment_is_not_claimed(
    fake_backend: FakeBackend, audio: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C between the atomic link and recording it: the file exists but is not claimed."""
    output = tmp_path / "t.json"
    real_link = os.link

    def link_then_interrupt(source: Path, target: Path) -> None:
        real_link(source, target)
        if Path(target) == output:
            raise KeyboardInterrupt

    monkeypatch.setattr("audio_processor.safe_output.os.link", link_then_interrupt)

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 130
    assert result.summary()["output"] is None
    assert "this run did not confirm publication, but t.json exists" in result.stderr
    assert loads(output.read_bytes()).segments  # it is in fact complete: linked atomically
    assert leftovers(tmp_path) == []


@pytest.mark.security
@requires_ffmpeg
def test_file_created_by_another_process_during_interruption_is_never_claimed(
    audio: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: an existing destination is not evidence that this run published it."""
    output = tmp_path / "t.json"

    class OtherProcessThenInterrupt(FakeBackend):
        def transcribe(self, audio_path: Path, options: Any) -> BackendTranscription:
            output.write_text("written by another process")
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "create_backend", lambda *args, **kwargs: OtherProcessThenInterrupt())

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 130
    assert result.summary()["output"] is None
    assert "published by this run" not in result.stderr
    assert "this run did not confirm publication" in result.stderr
    assert output.read_text() == "written by another process"
    assert leftovers(tmp_path) == []


def test_unusable_local_model_name_is_rejected_before_transcription(tmp_path: Path) -> None:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF")
    model_dir = tmp_path / "my model æ"
    model_dir.mkdir()

    result = invoke(
        "transcribe",
        str(source),
        "-o",
        str(tmp_path / "t.json"),
        "--model-path",
        str(model_dir),
        "--json",
    )

    assert result.exit_code == 1
    assert result.summary()["error"]["type"] == "TranscriptContractError"
    assert result.summary()["model"]["model"] == "local:my model æ"


# --- Optional dependency and model errors through the real backend --------------------------


def _audio_file(tmp_path: Path) -> Path:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF")
    return source


def test_missing_optional_dependency_is_actionable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)

    result = invoke(
        "transcribe", str(_audio_file(tmp_path)), "-o", str(tmp_path / "t.json"), "--json"
    )

    assert result.exit_code == 1
    error = result.summary()["error"]
    assert error["type"] == "BackendUnavailableError"
    assert "uv sync --locked --extra mlx" in error["message"]


def test_unsupported_platform_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    result = invoke("transcribe", str(_audio_file(tmp_path)), "-o", str(tmp_path / "t.json"))

    assert result.exit_code == 1
    assert "requires macOS on Apple Silicon" in result.stderr


def test_missing_model_guidance_names_exact_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests.mlx_support import FakeHub, FakeMlxWhisper, fake_numpy

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    monkeypatch.setitem(sys.modules, "mlx_whisper", FakeMlxWhisper())
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    monkeypatch.setitem(sys.modules, "huggingface_hub", FakeHub(snapshot=None))

    result = invoke(
        "transcribe", str(_audio_file(tmp_path)), "-o", str(tmp_path / "t.json"), "--json"
    )

    assert result.exit_code == 1
    message = result.summary()["error"]["message"]
    assert "never downloaded automatically" in message
    assert (
        f"hf download {DEFAULT_MODEL_REPO} --revision {DEFAULT_MODEL_REVISION} "
        "config.json weights.npz"
    ) in message
    assert result.summary()["model"] == {
        "backend": "mlx-whisper",
        "model": DEFAULT_MODEL_REPO,
        "model_revision": DEFAULT_MODEL_REVISION,
        "alias": "medium",
        "integrity": "pending",  # never verified: the model is not in the cache
        "mlx_cache_limit_mib": 1024,
        "mlx_cache_setting": "limited",
    }


# --- Model provenance in summaries and end-to-end runs with synthetic registered models ---


class ProvenanceBackend(FakeBackend):
    """A fake backend that reports provenance like the MLX backend."""

    def __init__(self, provenance: ModelProvenance) -> None:
        super().__init__()
        self.provenance = provenance


def _provenance(**changes: Any) -> ModelProvenance:
    values: dict[str, Any] = {
        "alias": "medium",
        "integrity": "verified",
        "integrity_basis": "registered-pin",
        "verification_seconds": 0.5,
        "mlx_cache_limit_mib": 1024,
    }
    return ModelProvenance(**{**values, **changes})


@requires_ffmpeg
def test_summary_reports_alias_integrity_and_cache_configuration(
    monkeypatch: pytest.MonkeyPatch, audio: Path, tmp_path: Path
) -> None:
    backend = ProvenanceBackend(_provenance())
    monkeypatch.setattr(cli, "create_backend", lambda *args, **kwargs: backend)

    json_result = invoke("transcribe", str(audio), "-o", str(tmp_path / "a.json"), "--json")
    human = invoke("transcribe", str(audio), "-o", str(tmp_path / "b.json"))

    summary = json_result.summary()
    assert summary["summary_version"] == 1
    assert summary["model"] == {
        "backend": "fake",
        "model": "fake/model",
        "model_revision": "test",
        "alias": "medium",
        "integrity": "verified",
        "mlx_cache_limit_mib": 1024,
        "mlx_cache_setting": "limited",
    }
    assert "Model integrity:  verified (medium)" in human.stdout
    assert "MLX cache limit:  1024 MiB" in human.stdout
    assert "Warning" not in human.stderr


@requires_ffmpeg
def test_unverified_model_and_unchanged_cache_are_reported(
    monkeypatch: pytest.MonkeyPatch, audio: Path, tmp_path: Path
) -> None:
    backend = ProvenanceBackend(
        _provenance(
            alias=None,
            integrity="unverified",
            integrity_basis="custom-repository",
            verification_seconds=None,
            mlx_cache_limit_mib=None,
        )
    )
    monkeypatch.setattr(cli, "create_backend", lambda *args, **kwargs: backend)

    json_result = invoke("transcribe", str(audio), "-o", str(tmp_path / "a.json"), "--json")
    human = invoke("transcribe", str(audio), "-o", str(tmp_path / "b.json"))
    quiet = invoke("transcribe", str(audio), "-o", str(tmp_path / "c.json"), "--json", "-q")

    model = json_result.summary()["model"]
    assert (model["integrity"], model["alias"]) == ("unverified", None)
    assert (model["mlx_cache_limit_mib"], model["mlx_cache_setting"]) == (None, "unchanged")
    assert "Warning: model integrity is not verified (custom-repository)" in human.stderr
    assert "Model integrity:  unverified" in human.stdout
    assert "MLX cache limit:  unchanged (existing MLX setting)" in human.stdout
    assert quiet.stderr == ""  # quiet mode suppresses the warning; JSON still reports it
    assert quiet.summary()["model"]["integrity"] == "unverified"


@pytest.fixture
def synthetic_mlx(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, Any, Any]:
    """The real MLX backend on synthetic registered models with fake MLX modules."""
    from audio_processor import model_registry
    from tests.mlx_support import (
        FakeMlxCore,
        FakeMlxWhisper,
        RegistryHub,
        SyntheticRegistry,
        fake_numpy,
    )

    registry = SyntheticRegistry(tmp_path / "hub")
    monkeypatch.setattr(model_registry, "TRUSTED_MODELS", tuple(registry.models))
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    whisper, core = FakeMlxWhisper(), FakeMlxCore()
    package = ModuleType("mlx")
    package.core = core  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mlx_whisper", whisper)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy())
    monkeypatch.setitem(sys.modules, "mlx", package)
    monkeypatch.setitem(sys.modules, "mlx.core", core)
    hub = RegistryHub(registry.cache_dir)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    return registry, whisper, core


@requires_ffmpeg
@pytest.mark.security
def test_verified_default_model_publishes_a_v1_transcript(
    synthetic_mlx: tuple[Any, Any, Any], audio: Path, tmp_path: Path
) -> None:
    registry, whisper, core = synthetic_mlx
    output = tmp_path / "out" / "t.json"
    output.parent.mkdir()
    original = sha256(audio)

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 0, result.stderr
    summary = result.summary()
    assert summary["model"] == {
        "backend": "mlx-whisper",
        "model": registry.medium.repo,
        "model_revision": registry.medium.revision,
        "alias": "medium",
        "integrity": "verified",
        "mlx_cache_limit_mib": 1024,
        "mlx_cache_setting": "limited",
    }
    document = json.loads(output.read_text())
    assert VALIDATOR.is_valid(document)  # public transcript v1 schema unchanged
    assert document["transcription"] == {
        "backend": "mlx-whisper",
        "model": registry.medium.repo,
        "model_revision": registry.medium.revision,
    }
    assert len(whisper.calls) == 1
    from tests.mlx_support import INITIAL_MLX_CACHE_LIMIT

    assert core.calls == [1024 * 1024 * 1024, INITIAL_MLX_CACHE_LIMIT]  # applied, restored
    assert core.limit == INITIAL_MLX_CACHE_LIMIT
    assert sha256(audio) == original
    assert leftovers(output.parent) == []
    assert str(tmp_path) not in result.stdout + result.stderr


@requires_ffmpeg
@pytest.mark.security
def test_integrity_failure_publishes_nothing_and_does_not_fall_back(
    synthetic_mlx: tuple[Any, Any, Any], audio: Path, tmp_path: Path
) -> None:
    registry, whisper, core = synthetic_mlx
    weights = registry.snapshot(registry.medium) / "weights.npz"
    data = weights.read_bytes()
    weights.resolve().write_bytes(bytes([data[0] ^ 1]) + data[1:])
    output = tmp_path / "out" / "t.json"
    output.parent.mkdir()

    result = invoke("transcribe", str(audio), "-o", str(output), "--json")

    assert result.exit_code == 1
    summary = result.summary()
    assert summary["status"] == "failed"
    assert summary["error"]["type"] == "ModelIntegrityError"
    assert summary["model"]["integrity"] == "failed"
    assert summary["model"]["alias"] == "medium"
    assert whisper.calls == []
    assert core.calls == []
    assert not output.exists()
    assert leftovers(output.parent) == []
    assert str(tmp_path) not in result.stdout + result.stderr


@requires_ffmpeg
def test_explicit_fallback_is_verified_and_reported(
    synthetic_mlx: tuple[Any, Any, Any], audio: Path, tmp_path: Path
) -> None:
    registry, whisper, _ = synthetic_mlx

    result = invoke(
        "transcribe", str(audio), "-o", str(tmp_path / "t.json"), "--json", "--model", "small"
    )
    [(_, kwargs)] = whisper.calls
    assert kwargs["path_or_hf_repo"] == str(registry.snapshot(registry.small))

    assert result.exit_code == 0, result.stderr
    model = result.summary()["model"]
    assert (model["model"], model["alias"], model["integrity"]) == (
        registry.small.repo,
        "small",
        "verified",
    )
