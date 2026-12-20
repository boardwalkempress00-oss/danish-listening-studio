"""Command-line interface for the audio processor.

Commands:

- ``inspect``: show metadata for a supported audio file.
- ``preprocess``: convert audio to mono, 16 kHz, signed 16-bit PCM WAV.
- ``transcribe``: transcribe Danish audio into a public transcript JSON file.
- ``validate``: validate a transcript JSON file against the public contract.
- ``translate``: add English segment translations to a Danish transcript (local model).
- ``batch``: transcribe and translate many audio files into lessons, safely and idempotently.
- ``upload``: upload completed bilingual lessons to the API (idempotent, resumable).

Exit codes: 0 success; 1 processing or validation failure; 2 invalid arguments;
130 interrupted (Ctrl-C), after temporary files have been removed.

With ``--json``, stdout carries exactly one JSON execution summary (for exit codes 0, 1 and
130); diagnostics and progress go to stderr. ``--quiet`` suppresses progress and the
human-readable summary, but never errors or the JSON summary.
"""

import json
import os
import time
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import BaseModel, ConfigDict

from audio_processor import __version__
from audio_processor.batch import (
    REPORTS_DIR,
    BatchOptions,
    BatchRunner,
    discover_inputs,
    processing_profile,
)
from audio_processor.errors import (
    AudioProcessingError,
    BackendConfigurationError,
    InputFileError,
    TranscriptContractError,
)
from audio_processor.marian_backend import MarianTranslationBackend
from audio_processor.mlx_backend import (
    DEFAULT_MLX_CACHE_LIMIT_MIB,
    MAX_MLX_CACHE_LIMIT_MIB,
    MlxWhisperBackend,
    ModelProvenance,
)
from audio_processor.model_registry import DEFAULT_MODEL_ALIAS, production_aliases
from audio_processor.models import AudioMetadata
from audio_processor.pipeline import transcribe_to_file
from audio_processor.preprocessing import SUPPORTED_EXTENSIONS, preprocess_audio, probe_audio
from audio_processor.public_transcript import PublicTranscript, dumps, loads, split_model_id
from audio_processor.safe_output import validate_new_output_path, write_new_file
from audio_processor.transcription import TranscriptionBackend
from audio_processor.translation import translate_transcript
from audio_processor.upload import (
    API_URL_ENV,
    ApiClient,
    Uploader,
    credentials_for,
    validate_api_url,
)

PROG_NAME = "audio-processor"
EXIT_PROCESSING_ERROR = 1
EXIT_INTERRUPTED = 130
SUMMARY_VERSION: Literal[1] = 1
PROBABILITY_NOTE = "Word probabilities are model confidence, not measured accuracy."

app = typer.Typer(
    name=PROG_NAME,
    help="Danish Listening Studio audio processor (transcription and translation pipeline).",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

_SUPPORTED = ", ".join(sorted(ext.lstrip(".").upper() for ext in SUPPORTED_EXTENSIONS))


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"{PROG_NAME} {__version__}")
        raise typer.Exit


