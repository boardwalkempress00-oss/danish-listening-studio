"""Command-line interface for the audio processor.

Only the CLI skeleton exists. Transcription, audio preprocessing and translation
commands are added in later steps.
"""

from typing import Annotated

import typer

from audio_processor import __version__

PROG_NAME = "audio-processor"

app = typer.Typer(
    name=PROG_NAME,
    help="Danish Listening Studio audio processor (transcription and translation pipeline).",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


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


def main() -> None:
    """Console script entry point."""
    app(prog_name=PROG_NAME)
