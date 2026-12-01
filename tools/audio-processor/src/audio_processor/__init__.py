"""Local audio processing pipeline for Danish Listening Studio."""

from importlib.metadata import PackageNotFoundError, version

DISTRIBUTION_NAME = "danish-audio-processor"


def get_version() -> str:
    """Return the installed package version from distribution metadata."""
    try:
        return version(DISTRIBUTION_NAME)
    except PackageNotFoundError:  # pragma: no cover - only when running from an uninstalled tree
        return "0+unknown"


__version__ = get_version()

__all__ = ["DISTRIBUTION_NAME", "__version__", "get_version"]
