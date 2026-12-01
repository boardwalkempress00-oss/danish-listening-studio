"""Tests for the audio-processor command-line interface."""

import importlib
import runpy
import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

import audio_processor
from audio_processor import cli

pytestmark = pytest.mark.cli

# Fixed width and no colour so Rich-rendered help is stable across terminals and CI.
runner = CliRunner(env={"COLUMNS": "120", "NO_COLOR": "1", "TERM": "dumb"})

EXPECTED_VERSION = version("danish-audio-processor")
USAGE_ERROR = 2


def test_package_version_matches_distribution_metadata() -> None:
    assert audio_processor.__version__ == EXPECTED_VERSION
    assert audio_processor.get_version() == EXPECTED_VERSION
    assert EXPECTED_VERSION == "0.1.0"


@pytest.mark.parametrize("args", [["--help"], []], ids=["help-flag", "no-arguments"])
def test_help_lists_usage_and_options(args: list[str]) -> None:
    result = runner.invoke(cli.app, args, prog_name=cli.PROG_NAME)

    # --help exits 0; running with no arguments shows help as a usage error (exit 2).
    assert result.exit_code == (0 if args else USAGE_ERROR)
    assert "Usage: audio-processor" in result.output
    assert "--version" in result.output
    assert "--help" in result.output
    # Intentional change in Step 3.2A: the inspect and preprocess commands are listed.
    assert "inspect" in result.output
    assert "preprocess" in result.output


def test_version_prints_program_name_and_metadata_version() -> None:
    result = runner.invoke(cli.app, ["--version"], prog_name=cli.PROG_NAME)

    assert result.exit_code == 0
    assert result.output == f"audio-processor {EXPECTED_VERSION}\n"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--bogus"], "No such option: --bogus"),
        (["unexpected"], "No such command 'unexpected'"),
        (["--version=yes"], "Option '--version' does not take a value"),
    ],
    ids=["unknown-option", "unknown-command", "flag-with-value"],
)
def test_invalid_arguments_fail_with_usage_error(args: list[str], message: str) -> None:
    result = runner.invoke(cli.app, args, prog_name=cli.PROG_NAME)

    assert result.exit_code == USAGE_ERROR
    assert message in result.output


@pytest.mark.parametrize(
    ("argv", "expected_exit"),
    [(["--version"], 0), (["--help"], 0), (["--bogus"], USAGE_ERROR)],
    ids=["version", "help", "invalid"],
)
def test_main_entry_point_exit_codes(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected_exit: int
) -> None:
    monkeypatch.setattr(sys, "argv", ["audio-processor", *argv])

    with pytest.raises(SystemExit) as exc_info:
        cli.main()

    assert exc_info.value.code == expected_exit


def test_module_execution_runs_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["audio_processor", "--version"])
    monkeypatch.delitem(sys.modules, "audio_processor.__main__", raising=False)  # clean start

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("audio_processor", run_name="__main__", alter_sys=True)

    assert exc_info.value.code == 0
    assert capsys.readouterr().out == f"audio-processor {EXPECTED_VERSION}\n"


def test_importing_main_module_does_not_run_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Removed now and restored afterwards, so other tests see an unchanged sys.modules.
    monkeypatch.delitem(sys.modules, "audio_processor.__main__", raising=False)

    module = importlib.import_module("audio_processor.__main__")

    assert module.main is cli.main
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("entry", ["module", "console-script"])
@pytest.mark.subprocess
def test_installed_entry_points_in_subprocess(entry: str) -> None:
    """End-to-end check that the installed interpreter can run the CLI both ways."""
    if entry == "module":
        command = [sys.executable, "-m", "audio_processor", "--version"]
    else:
        script = shutil.which("audio-processor", path=str(Path(sys.executable).parent))
        assert script is not None, "audio-processor console script is not installed"
        command = [script, "--version"]

    completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == f"audio-processor {EXPECTED_VERSION}\n"