@app.callback(invoke_without_command=True)
def root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show the version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Danish Listening Studio audio processor."""


def _fail(error: AudioProcessingError) -> typer.Exit:
    typer.echo(f"Error: {error}", err=True)
    return typer.Exit(code=EXIT_PROCESSING_ERROR)


def _describe(metadata: AudioMetadata) -> list[tuple[str, str]]:
    return [
        ("Format", metadata.format_name),
        ("Codec", metadata.codec_name),
        (
            "Duration",
            f"{metadata.duration_seconds:.3f} s"
            + (" (estimated from bit rate)" if metadata.duration_estimated else ""),
        ),
        ("Sample rate", f"{metadata.sample_rate} Hz"),
        ("Channels", str(metadata.channels)),
        ("Sample format", metadata.sample_format or "unknown"),
        ("Bit rate", f"{metadata.bit_rate} bit/s" if metadata.bit_rate else "unknown"),
        ("Audio streams", str(metadata.audio_stream_count)),
    ]


@app.command("inspect")
def inspect_command(
    input_path: Annotated[
        Path, typer.Argument(metavar="INPUT", help=f"Audio file to inspect ({_SUPPORTED}).")
    ],
    as_json: Annotated[bool, typer.Option("--json", help="Print metadata as JSON.")] = False,
) -> None:
    """Show duration, format, codec, sample rate and channels of an audio file."""
    try:
        metadata = probe_audio(input_path)
    except AudioProcessingError as error:
        raise _fail(error) from error

    if as_json:
        typer.echo(metadata.model_dump_json(indent=2))
        return
    typer.echo(f"File: {input_path.name}")
    for label, value in _describe(metadata):
        typer.echo(f"{label + ':':<15}{value}")


@app.command("preprocess")
def preprocess_command(
    input_path: Annotated[
        Path, typer.Argument(metavar="INPUT", help=f"Audio file to convert ({_SUPPORTED}).")
    ],
    output_path: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Destination .wav file. Must not exist; its directory must exist.",
        ),
    ],
) -> None:
    """Convert audio to mono, 16 kHz, signed 16-bit PCM WAV for speech recognition.

    The input file is not modified, and an existing output file is never overwritten.
    """
    try:
        result = preprocess_audio(input_path, output_path)
    except AudioProcessingError as error:
        raise _fail(error) from error

    out = result.output
    typer.echo(
        f"Converted {input_path.name} -> {output_path} "
        f"({out.sample_rate} Hz, {out.channels} channel, {out.codec_name}, "
        f"{out.duration_seconds:.3f} s)"
    )


# --- Transcription ----------------------------------------------------------------------


#: Backend constructor arguments and the CLI options that set them.
_OPTION_FOR_PARAMETER = {
    "model": "--model",
    "revision": "--model-revision",
    "model_path": "--model-path",
    "mlx_cache_limit_mib": "--mlx-cache-limit-mib",
}
_ALIASES = ", ".join(production_aliases())


class Backend(StrEnum):
    """Available transcription backends. Add new backends here and in create_backend()."""

    MLX_WHISPER = "mlx-whisper"


def create_backend(
    backend: Backend,
    *,
    model: str | None,
    revision: str | None,
    model_path: Path | None,
    mlx_cache_limit_mib: int | None = DEFAULT_MLX_CACHE_LIMIT_MIB,
) -> TranscriptionBackend:
    """Construct the selected backend (no imports, model loading or downloads happen here).

    Raises:
        BackendConfigurationError: Incompatible or malformed model or cache options.
    """
    if backend is Backend.MLX_WHISPER:
        return MlxWhisperBackend(
            model,
            revision=revision,
            model_path=model_path,
            mlx_cache_limit_mib=mlx_cache_limit_mib,
        )
    raise BackendConfigurationError(f"Unsupported backend: {backend}")  # pragma: no cover


class _TranscriptSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str
    transcript_id: str
    language: str
    duration_ms: int
    segment_count: int
    word_count: int


class _ModelSummary(BaseModel):
    """Model fields of the summary. The last four are optional additions to version 1; they
    are ``null`` for backends that do not report provenance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    model_revision: str | None
    alias: str | None = None
    integrity: Literal["pending", "verified", "unverified", "failed"] | None = None
    mlx_cache_limit_mib: int | None = None
    mlx_cache_setting: Literal["limited", "unchanged"] | None = None


class _TimestampSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str
    warnings: int
    normalization_actions_applied: int


