"""Exception hierarchy for audio processing.

All errors raised by the package derive from :class:`AudioProcessingError`, so callers
(the CLI, and later the transcription pipeline) can handle them uniformly. Messages
refer to files by name only, never by full local path.
"""


class AudioProcessingError(Exception):
    """Base class for all audio processing errors."""


class ExecutableNotFoundError(AudioProcessingError):
    """A required external executable (FFmpeg or FFprobe) is not available."""


class ProcessTimeoutError(AudioProcessingError):
    """An external process did not finish within its timeout."""


class InputFileError(AudioProcessingError):
    """The input path does not exist or is not a regular file."""


class UnsupportedFormatError(AudioProcessingError):
    """The input is not one of the supported audio formats."""


class InvalidAudioError(AudioProcessingError):
    """The input could not be read as audio, or its metadata is invalid."""


class OutputFileError(AudioProcessingError):
    """The output path is not usable."""


class OutputExistsError(OutputFileError):
    """The output file already exists and will not be overwritten."""


class OutputPublicationError(OutputFileError):
    """The output could not be published atomically without risking an overwrite.

    Raised when a hard link cannot be created in the output directory, for example on
    file systems without hard-link support. No output file is created.
    """


class ConversionError(AudioProcessingError):
    """FFmpeg failed to convert the audio."""


class OutputValidationError(ConversionError):
    """The converted output does not meet the required audio specification."""


class TranscriptionError(AudioProcessingError):
    """Base class for speech recognition errors."""


class BackendUnavailableError(TranscriptionError):
    """The transcription backend cannot run here (missing optional dependency or platform)."""


class ModelNotAvailableError(TranscriptionError):
    """The requested model is not available locally, or its files are invalid.

    Models are never downloaded implicitly and there is no fallback to another model.
    """


class InferenceError(TranscriptionError):
    """The backend failed while transcribing audio."""


class TranscriptionOutputError(TranscriptionError):
    """The backend returned output that does not match the expected structure."""


class TimestampValidationError(TranscriptionError):
    """Timestamps violate playback invariants and could not be normalized.

    The raw result and its diagnostics remain available; only the normalized result
    intended for synchronized playback is withheld.
    """


class TranscriptContractError(AudioProcessingError):
    """A transcript does not satisfy the public transcript data contract."""


class UnsupportedSchemaVersionError(TranscriptContractError):
    """A transcript document declares a schema version this reader does not support."""


class BackendConfigurationError(TranscriptionError):
    """A transcription backend was configured with incompatible or malformed options.

    ``parameter`` names the offending backend argument (for example ``"revision"``), so
    callers such as the CLI can point at the right option.
    """

    def __init__(self, message: str, *, parameter: str | None = None) -> None:
        super().__init__(message)
        self.parameter = parameter


class ModelIntegrityError(TranscriptionError):
    """Model files do not match the trusted hashes or metadata of the pinned revision."""


class UntrustedModelError(BackendConfigurationError):
    """The requested model is not registered, or its alias is not allowed in this context."""


class TranslationError(AudioProcessingError):
    """Translating a transcript failed."""


class TranslationOutputError(TranslationError):
    """The translation backend returned output that cannot be used (count or empty text)."""


class ResourceLimitError(AudioProcessingError):
    """The machine does not have the memory headroom to start or continue processing safely.

    ``reason`` is a stable machine-readable code such as ``memory_pressure`` or
    ``swap_growth``.
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason
