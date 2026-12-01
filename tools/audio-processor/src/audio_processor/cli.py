"""Command-line interface for the audio processor.

Commands:

- ``inspect``: show metadata for a supported audio file.
- ``preprocess``: convert audio to mono, 16 kHz, signed 16-bit PCM WAV.

Transcription and translation commands are added in later steps.
"""

from pathlib import Path
from typing import Annotated

import typer

from audio_processor import __version__
from audio_processor.errors import AudioProcessingError
from audio_processor.models import AudioMetadata
from audio_processor.preprocessing import SUPPORTED_EXTENSIONS, preprocess_audio, probe_audio

PROG_NAME = "audio-processor"
EXIT_PROCESSING_ERROR = 1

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


def main() -> None:
    """Console script entry point."""
    app(prog_name=PROG_NAME)