class _TranslationSummary(BaseModel):
    """Translation fields of the summary (optional addition to version 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str
    model: str
    model_revision: str | None
    integrity: str
    device: str | None
    target_language: str
    segments_translated: int
    segments_skipped: int


class _ErrorSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str
    message: str


class CommandSummary(BaseModel):
    """Machine-readable execution summary written to stdout with ``--json`` (version 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary_version: Literal[1] = SUMMARY_VERSION
    command: Literal["transcribe", "validate", "translate"]
    status: Literal["succeeded", "failed", "interrupted", "valid", "invalid"]
    input: str
    output: str | None = None
    processing_seconds: float | None = None
    transcript: _TranscriptSummary | None = None
    model: _ModelSummary | None = None
    timestamps: _TimestampSummary | None = None
    translation: _TranslationSummary | None = None
    error: _ErrorSummary | None = None


def _transcript_summary(transcript: PublicTranscript) -> _TranscriptSummary:
    return _TranscriptSummary(
        schema_version=transcript.schema_version,
        transcript_id=transcript.transcript_id,
        language=transcript.language,
        duration_ms=transcript.duration_ms,
        segment_count=len(transcript.segments),
        word_count=sum(len(segment.words) for segment in transcript.segments),
    )


def _model_summary(backend: TranscriptionBackend) -> _ModelSummary:
    model, revision = split_model_id(backend.model_id)
    return _ModelSummary(
        backend=backend.name, model=model, model_revision=revision, **_provenance_fields(backend)
    )


def _provenance(backend: TranscriptionBackend) -> ModelProvenance | None:
    # Provenance is optional and not part of the TranscriptionBackend protocol.
    provenance = getattr(backend, "provenance", None)
    return provenance if isinstance(provenance, ModelProvenance) else None


def _provenance_fields(backend: TranscriptionBackend) -> dict[str, Any]:
    provenance = _provenance(backend)
    if provenance is None:
        return {}
    limit = provenance.mlx_cache_limit_mib
    return {
        "alias": provenance.alias,
        "integrity": provenance.integrity,
        "mlx_cache_limit_mib": limit,
        "mlx_cache_setting": "unchanged" if limit is None else "limited",
    }


def _error_summary(error: BaseException, message: str) -> _ErrorSummary:
    return _ErrorSummary(type=type(error).__name__, message=message)


def _emit_json(summary: CommandSummary) -> None:
    document = summary.model_dump(mode="json")
    typer.echo(json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False))


def _progress(message: str, *, quiet: bool) -> None:
    if not quiet:
        typer.echo(message, err=True)


def _cache_limit(limit_mib: int | None, *, unchanged: bool) -> int | None:
    """``None`` (leave MLX unchanged) for --no-mlx-cache-limit, else the limit or default."""
    if unchanged:
        return None
    return DEFAULT_MLX_CACHE_LIMIT_MIB if limit_mib is None else limit_mib


