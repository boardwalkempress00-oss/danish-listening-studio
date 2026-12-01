"""End-to-end transcription of one audio file into a published public transcript.

Pipeline (each step reuses the existing module that owns it):

1. Validate the destination (``safe_output``) and the input file (``preprocessing``), and
   check that the backend's model identifier is a valid public contract value.
2. ``transcribe_audio``: prepare the backend (offline, no downloads), inspect and preprocess
   the audio into a private temporary directory, transcribe, and validate and normalize
   timestamps.
3. ``export_transcript``: take the normalized playback segments (fails if timestamp errors
   remain), convert to the public contract and revalidate it.
4. ``dumps`` and ``write_new_file``: serialize deterministically, write a temporary file,
   re-read and re-validate it, and publish it atomically without overwriting.

The original audio is only read; no data leaves the machine.
"""

import time
import uuid
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from audio_processor.errors import TranscriptContractError
from audio_processor.ffmpeg import FfmpegTools
from audio_processor.preprocessing import validate_input_file
from audio_processor.public_transcript import (
    PublicTranscript,
    check_transcription_info,
    dumps,
    export_transcript,
    loads,
)
from audio_processor.safe_output import validate_new_output_path, write_new_file
from audio_processor.timestamps import TimestampPolicy, TimestampStatus
from audio_processor.transcription import TranscriptionBackend, transcribe_audio

TRANSCRIPT_SUFFIX = ".json"


class TranscriptionOutcome(BaseModel):
    """What happened when a transcript was produced and published."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    transcript: PublicTranscript
    timestamp_status: TimestampStatus
    timestamp_warnings: int
    normalization_actions_applied: int
    processing_seconds: float


def transcribe_to_file(
    input_path: Path,
    output_path: Path,
    backend: TranscriptionBackend,
    *,
    transcript_id: uuid.UUID | str | None = None,
    tools: FfmpegTools | None = None,
    work_dir: Path | None = None,
    timestamp_policy: TimestampPolicy | None = None,
    on_published: Callable[[], None] | None = None,
) -> TranscriptionOutcome:
    """Transcribe ``input_path`` and publish the public transcript at ``output_path``.

    Raises:
        OutputFileError, OutputExistsError, OutputPublicationError: Unusable destination.
        TimestampValidationError: Timestamps are not usable for playback.
        TranscriptContractError: The result cannot be represented in the public contract.
        Any input, preprocessing or backend error from the underlying steps.
    """
    started = time.perf_counter()
    validate_new_output_path(output_path, suffix=TRANSCRIPT_SUFFIX, inputs=(input_path,))
    validate_input_file(input_path)
    check_transcription_info(backend.name, backend.model_id)

    result = transcribe_audio(
        input_path, backend, tools=tools, work_dir=work_dir, timestamp_policy=timestamp_policy
    )
    transcript = export_transcript(result, transcript_id=transcript_id)

    def verify(written: bytes) -> None:
        if loads(written) != transcript:
            raise TranscriptContractError("Written transcript does not match the exported data.")

    write_new_file(
        output_path, dumps(transcript).encode("utf-8"), validate=verify, on_published=on_published
    )

    analysis = result.timestamps
    return TranscriptionOutcome(
        transcript=transcript,
        timestamp_status=analysis.status,
        timestamp_warnings=len(analysis.normalized_report.warnings),
        normalization_actions_applied=sum(action.applied for action in analysis.actions),
        processing_seconds=time.perf_counter() - started,
    )
