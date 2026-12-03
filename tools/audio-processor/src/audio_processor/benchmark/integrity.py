"""Benchmark access to the shared model registry (technical debt M3).

The registry of pinned, hash-verified MLX Whisper models and :func:`verify_model` moved to
:mod:`audio_processor.model_registry`, which production transcription uses too. This module
re-exports the same objects, so benchmark code, tests and existing reports keep working.
"""

from audio_processor.model_registry import (
    TRUSTED_MODELS,
    TrustedFile,
    TrustedModel,
    VerifiedFile,
    VerifiedModel,
    find_trusted_model,
    hub_cache_dir,
    sha256_file,
    snapshot_dir,
    verify_model,
)

__all__ = [
    "TRUSTED_MODELS",
    "TrustedFile",
    "TrustedModel",
    "VerifiedFile",
    "VerifiedModel",
    "find_trusted_model",
    "hub_cache_dir",
    "sha256_file",
    "snapshot_dir",
    "verify_model",
]