def _validate_transcript_id(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise typer.BadParameter(
            "must be a UUID, for example 7c9e6679-7425-40de-944b-e07fc1f90ae7",
            param_hint="--transcript-id",
        ) from error


@app.command("transcribe")
def transcribe_command(
    input_path: Annotated[
        Path, typer.Argument(metavar="INPUT", help=f"Danish audio file ({_SUPPORTED}).")
    ],
    output_path: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Destination transcript .json file. Must not exist; its directory must exist.",
        ),
    ],
    backend: Annotated[
        Backend, typer.Option("--backend", help="Transcription backend.")
    ] = Backend.MLX_WHISPER,
    model: Annotated[
        str | None,
        typer.Option(
            "--model",
            metavar="MODEL",
            help=f"Production model alias ({_ALIASES}; default: {DEFAULT_MODEL_ALIAS}) at its "
            "pinned, SHA-256-verified revision, or a Hugging Face repository ID (owner/name) "
            "in the local cache. Custom repositories are reported as unverified. Never a "
            "path; see --model-path.",
        ),
    ] = None,
    model_revision: Annotated[
        str | None,
        typer.Option(
            "--model-revision",
            metavar="REVISION",
            help="Repository revision (commit, branch or tag). Default: the pinned revision "
            "for registered repositories, the cached main for other repositories. Without "
            "--model it applies to the default model. Not combinable with an alias.",
        ),
    ] = None,
    model_path: Annotated[
        Path | None,
        typer.Option(
            "--model-path",
            metavar="DIR",
            help="Local MLX Whisper model directory. Cannot be combined with --model or "
            "--model-revision.",
        ),
    ] = None,
    mlx_cache_limit_mib: Annotated[
        int | None,
        typer.Option(
            "--mlx-cache-limit-mib",
            metavar="MIB",
            min=1,
            max=MAX_MLX_CACHE_LIMIT_MIB,
            help=f"MLX buffer-cache limit during inference, in MiB "
            f"(default: {DEFAULT_MLX_CACHE_LIMIT_MIB}). The previous limit is restored "
            "afterwards.",
        ),
    ] = None,
    no_mlx_cache_limit: Annotated[
        bool,
        typer.Option(
            "--no-mlx-cache-limit",
            help="Leave the existing MLX cache setting unchanged (this does not guarantee an "
            "unlimited cache). Cannot be combined with --mlx-cache-limit-mib.",
        ),
    ] = False,
    transcript_id: Annotated[
        str | None,
        typer.Option(
            "--transcript-id",
            metavar="UUID",
            help="Transcript identifier. Default: derived from the transcript content.",
        ),
    ] = None,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress and the summary text.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print a machine-readable JSON summary to stdout.")
    ] = False,
) -> None:
    """Transcribe Danish audio into a validated public transcript JSON file.

    The audio is inspected, converted to 16 kHz mono, transcribed locally, its timestamps
    validated and normalized, and the result published atomically without overwriting.
    Models are never downloaded; download them explicitly first.
    """
    if model_path is not None and (model is not None or model_revision is not None):
        raise typer.BadParameter(
            "cannot be combined with --model or --model-revision", param_hint="--model-path"
        )
    if no_mlx_cache_limit and mlx_cache_limit_mib is not None:
        raise typer.BadParameter(
            "cannot be combined with --mlx-cache-limit-mib", param_hint="--no-mlx-cache-limit"
        )
    canonical_id = _validate_transcript_id(transcript_id)
    try:
        engine = create_backend(
            backend,
            model=model,
            revision=model_revision,
            model_path=model_path,
            mlx_cache_limit_mib=_cache_limit(mlx_cache_limit_mib, unchanged=no_mlx_cache_limit),
        )
    except BackendConfigurationError as error:
        option = _OPTION_FOR_PARAMETER.get(error.parameter or "", "--model")
        raise typer.BadParameter(str(error), param_hint=option) from error

    _progress(f"Transcribing {input_path.name} with {engine.model_id} ...", quiet=quiet)
    provenance = _provenance(engine)
    if provenance is not None and provenance.integrity == "unverified":
        _progress(
            f"Warning: model integrity is not verified ({provenance.integrity_basis}): no "
            "trusted checksums are registered for this model.",
            quiet=quiet,
        )
    started = time.perf_counter()
    base: dict[str, Any] = {"command": "transcribe", "input": input_path.name}
    published: list[bool] = []  # set only by this run's own successful publication
    try:
        outcome = transcribe_to_file(
            input_path,
            output_path,
            engine,
            transcript_id=canonical_id,
            on_published=lambda: published.append(True),
        )
    except AudioProcessingError as error:
        _report_failure(base, error, str(error), started, engine, as_json)
        raise typer.Exit(code=EXIT_PROCESSING_ERROR) from error
    except KeyboardInterrupt as error:
        # Publication is claimed only when this run recorded it. A destination that merely
        # exists may have been created by another process.
        if published:
            base["output"] = output_path.name
            message = (
                f"Interrupted after publication: {output_path.name} was published by this run "
                "and is complete. Temporary files were removed."
            )
        elif output_path.exists():
            message = (
                f"Interrupted; this run did not confirm publication, but {output_path.name} "
                "exists (created by another process, or published at the moment of "
                "interruption). Verify it with 'audio-processor validate' before use. "
                "Temporary files were removed."
            )
        else:
            message = "Interrupted before publication; nothing was published and temporary "
            message += "files were removed."
        _report_failure(base, error, message, started, engine, as_json, status="interrupted")
        raise typer.Exit(code=EXIT_INTERRUPTED) from error

    transcript_summary = _transcript_summary(outcome.transcript)
    model_summary = _ModelSummary(
        **outcome.transcript.transcription.model_dump(), **_provenance_fields(engine)
    )
    timestamp_summary = _TimestampSummary(
        status=outcome.timestamp_status.value,
        warnings=outcome.timestamp_warnings,
        normalization_actions_applied=outcome.normalization_actions_applied,
    )
    if as_json:
        _emit_json(
            CommandSummary(
                **base,
                status="succeeded",
                output=output_path.name,
                processing_seconds=round(outcome.processing_seconds, 3),
                transcript=transcript_summary,
                model=model_summary,
                timestamps=timestamp_summary,
            )
        )
    elif not quiet:
        typer.echo(
            "\n".join(
                [
                    f"Transcribed {input_path.name} -> {output_path.name}",
                    *_summary_lines(transcript_summary),
                    f"  Timestamps:       {timestamp_summary.status} "
                    f"({timestamp_summary.normalization_actions_applied} boundary "
                    f"adjustment(s), {timestamp_summary.warnings} warning(s))",
                    f"  Model:            {_describe_model(model_summary)}",
                    *_provenance_lines(model_summary),
                    f"  Processing time:  {outcome.processing_seconds:.2f} s",
                    PROBABILITY_NOTE,
                ]
            )
        )


