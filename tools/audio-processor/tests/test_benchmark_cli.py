"""Benchmark command line: exit codes, refusals and summaries (no real models or downloads)."""

import os
import re
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from audio_processor.benchmark import cli, runner
from audio_processor.benchmark.integrity import TrustedModel, find_trusted_model, snapshot_dir
from audio_processor.benchmark.report import BenchmarkReport
from audio_processor.benchmark.runner import BenchmarkConfig
from audio_processor.benchmark.system import GIB, ResourceLimits, collect_environment
from audio_processor.benchmark.worker import DEFAULT_BACKEND_FACTORY
from audio_processor.errors import AudioProcessingError
from tests.benchmark_support import PROJECT_ROOT, FakeProbe, make_snapshot
from tests.conftest import AudioFactory

pytestmark = pytest.mark.cli

cli_runner = CliRunner(env={"COLUMNS": "120", "NO_COLOR": "1", "TERM": "dumb"})

MODULE_PROG_NAME = "python -m audio_processor.benchmark"
#: SGR (colour and style) sequences: Typer/Rich emit them when a terminal is forced, for
#: example by ``GITHUB_ACTIONS``, ``FORCE_COLOR`` or ``PY_COLORS``, even when not on a TTY.
ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
#: Variables that switch Typer/Rich colour output on or off.
COLOUR_VARIABLES = ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS", "NO_COLOR", "TTY_COMPATIBLE")


def strip_ansi(text: str) -> str:
    return ANSI_SGR.sub("", text)


def invoke(*args: str) -> tuple[int, str, str]:
    result = cli_runner.invoke(cli.app, list(args), prog_name="audio-processor-benchmark")
    return result.exit_code, result.stdout, result.stderr


def test_help_lists_the_commands() -> None:
    code, out, _ = invoke("--help")

    assert code == 0
    for command in ("run", "models", "verify"):
        assert command in out


def test_models_lists_trusted_pins_and_cache_state(tmp_path: Path) -> None:
    snapshot_dir(tmp_path, find_trusted_model("small")).mkdir(parents=True)

    code, out, _ = invoke("models", "--hf-cache", str(tmp_path))

    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("small") and lines[0].endswith(" cached")  # noqa: PT018
    assert all(line.endswith("not cached") for line in lines[1:])
    assert "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e" in lines[0]


def test_verify_reports_hashes_of_a_valid_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = make_snapshot(tmp_path)
    monkeypatch.setattr(cli, "find_trusted_model", lambda selector: model)

    code, out, _ = invoke("verify", "--model", "synthetic", "--hf-cache", str(tmp_path))

    assert code == 0
    assert (
        f"OK  weights.npz  {model.weights.size_bytes} bytes  sha256:{model.weights.sha256}" in out
    )
    assert f"Verified {model.model_id}" in out


def test_verify_fails_on_tampered_weights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = make_snapshot(tmp_path, weights=b"AAAA")
    (snapshot_dir(tmp_path, model) / "weights.npz").resolve().write_bytes(b"AAAB")
    monkeypatch.setattr(cli, "find_trusted_model", lambda selector: model)

    code, _, err = invoke("verify", "--model", "synthetic", "--hf-cache", str(tmp_path))

    assert code == 1
    assert "SHA-256" in err
    assert str(tmp_path) not in err


def test_verify_reports_a_missing_model_without_downloading(tmp_path: Path) -> None:
    code, _, err = invoke("verify", "--model", "small", "--hf-cache", str(tmp_path))

    assert code == 1
    assert "never downloaded" in err
    assert list(tmp_path.iterdir()) == []


def test_verify_refuses_untrusted_models(tmp_path: Path) -> None:
    code, _, err = invoke("verify", "--model", "openai/whisper-small@main", "--hf-cache", "x")

    assert code == 2
    assert "No trusted hashes" in err


def run_args(tmp_path: Path, *extra: str, model: str = "small") -> list[str]:
    return [
        "run",
        "--audio",
        str(tmp_path / "speech.flac"),
        "--model",
        model,
        "--output-dir",
        str(tmp_path / "results"),
        *extra,
    ]


