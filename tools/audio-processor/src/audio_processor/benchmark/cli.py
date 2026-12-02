"""``python -m audio_processor.benchmark``: run, list and verify benchmark models.

Exit codes: 0 completed; 1 a model failed or the benchmark was aborted; 2 invalid
arguments or a refused preflight (unsafe output directory, untrusted model, invalid
reference); 130 interrupted. Output never includes transcript text or local paths.
"""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from audio_processor.benchmark import (
    BenchmarkError,
    ModelIntegrityError,
    PreflightError,
    ReferenceTranscriptError,
    UntrustedModelError,
)
from audio_processor.benchmark.integrity import (
    TRUSTED_MODELS,
    find_trusted_model,
    hub_cache_dir,
    snapshot_dir,
    verify_model,
)
from audio_processor.benchmark.report import AbortReason, BenchmarkReport, Outcome
from audio_processor.benchmark.runner import BenchmarkConfig, run_benchmark
from audio_processor.benchmark.system import GIB, ResourceLimits
from audio_processor.errors import AudioProcessingError, ModelNotAvailableError

EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130
MIB = 1024**2

app = typer.Typer(
    name="audio-processor-benchmark",
    help="Local Whisper benchmark harness (pinned, hash-verified models; offline; sequential).",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _error(message: str, code: int) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(code=code)


def _gib(value: float | None) -> str:
    return "n/a" if value is None else f"{value / GIB:.2f} GiB"


def _print_summary(report: BenchmarkReport, report_path: Path) -> None:
    typer.echo(f"Benchmark {report.benchmark_id[:8]}: {report.outcome.value}")
    if report.abort_reason is not None:
        typer.echo(f"  aborted: {report.abort_reason.value} ({report.detail})")
    typer.echo(f"  audio: {report.audio.name}, reference available: {report.reference.available}")
    source = report.provenance
    if source is not None:
        commit = source.commit[:12] if source.commit else "unavailable"
        typer.echo(
            f"  source: commit {commit}, working tree {source.working_tree}, "
            f"package {source.package_source}"
            + (f" ({len(source.package_changes)} changed files)" if source.package_changes else "")
            + f", fingerprint {source.source_fingerprint[:16]}"
            + ("" if source.clean_commit else " [not reproducible from the commit alone]")
        )
    session = report.session
    if session is not None:
        after = session.thermal_after.state_name if session.thermal_after else "unavailable"
        typer.echo(
            f"  session swap (system-wide): baseline {_gib(session.baseline_swap_used_bytes)}, "
            f"max growth {_gib(session.max_swap_growth_bytes)} "
            f"(limit {_gib(session.swap_growth_limit_bytes)}); "
            f"thermal {session.thermal_before.state_name} -> {after}"
            + (f" [{', '.join(session.thermal_warnings)}]" if session.thermal_warnings else "")
        )
    for model in report.models:
        summary = model.summary
        rtf = summary.warm_real_time_factor.median.value
        cold = summary.cold_real_time_factor.median.value
        wer = summary.word_error_rate.median.value
        typer.echo(
            f"  {model.alias}: {model.outcome.value}"
            + (f" [{model.abort_reason.value}]" if model.abort_reason else "")
            + f", integrity {model.integrity}, network {model.network_verification}"
            + (f", cold RTF {cold:.3f}" if cold is not None else "")
            + (f", warm RTF {rtf:.3f}" if rtf is not None else "")
            + f", MLX peak {_gib(summary.mlx_peak_bytes.median.value)}"
            + (f", WER {wer:.1%}" if wer is not None else ", WER unavailable")
        )
        if model.detail:
            typer.echo(f"    {model.detail}")
    typer.echo(f"Report: {report_path.name} (in the output directory)")


@app.command("run")
def run_command(
    audio: Annotated[Path, typer.Option("--audio", help="Audio file to transcribe.")],
    models: Annotated[
        list[str],
        typer.Option("--model", help="Model alias (see `models`) or owner/name@revision."),
    ],
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            help="Private output directory; must be ignored by Git (data/benchmarks).",
        ),
    ],
    reference: Annotated[
        Path | None,
        typer.Option("--reference", help="Human-verified reference transcript (.txt)."),
    ] = None,
    reference_human_verified: Annotated[
        bool,
        typer.Option(
            "--reference-human-verified",
            help="Declare that --reference was transcribed or verified by a person.",
        ),
    ] = False,
    cold_runs: Annotated[
        int, typer.Option("--cold-runs", min=1, help="Worker processes (process-cold runs).")
    ] = 3,
    warm_runs: Annotated[
        int, typer.Option("--warm-runs", min=0, help="Warm runs per worker process.")
    ] = 3,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", min=1.0, help="Seconds per worker (default: from duration)."),
    ] = None,
    grace: Annotated[
        float, typer.Option("--grace", min=1.0, help="Seconds between SIGTERM and SIGKILL.")
    ] = 30.0,
    min_free_disk_gib: Annotated[
        float, typer.Option("--min-free-disk-gib", min=20.0, help="Minimum free disk space.")
    ] = 20.0,
    max_swap_growth_gib: Annotated[
        float, typer.Option("--max-swap-growth-gib", min=0.0, help="Abort above this growth.")
    ] = 1.5,
    mlx_cache_limit_mib: Annotated[
        int | None,
        typer.Option(
            "--mlx-cache-limit-mib",
            min=0,
            help="Experiment: MLX buffer-cache limit inside the worker only.",
        ),
    ] = None,
    hf_cache: Annotated[
        Path | None, typer.Option("--hf-cache", help="Hugging Face hub cache directory.")
    ] = None,
) -> None:
    """Benchmark models one after another on one audio file."""
    try:
        config = BenchmarkConfig(
            audio_path=audio,
            models=tuple(models),
            output_dir=output_dir,
            cache_dir=hf_cache,
            process_cold_runs=cold_runs,
            warm_runs=warm_runs,
            timeout_seconds=timeout,
            termination_grace_seconds=grace,
            limits=ResourceLimits(
                min_free_disk_bytes=int(min_free_disk_gib * GIB),
                max_swap_growth_bytes=int(max_swap_growth_gib * GIB),
            ),
            mlx_cache_limit_bytes=None
            if mlx_cache_limit_mib is None
            else mlx_cache_limit_mib * MIB,
            reference_path=reference,
            reference_human_verified=reference_human_verified,
        )
        report, path = run_benchmark(config)
    except (PreflightError, ReferenceTranscriptError, UntrustedModelError) as error:
        raise _error(str(error), EXIT_USAGE) from error
    except ValidationError as error:
        raise _error(
            f"invalid configuration ({error.error_count()} problem(s)).", EXIT_USAGE
        ) from error
    except AudioProcessingError as error:
        raise _error(str(error), EXIT_FAILED) from error
    _print_summary(report, path)
    if report.abort_reason is AbortReason.INTERRUPTED:
        raise typer.Exit(code=EXIT_INTERRUPTED)
    if report.outcome is not Outcome.COMPLETED:
        raise typer.Exit(code=EXIT_FAILED)


@app.command("models")
def models_command(
    hf_cache: Annotated[
        Path | None, typer.Option("--hf-cache", help="Hugging Face hub cache directory.")
    ] = None,
) -> None:
    """List models with trusted hashes and whether their snapshot is cached (not verified)."""
    cache = hf_cache or hub_cache_dir()
    for model in TRUSTED_MODELS:
        present = snapshot_dir(cache, model).is_dir()
        typer.echo(
            f"{model.alias:15} {model.model_id}  {model.weights.name} "
            f"{model.weights.size_bytes / 1e9:.2f} GB {model.precision}  "
            f"{'cached' if present else 'not cached'}"
        )


@app.command("verify")
def verify_command(
    model: Annotated[str, typer.Option("--model", help="Model alias or owner/name@revision.")],
    hf_cache: Annotated[
        Path | None, typer.Option("--hf-cache", help="Hugging Face hub cache directory.")
    ] = None,
) -> None:
    """Verify a cached model's files against the trusted SHA-256 hashes."""
    try:
        trusted = find_trusted_model(model)
        verified = verify_model(snapshot_dir(hf_cache or hub_cache_dir(), trusted), trusted)
    except UntrustedModelError as error:
        raise _error(str(error), EXIT_USAGE) from error
    except (ModelIntegrityError, ModelNotAvailableError, BenchmarkError) as error:
        raise _error(str(error), EXIT_FAILED) from error
    for file in verified.files:
        typer.echo(f"OK  {file.name}  {file.size_bytes} bytes  sha256:{file.sha256}")
    typer.echo(f"Verified {trusted.model_id} in {verified.verification_seconds:.2f} s")


def main() -> None:
    app(prog_name="python -m audio_processor.benchmark")