def _summary_lines(transcript: _TranscriptSummary) -> list[str]:
    return [
        f"  Schema version:   {transcript.schema_version}",
        f"  Transcript ID:    {transcript.transcript_id}",
        f"  Segments / words: {transcript.segment_count} / {transcript.word_count}",
        f"  Audio duration:   {transcript.duration_ms / 1000:.3f} s",
    ]


def _describe_model(model: _ModelSummary) -> str:
    revision = f" @ {model.model_revision[:12]}" if model.model_revision else ""
    return f"{model.backend}, {model.model}{revision}"


def _provenance_lines(model: _ModelSummary) -> list[str]:
    if model.integrity is None:
        return []
    alias = f" ({model.alias})" if model.alias else ""
    cache = (
        "unchanged (existing MLX setting)"
        if model.mlx_cache_limit_mib is None
        else f"{model.mlx_cache_limit_mib} MiB"
    )
    return [f"  Model integrity:  {model.integrity}{alias}", f"  MLX cache limit:  {cache}"]


def _report_failure(
    base: dict[str, Any],
    error: BaseException,
    message: str,
    started: float,
    engine: TranscriptionBackend,
    as_json: bool,
    status: Literal["failed", "interrupted"] = "failed",
) -> None:
    typer.echo(f"Error: {message}", err=True)
    if as_json:
        _emit_json(
            CommandSummary(
                **base,
                status=status,
                processing_seconds=round(time.perf_counter() - started, 3),
                model=_model_summary(engine),
                error=_error_summary(error, message),
            )
        )


# --- Validation --------------------------------------------------------------------------