def test_run_refuses_an_undeclared_reference(tmp_path: Path) -> None:
    reference = tmp_path / "reference.txt"
    reference.write_text("hej", encoding="utf-8")

    code, _, err = invoke(*run_args(tmp_path, "--reference", str(reference)))

    assert code == 2
    assert "human-verified" in err


def test_run_refuses_untrusted_models(tmp_path: Path) -> None:
    code, _, err = invoke(*run_args(tmp_path, model="tiny"))

    assert code == 2
    assert "No trusted hashes" in err


@pytest.mark.security
def test_run_refuses_a_repository_directory_that_git_does_not_ignore() -> None:
    unsafe = PROJECT_ROOT / "data" / "benchmarks"

    code, _, err = invoke(
        "run", "--audio", "speech.flac", "--model", "small", "--output-dir", str(unsafe)
    )

    assert code == 2
    assert "not ignored by Git" in err
    assert not unsafe.exists()


def test_run_rejects_a_disk_minimum_below_20_gib(tmp_path: Path) -> None:
    code, _, _ = invoke(*run_args(tmp_path, "--min-free-disk-gib", "10"))

    assert code == 2


def test_run_passes_options_to_the_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[BenchmarkConfig] = []

    def fake_run(config: BenchmarkConfig) -> tuple[BenchmarkReport, Path]:
        captured.append(config)
        raise AudioProcessingError("audio could not be read")

    monkeypatch.setattr(cli, "run_benchmark", fake_run)

    code, _, err = invoke(
        *run_args(tmp_path, "--cold-runs", "2", "--warm-runs", "0", "--timeout", "90"),
        "--mlx-cache-limit-mib",
        "512",
        "--max-swap-growth-gib",
        "2",
        "--min-free-disk-gib",
        "40",
    )

    assert code == 1
    assert "audio could not be read" in err
    (config,) = captured
    assert (config.process_cold_runs, config.warm_runs, config.timeout_seconds) == (2, 0, 90.0)
    assert config.mlx_cache_limit_bytes == 512 * 1024**2
    assert config.limits == ResourceLimits(
        min_free_disk_bytes=40 * GIB, max_swap_growth_bytes=2 * GIB
    )
    assert config.backend_factory == DEFAULT_BACKEND_FACTORY


def test_run_reports_invalid_configurations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(config: BenchmarkConfig) -> tuple[BenchmarkReport, Path]:
        BenchmarkConfig.model_validate({})
        raise AssertionError  # pragma: no cover - unreachable

    monkeypatch.setattr(cli, "run_benchmark", fake_run)

    code, _, err = invoke(*run_args(tmp_path))

    assert code == 2
    assert "invalid configuration" in err


# --- Summaries from real (synthetic) benchmark runs ---------------------------------------------


@pytest.fixture
def synthetic_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_audio: AudioFactory
) -> tuple[TrustedModel, list[FakeProbe]]:
    """Route ``run`` through the real runner with a synthetic model and a fake backend."""
    monkeypatch.setenv("PYTHONPATH", str(PROJECT_ROOT))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    make_audio("speech.flac", "flac")
    model = make_snapshot(tmp_path / "hub")
    probes: list[FakeProbe] = []

    def run(config: BenchmarkConfig) -> tuple[BenchmarkReport, Path]:
        probe = probes.pop(0) if probes else FakeProbe()
        update = {
            "backend_factory": "tests.benchmark_support:fake_factory",
            "limits": ResourceLimits(sample_interval_seconds=0.02),
        }
        return runner.run_benchmark(
            config.model_copy(update=update),
            probe=probe,
            environment=collect_environment(lambda arguments: None),
            registry=[model],
        )

    monkeypatch.setattr(cli, "run_benchmark", run)
    return model, probes


@pytest.mark.subprocess
def test_completed_run_prints_a_summary_without_paths(
    tmp_path: Path, synthetic_run: tuple[TrustedModel, list[FakeProbe]]
) -> None:
    code, out, _ = invoke(
        *run_args(tmp_path, "--cold-runs", "1", "--warm-runs", "1", model="synthetic"),
        "--hf-cache",
        str(tmp_path / "hub"),
    )

    assert code == 0, out
    assert ": completed" in out
    assert "synthetic: completed, integrity verified, network no_attempts, cold RTF" in out
    assert "WER unavailable" in out
    assert "reference available: False" in out
    assert "session swap (system-wide): baseline" in out
    assert "  source: commit " in out
    assert ", fingerprint " in out
    assert "thermal nominal -> nominal" in out
    assert str(tmp_path) not in out
    assert len(list((tmp_path / "results").glob("benchmark-*.json"))) == 1


def test_aborted_run_exits_with_failure(
    tmp_path: Path, synthetic_run: tuple[TrustedModel, list[FakeProbe]]
) -> None:
    synthetic_run[1].append(FakeProbe(free_disk=5 * GIB))

    code, out, _ = invoke(
        *run_args(tmp_path, model="synthetic"), "--hf-cache", str(tmp_path / "hub")
    )

    assert code == 1
    assert "aborted: disk_space" in out
    assert "synthetic: skipped [earlier_abort]" in out


def test_interrupted_run_exits_with_130(
    tmp_path: Path, synthetic_run: tuple[TrustedModel, list[FakeProbe]]
) -> None:
    synthetic_run[1].append(FakeProbe(interrupt_after=1))

    code, out, _ = invoke(
        *run_args(tmp_path, model="synthetic"), "--hf-cache", str(tmp_path / "hub")
    )

    assert code == 130
    assert "aborted: interrupted" in out


def test_module_execution_runs_the_benchmark_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["audio_processor.benchmark", "--help"])
    monkeypatch.delitem(sys.modules, "audio_processor.benchmark.__main__", raising=False)

    with pytest.raises(SystemExit) as caught:
        runpy.run_module("audio_processor.benchmark", run_name="__main__", alter_sys=True)

    assert caught.value.code == 0
    assert MODULE_PROG_NAME in strip_ansi(capsys.readouterr().out)


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("colour_environment", "coloured"),
    [
        ({}, False),
        ({"GITHUB_ACTIONS": "true"}, True),
        ({"FORCE_COLOR": "1"}, True),
    ],
    ids=["plain", "github-actions", "force-color"],
)
def test_module_help_is_readable_with_and_without_forced_colour(
    colour_environment: dict[str, str], coloured: bool
) -> None:
    """A fresh interpreter, so Typer reads the colour variables at import as it does in CI."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in COLOUR_VARIABLES and not key.startswith("_TYPER")
    }
    environment.update({"COLUMNS": "120", "TERM": "xterm-256color", **colour_environment})

    completed = subprocess.run(
        [sys.executable, "-m", "audio_processor.benchmark", "--help"],
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=60,
        env=environment,
    )

    assert completed.returncode == 0, completed.stderr
    assert MODULE_PROG_NAME in strip_ansi(completed.stdout)
    # Coloured cases really are styled, and the unnormalised check would fail on them.
    assert (ANSI_SGR.search(completed.stdout) is not None) is coloured
    assert (MODULE_PROG_NAME in completed.stdout) is not coloured


def test_summary_of_a_report_without_session_or_provenance_data(
    tmp_path: Path,
    synthetic_run: tuple[TrustedModel, list[FakeProbe]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synthetic_run[1].append(FakeProbe(free_disk=5 * GIB))
    real_run = cli.run_benchmark  # type: ignore[attr-defined]  # patched by the fixture

    def without_session(config: BenchmarkConfig) -> tuple[BenchmarkReport, Path]:
        report, path = real_run(config)
        return report.model_copy(update={"session": None, "provenance": None}), path

    monkeypatch.setattr(cli, "run_benchmark", without_session)

    code, out, _ = invoke(
        *run_args(tmp_path, model="synthetic"), "--hf-cache", str(tmp_path / "hub")
    )

    assert code == 1
    assert "session swap" not in out
    assert "source:" not in out
