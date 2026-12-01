"""Tests for ``audio-processor validate`` using synthetic transcript documents."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from audio_processor import cli

pytestmark = pytest.mark.cli

runner = CliRunner(env={"COLUMNS": "120", "NO_COLOR": "1", "TERM": "dumb"})
EXAMPLES = Path(__file__).resolve().parents[3] / "packages/shared/schemas/examples"
MINIMAL: dict[str, Any] = json.loads((EXAMPLES / "transcript.v1.minimal.json").read_text())


def invoke(*args: str) -> tuple[int, str, str]:
    result = runner.invoke(cli.app, ["validate", *args], prog_name=cli.PROG_NAME)
    return result.exit_code, result.stdout, result.stderr


def write(tmp_path: Path, document: Any, name: str = "t.json") -> Path:
    path = tmp_path / name
    path.write_text(document if isinstance(document, str) else json.dumps(document))
    return path


@pytest.mark.parametrize("example", sorted(EXAMPLES.glob("*.json")), ids=lambda p: p.name)
def test_valid_examples_pass(example: Path) -> None:
    code, stdout, stderr = invoke(str(example))

    assert code == 0
    assert stdout.startswith(f"Valid transcript {example.name}")
    assert "Schema version:   1.0.0" in stdout
    assert stderr == ""


def test_valid_json_summary(tmp_path: Path) -> None:
    code, stdout, _ = invoke(str(write(tmp_path, MINIMAL)), "--json")

    summary = json.loads(stdout)
    assert code == 0
    assert stdout.count("\n") == 1
    assert summary["status"] == "valid"
    assert summary["command"] == "validate"
    assert summary["transcript"] == {
        "schema_version": "1.0.0",
        "transcript_id": MINIMAL["transcript_id"],
        "language": "da",
        "duration_ms": 4200,
        "segment_count": 3,
        "word_count": 4,
    }
    assert summary["error"] is None


def test_quiet_valid_prints_nothing(tmp_path: Path) -> None:
    assert invoke(str(write(tmp_path, MINIMAL)), "--quiet") == (0, "", "")


def _with(**changes: Any) -> dict[str, Any]:
    return {**MINIMAL, **changes}


def _bad_word_timing() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(json.dumps(MINIMAL))
    word = document["segments"][0]["words"][2]  # last word of a segment ending at 1900 ms
    word["start_ms"], word["end_ms"] = 1950, 2100  # entirely after its segment ends
    return document


@pytest.mark.parametrize(
    ("document", "error_type", "fragment"),
    [
        (_with(schema_version="2.0.0"), "UnsupportedSchemaVersionError", "not supported"),
        (_with(schema_version="1.1.0"), "UnsupportedSchemaVersionError", "not supported"),
        ("{not json", "TranscriptContractError", "not valid standard JSON"),
        (json.dumps(MINIMAL).replace("0.98", "NaN"), "TranscriptContractError", "NaN"),
        (json.dumps(MINIMAL).replace("0.98", "Infinity"), "TranscriptContractError", "Infinity"),
        (_bad_word_timing(), "TranscriptContractError", "outside its segment"),
        (_with(transcript_id="nope"), "TranscriptContractError", "transcript_id"),
        (_with(extra_field=1), "TranscriptContractError", "extra_field"),
    ],
    ids=[
        "major-version",
        "newer-minor",
        "malformed",
        "nan",
        "infinity",
        "word-outside",
        "bad-uuid",
        "unknown-field",
    ],
)
def test_invalid_transcripts_exit_1(
    tmp_path: Path, document: Any, error_type: str, fragment: str
) -> None:
    code, stdout, stderr = invoke(str(write(tmp_path, document)), "--json")

    summary = json.loads(stdout)
    assert code == 1
    assert summary["status"] == "invalid"
    assert summary["error"]["type"] == error_type
    assert fragment in summary["error"]["message"]
    assert stderr.startswith("Error: ")


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_unreadable_input_exits_1(tmp_path: Path, kind: str) -> None:
    target = tmp_path / "t.json"
    if kind == "directory":
        target.mkdir()

    code, stdout, stderr = invoke(str(target))

    assert code == 1
    assert stdout == ""
    assert "Transcript file not found: t.json" in stderr


def test_validate_help() -> None:
    result = runner.invoke(cli.app, ["validate", "--help"], prog_name=cli.PROG_NAME)

    assert result.exit_code == 0
    assert "--json" in result.stdout