@app.command("validate")
def validate_command(
    input_path: Annotated[
        Path, typer.Argument(metavar="INPUT", help="Transcript JSON file to validate.")
    ],
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress the summary text.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print a machine-readable JSON summary to stdout.")
    ] = False,
) -> None:
    """Validate a transcript JSON file against the public transcript contract.

    Checks the schema version, standard JSON (no NaN or Infinity), every field and the
    timestamp relationships. Uses the Python contract implementation, which contract tests
    keep consistent with the canonical JSON Schema.
    """
    base: dict[str, Any] = {"command": "validate", "input": input_path.name}
    try:
        if not input_path.is_file():
            raise InputFileError(f"Transcript file not found: {input_path.name}")
        transcript = loads(input_path.read_bytes())
    except AudioProcessingError as error:
        typer.echo(f"Error: {error}", err=True)
        if as_json:
            _emit_json(
                CommandSummary(**base, status="invalid", error=_error_summary(error, str(error)))
            )
        raise typer.Exit(code=EXIT_PROCESSING_ERROR) from error

    details = _transcript_summary(transcript)
    if as_json:
        _emit_json(CommandSummary(**base, status="valid", transcript=details))
    elif not quiet:
        typer.echo("\n".join([f"Valid transcript {input_path.name}", *_summary_lines(details)]))


class Device(StrEnum):
    AUTO = "auto"
    CPU = "cpu"
    MPS = "mps"


_TRANSLATION_MODEL_PATH_HELP = (
    "Local translation model directory instead of the pinned, verified model (reported as "
    "unverified)."
)


@app.command("translate")
def translate_command(
    input_path: Annotated[
        Path, typer.Argument(metavar="INPUT", help="Danish transcript JSON file.")
    ],
    output_path: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Destination .json file. Must not exist; its directory must exist.",
        ),
    ],
    translation_model_path: Annotated[
        Path | None,
        typer.Option("--translation-model-path", metavar="DIR", help=_TRANSLATION_MODEL_PATH_HELP),
    ] = None,
    device: Annotated[
        Device, typer.Option("--device", help="auto (Apple GPU if available), cpu or mps.")
    ] = Device.AUTO,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress and the summary text.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print a machine-readable JSON summary to stdout.")
    ] = False,
) -> None:
    """Add English translations to every speech segment of a Danish transcript.

    Danish text, timestamps and words are kept unchanged; each segment's translation is
    stored under "en". Runs offline with the pinned, SHA-256-verified OPUS-MT model.
    """
    base: dict[str, Any] = {"command": "translate", "input": input_path.name}
    started = time.perf_counter()
    backend = MarianTranslationBackend(model_path=translation_model_path, device=device.value)
    try:
        validate_new_output_path(output_path, suffix=".json", inputs=(input_path,))
        if not input_path.is_file():
            raise InputFileError(f"Transcript file not found: {input_path.name}")
        source = loads(input_path.read_bytes())
        _progress("Loading translation model (offline)...", quiet=quiet)
        backend.prepare()
        _progress(f"Translating {len(source.segments)} segments...", quiet=quiet)
        translated, outcome = translate_transcript(source, backend)
        payload = dumps(translated).encode("utf-8")

        def verify(written: bytes) -> None:
            if loads(written) != translated:
                raise TranscriptContractError("Written transcript does not match.")

        write_new_file(output_path, payload, validate=verify)
    except AudioProcessingError as error:
        typer.echo(f"Error: {error}", err=True)
        if as_json:
            _emit_json(
                CommandSummary(
                    **base,
                    status="failed",
                    processing_seconds=round(time.perf_counter() - started, 3),
                    error=_error_summary(error, str(error)),
                )
            )
        raise typer.Exit(code=EXIT_PROCESSING_ERROR) from error

    translation = _TranslationSummary(
        backend=backend.name,
        model=backend.model_repo,
        model_revision=backend.model_revision,
        integrity=backend.integrity,
        device=backend.device,
        target_language=outcome.target_language,
        segments_translated=outcome.segments_translated,
        segments_skipped=outcome.segments_skipped,
    )
    seconds = round(time.perf_counter() - started, 3)
    if as_json:
        _emit_json(
            CommandSummary(
                **base,
                status="succeeded",
                output=output_path.name,
                processing_seconds=seconds,
                transcript=_transcript_summary(translated),
                translation=translation,
            )
        )
    elif not quiet:
        typer.echo(
            "\n".join(
                [
                    f"Translated transcript written to {output_path.name}",
                    f"  Segments translated: {outcome.segments_translated} "
                    f"(skipped without speech: {outcome.segments_skipped})",
                    f"  Model:             {translation.model} @ "
                    f"{(translation.model_revision or 'local')[:12]}",
                    f"  Model integrity:   {translation.integrity}",
                    f"  Device:            {translation.device}",
                    f"  Processing time:   {seconds:.1f} s",
                ]
            )
        )


@app.command("batch")
def batch_command(
    inputs: Annotated[
        list[Path],
        typer.Argument(metavar="INPUT...", help=f"Audio files and/or directories ({_SUPPORTED})."),
    ],
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            metavar="DIR",
            help="Existing lesson output directory (outside the repository or Git-ignored, "
            "for example data/transcripts).",
        ),
    ],
    recursive: Annotated[
        bool, typer.Option("--recursive", "-r", help="Search directories recursively.")
    ] = False,
    no_translate: Annotated[
        bool, typer.Option("--no-translate", help="Produce Danish transcripts only.")
    ] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help=f"Whisper model alias ({_ALIASES}) or owner/name."),
    ] = None,
    mlx_cache_limit_mib: Annotated[
        int | None,
        typer.Option(
            "--mlx-cache-limit-mib",
            min=1,
            max=MAX_MLX_CACHE_LIMIT_MIB,
            help=f"MLX buffer-cache limit (default {DEFAULT_MLX_CACHE_LIMIT_MIB}).",
        ),
    ] = None,
    translation_model_path: Annotated[
        Path | None,
        typer.Option("--translation-model-path", metavar="DIR", help=_TRANSLATION_MODEL_PATH_HELP),
    ] = None,
    device: Annotated[
        Device, typer.Option("--device", help="Translation device: auto, cpu or mps.")
    ] = Device.AUTO,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress and the summary text.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the batch report as JSON to stdout.")
    ] = False,
) -> None:
    """Transcribe (and translate) many audio files into lessons.

    Each recording is identified by the SHA-256 of its bytes: completed lessons are skipped,
    duplicates are processed once, and an interrupted batch resumes where it stopped.
    Every model stage runs in a supervised process under memory and swap protection; the
    batch stops safely when the system is under memory stress.
    """
    try:
        files = discover_inputs(inputs, recursive=recursive)
        if not files:
            raise InputFileError("No supported audio files found.")
        options = BatchOptions(
            output_dir=output_dir,
            translate=not no_translate,
            model=model,
            mlx_cache_limit_mib=_cache_limit(mlx_cache_limit_mib, unchanged=False),
            translation_model_path=translation_model_path,
            translation_device=device.value,
        )
        runner = BatchRunner(options, progress=lambda message: _progress(message, quiet=quiet))
        _progress(f"Processing {len(files)} file(s) into {output_dir.name}/", quiet=quiet)
        report, report_path = runner.run(files)
    except AudioProcessingError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=EXIT_PROCESSING_ERROR) from error
    except KeyboardInterrupt as error:
        typer.echo("Interrupted; nothing partial was published.", err=True)
        raise typer.Exit(code=EXIT_INTERRUPTED) from error

    counts = report.counts()
    if as_json:
        document = {
            **report.model_dump(mode="json"),
            "counts": counts,
            "report_file": f"{REPORTS_DIR}/{report_path.name}",
        }
        typer.echo(json.dumps(document, ensure_ascii=False, sort_keys=True))
    elif not quiet:
        typer.echo(
            f"Batch {report.status}: "
            + ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in counts.items())
        )
        if report.stop_detail:
            typer.echo(f"Stopped: {report.stop_detail}")
        typer.echo(f"Report: {REPORTS_DIR}/{report_path.name}")
    if report.stop_reason == "interrupted":
        raise typer.Exit(code=EXIT_INTERRUPTED)
    if report.status != "completed":
        raise typer.Exit(code=EXIT_PROCESSING_ERROR)


