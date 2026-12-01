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
