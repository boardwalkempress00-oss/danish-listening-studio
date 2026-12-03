"""``audio-processor translate`` and ``audio-processor batch`` (fake backends and runners)."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from audio_processor import cli
from audio_processor.batch import BatchOptions, BatchReport, FileResult
from audio_processor.errors import ModelNotAvailableError, OutputFileError
from audio_processor.public_transcript import dumps, loads
from tests.test_cli_transcribe import rendered_text
from tests.translation_support import FakeTranslator, minimal_transcript

pytestmark = pytest.mark.cli

runner = CliRunner(env={"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"})


def invoke(*args: str) -> tuple[int, str, str]:
    result = runner.invoke(cli.app, list(args), prog_name=cli.PROG_NAME)
    return result.exit_code, result.stdout, result.stderr


class CliTranslator(FakeTranslator):
    """Fake with the identity properties the CLI reports."""

    created: list[dict[str, Any]] = []  # noqa: RUF012 - test registry
    fail_prepare = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        CliTranslator.created.append(kwargs)
        self.model_repo = "Helsinki-NLP/opus-mt-tc-big-gmq-en"
        self.model_revision = "b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380"
        self.integrity = "verified"
        self.device: str | None = None

    def prepare(self) -> None:
        if CliTranslator.fail_prepare:
            raise ModelNotAvailableError("Translation model is not in the local cache.")
        self.device = "mps"
        super().prepare()


@pytest.fixture(autouse=True)
def fake_translator(monkeypatch: pytest.MonkeyPatch) -> None:
    CliTranslator.created = []
    CliTranslator.fail_prepare = False
    monkeypatch.setattr(cli, "MarianTranslationBackend", CliTranslator)


@pytest.fixture
def danish(tmp_path: Path) -> Path:
    path = tmp_path / "lesson.da.json"
    path.write_text(dumps(minimal_transcript()))
    return path


# --- translate --------------------------------------------------------------------------------


def test_translate_writes_english_segments(tmp_path: Path, danish: Path) -> None:
    output = tmp_path / "lesson.json"

    code, stdout, stderr = invoke("translate", str(danish), "-o", str(output))

    assert code == 0, stderr
    assert loads(output.read_bytes()).segments[0].translations["en"].text.startswith("EN(")
    text = rendered_text(stdout)
    assert "Segments translated: 2 (skipped without speech: 1)" in text
    assert "Model integrity: verified" in text
    assert "Loading translation model (offline)" in stderr
    assert CliTranslator.created == [{"model_path": None, "device": "auto"}]


def test_translate_json_summary(tmp_path: Path, danish: Path) -> None:
    output = tmp_path / "lesson.json"

    code, stdout, _ = invoke(
        "translate", str(danish), "-o", str(output), "--json", "--quiet", "--device", "cpu"
    )

    summary = json.loads(stdout)
    assert code == 0
    assert (summary["command"], summary["status"], summary["output"]) == (
        "translate",
        "succeeded",
        "lesson.json",
    )
    assert summary["summary_version"] == 1
    assert summary["translation"] == {
        "backend": "fake-translator",
        "model": "Helsinki-NLP/opus-mt-tc-big-gmq-en",
        "model_revision": "b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380",
        "integrity": "verified",
        "device": "mps",
        "target_language": "en",
        "segments_translated": 2,
        "segments_skipped": 1,
    }
    assert summary["transcript"]["segment_count"] == 3
    assert CliTranslator.created[0]["device"] == "cpu"


def test_quiet_translate_prints_nothing(tmp_path: Path, danish: Path) -> None:
    code, stdout, stderr = invoke("translate", str(danish), "-o", str(tmp_path / "x.json"), "-q")

    assert (code, stdout, stderr) == (0, "", "")


@pytest.mark.security
def test_translate_never_overwrites(tmp_path: Path, danish: Path) -> None:
    output = tmp_path / "lesson.json"
    output.write_text("keep")

    code, stdout, stderr = invoke("translate", str(danish), "-o", str(output), "--json")

    assert code == 1
    assert json.loads(stdout)["error"]["type"] == "OutputExistsError"
    assert output.read_text() == "keep"
    assert "Error:" in stderr


def test_translate_missing_input(tmp_path: Path) -> None:
    code, _, stderr = invoke(
        "translate", str(tmp_path / "absent.json"), "-o", str(tmp_path / "o.json")
    )

    assert code == 1
    assert "Transcript file not found: absent.json" in stderr


def test_translate_reports_missing_model(tmp_path: Path, danish: Path) -> None:
    CliTranslator.fail_prepare = True

    code, _, stderr = invoke("translate", str(danish), "-o", str(tmp_path / "o.json"))

    assert code == 1
    assert "not in the local cache" in stderr
    assert not (tmp_path / "o.json").exists()


def test_translate_detects_a_changed_written_file(
    tmp_path: Path, danish: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tamper(path: Path, data: bytes, *, validate: Any) -> None:
        validate(dumps(minimal_transcript()).encode())

    monkeypatch.setattr(cli, "write_new_file", tamper)

    code, _, stderr = invoke("translate", str(danish), "-o", str(tmp_path / "o.json"))

    assert code == 1
    assert "does not match" in stderr


# --- batch --------------------------------------------------------------------------------------


class FakeBatchRunner:
    instances: list["FakeBatchRunner"] = []  # noqa: RUF012 - test registry
    report = BatchReport(batch_id="abcd1234", started_at="t", translate=True)
    error: BaseException | None = None

    def __init__(self, options: BatchOptions, *, progress: Any) -> None:
        self.options = options
        self.progress = progress
        self.inputs: list[Path] = []
        FakeBatchRunner.instances.append(self)

    def run(self, inputs: list[Path]) -> tuple[BatchReport, Path]:
        if FakeBatchRunner.error is not None:
            raise FakeBatchRunner.error
        self.inputs = inputs
        self.progress("[1/1] working")
        return FakeBatchRunner.report, Path("/private/out/reports/batch-x-abcd1234.json")


@pytest.fixture
def fake_runner(monkeypatch: pytest.MonkeyPatch) -> type[FakeBatchRunner]:
    FakeBatchRunner.instances = []
    FakeBatchRunner.error = None
    FakeBatchRunner.report = BatchReport(
        batch_id="abcd1234",
        started_at="t",
        translate=True,
        status="completed",
        files=[FileResult(input_name="a.wav", status="completed")],
    )
    monkeypatch.setattr(cli, "BatchRunner", FakeBatchRunner)
    return FakeBatchRunner


def _audio_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "audio"
    directory.mkdir()
    (directory / "a.wav").write_bytes(b"x")
    return directory


def test_batch_passes_options_and_summarizes(
    tmp_path: Path, fake_runner: type[FakeBatchRunner]
) -> None:
    audio = _audio_dir(tmp_path)

    code, stdout, stderr = invoke(
        "batch",
        str(audio),
        "-o",
        str(tmp_path),
        "--model",
        "small",
        "--device",
        "cpu",
        "--mlx-cache-limit-mib",
        "2048",
        "--no-translate",
    )

    assert code == 0, stderr
    [instance] = fake_runner.instances
    assert instance.options == BatchOptions(
        output_dir=tmp_path,
        translate=False,
        model="small",
        mlx_cache_limit_mib=2048,
        translation_device="cpu",
    )
    assert [path.name for path in instance.inputs] == ["a.wav"]
    assert "Batch completed: 1 completed, 0 skipped" in stdout
    assert "Report: reports/batch-x-abcd1234.json" in stdout
    assert "[1/1] working" in stderr
    assert "/private/out" not in stdout


def test_batch_json_report(tmp_path: Path, fake_runner: type[FakeBatchRunner]) -> None:
    code, stdout, _ = invoke(
        "batch", str(_audio_dir(tmp_path)), "-o", str(tmp_path), "--json", "-q"
    )

    document = json.loads(stdout)
    assert code == 0
    assert document["report_file"] == "reports/batch-x-abcd1234.json"
    assert document["counts"]["completed"] == 1
    assert fake_runner.instances[0].options.mlx_cache_limit_mib == 1024


@pytest.mark.parametrize(
    ("status", "stop_reason", "expected"),
    [
        ("completed_with_failures", None, 1),
        ("stopped", "swap_growth", 1),
        ("stopped", "interrupted", 130),
    ],
)
def test_batch_exit_codes(
    tmp_path: Path,
    fake_runner: type[FakeBatchRunner],
    status: str,
    stop_reason: str | None,
    expected: int,
) -> None:
    fake_runner.report = BatchReport(
        batch_id="abcd1234",
        started_at="t",
        translate=True,
        status=status,  # type: ignore[arg-type]
        stop_reason=stop_reason,
        stop_detail="system-wide swap grew" if stop_reason else None,
    )

    code, stdout, _ = invoke("batch", str(_audio_dir(tmp_path)), "-o", str(tmp_path))

    assert code == expected
    if stop_reason:
        assert "Stopped: system-wide swap grew" in stdout


def test_batch_without_audio_fails(tmp_path: Path, fake_runner: type[FakeBatchRunner]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    code, _, stderr = invoke("batch", str(empty), "-o", str(tmp_path))

    assert code == 1
    assert "No supported audio files found" in stderr
    assert fake_runner.instances == []


def test_batch_reports_runner_errors(tmp_path: Path, fake_runner: type[FakeBatchRunner]) -> None:
    fake_runner.error = OutputFileError(
        "Another batch is already running on this output directory."
    )

    code, _, stderr = invoke("batch", str(_audio_dir(tmp_path)), "-o", str(tmp_path))

    assert code == 1
    assert "already running" in stderr


def test_batch_interrupted_before_the_report(
    tmp_path: Path, fake_runner: type[FakeBatchRunner]
) -> None:
    fake_runner.error = KeyboardInterrupt()

    code, _, stderr = invoke("batch", str(_audio_dir(tmp_path)), "-o", str(tmp_path))

    assert code == 130
    assert "nothing partial was published" in stderr


def test_quiet_batch_prints_nothing(tmp_path: Path, fake_runner: type[FakeBatchRunner]) -> None:
    code, stdout, stderr = invoke("batch", str(_audio_dir(tmp_path)), "-o", str(tmp_path), "-q")

    assert (code, stdout, stderr) == (0, "", "")