@app.command("upload")
def upload_command(
    inputs: Annotated[
        list[Path],
        typer.Argument(metavar="INPUT...", help="The original audio files and/or directories."),
    ],
    output_dir: Annotated[
        Path,
        typer.Option("--output-dir", "-o", metavar="DIR", help="The batch output directory."),
    ],
    api_url: Annotated[
        str | None,
        typer.Option(
            "--api-url",
            metavar="URL",
            help=f"API origin (default: ${API_URL_ENV}).",
            show_default=False,
        ),
    ] = None,
    podcast: Annotated[
        str | None, typer.Option("--podcast", help="Podcast or series name for the library.")
    ] = None,
    recursive: Annotated[
        bool, typer.Option("--recursive", "-r", help="Search directories recursively.")
    ] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Whisper model the lessons were processed with."),
    ] = None,
    translation_model_path: Annotated[
        Path | None,
        typer.Option("--translation-model-path", metavar="DIR", help=_TRANSLATION_MODEL_PATH_HELP),
    ] = None,
    require_verification: Annotated[
        bool,
        typer.Option(
            "--require-verification",
            help="Keep back lessons not yet verified against their official transcript.",
        ),
    ] = False,
    publish_unverified: Annotated[
        bool,
        typer.Option(
            "--publish-unverified",
            help="With --require-verification: publish unverified lessons anyway.",
        ),
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress and the summary text.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the upload report as JSON to stdout.")
    ] = False,
) -> None:
    """Upload completed bilingual lessons to the Danish Listening Studio API.

    Uses the original audio and the lesson that `batch` produced for the same model options.
    Authenticates with the Cloudflare Access service token in DLS_ACCESS_CLIENT_ID and
    DLS_ACCESS_CLIENT_SECRET; a local development API on 127.0.0.1, localhost or ::1
    (`npm start`) needs no token. Files above 95 MiB are refused. Safe to repeat: uploaded
    lessons are skipped and interrupted uploads resume. A transcript verified against the
    official text (scripts/corrections/prepare.mjs) is published as the corrected version.
    """
    try:
        files = discover_inputs(inputs, recursive=recursive)
        if not files:
            raise InputFileError("No supported audio files found.")
        url = validate_api_url(api_url or os.environ.get(API_URL_ENV, ""))
        profile = processing_profile(
            BatchOptions(
                output_dir=output_dir, model=model, translation_model_path=translation_model_path
            )
        )
        client = ApiClient(url, credentials_for(url, os.environ))
        uploader = Uploader(
            client,
            output_dir,
            profile,
            podcast=podcast,
            progress=lambda message: _progress(message, quiet=quiet),
            require_verification=require_verification,
            publish_unverified=publish_unverified,
        )
        report, report_path = uploader.run(files)
    except AudioProcessingError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=EXIT_PROCESSING_ERROR) from error
    except KeyboardInterrupt as error:
        typer.echo("Interrupted; repeat the command to resume.", err=True)
        raise typer.Exit(code=EXIT_INTERRUPTED) from error

    counts = report.counts()
    if as_json:
        document = {
            **report.model_dump(mode="json"),
            "counts": counts,
            "report_file": f"{REPORTS_DIR}/{report_path.name}",
        }
        typer.echo(json.dumps(document, ensure_ascii=False, sort_keys=True))
    elif not quiet:
        typer.echo(
            f"Upload {report.status} ({report.environment or 'unknown environment'}): "
            + ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in counts.items())
        )
        typer.echo(f"Report: {REPORTS_DIR}/{report_path.name}")
    if counts["failed"] or counts["not_processed"]:
        raise typer.Exit(code=EXIT_PROCESSING_ERROR)


def main() -> None:
    """Console script entry point."""
    app(prog_name=PROG_NAME)
