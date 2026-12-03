"""Fakes and sample transcripts for translation and batch tests (no model weights)."""

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from audio_processor.public_transcript import PublicTranscript, validate_data

EXAMPLES = Path(__file__).resolve().parents[3] / "packages/shared/schemas/examples"


def minimal_document() -> dict[str, Any]:
    """The shared minimal example: two speech segments and one music segment (``♪``)."""
    data: dict[str, Any] = json.loads((EXAMPLES / "transcript.v1.minimal.json").read_text())
    return data


def minimal_transcript(**changes: Any) -> PublicTranscript:
    return validate_data({**minimal_document(), **changes})


class FakeTranslator:
    """Translation backend double: ``EN(<text>)`` for each input, with call recording."""

    name = "fake-translator"
    model_id = "fake/translator@0000000000000000000000000000000000000000"
    source_language = "da"
    target_language = "en"

    def __init__(self, transform: Callable[[Sequence[str]], list[str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.prepared = 0
        self._transform = transform

    def prepare(self) -> None:
        self.prepared += 1

    def translate(self, texts: Sequence[str]) -> list[str]:
        self.calls.append(list(texts))
        if self._transform is not None:
            return self._transform(texts)
        return [f"EN({text})" for text in texts]
