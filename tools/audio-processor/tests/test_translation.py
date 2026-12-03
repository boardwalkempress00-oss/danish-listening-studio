"""Segment-level translation of public transcripts (backend-independent)."""

import pytest

from audio_processor.errors import (
    TranscriptContractError,
    TranslationError,
    TranslationOutputError,
)
from audio_processor.public_transcript import dumps, loads
from audio_processor.translation import translate_transcript
from tests.translation_support import FakeTranslator, minimal_document, minimal_transcript


def test_speech_segments_get_english_and_everything_else_is_preserved() -> None:
    source = minimal_transcript()
    backend = FakeTranslator()

    translated, outcome = translate_transcript(source, backend)

    assert translated.segments[0].translations["en"].text == "EN(Hej og velkommen.)"
    assert translated.segments[1].translations == {}  # ♪ is not speech
    assert translated.segments[2].translations["en"].text == "EN(Godmorgen.)"
    # Danish text, timings, words, identity and metadata are unchanged.
    for before, after in zip(source.segments, translated.segments, strict=True):
        assert after.model_copy(update={"translations": {}}) == before
    assert translated.model_copy(update={"segments": source.segments}) == source
    assert (outcome.segments_translated, outcome.segments_skipped) == (2, 1)
    assert outcome.target_language == "en"
    assert loads(dumps(translated)) == translated  # still a valid contract document


def test_segments_are_sent_in_batches_with_trimmed_text() -> None:
    document = minimal_document()
    document["segments"][0]["text"] = "  Hej og velkommen.  "
    backend = FakeTranslator()

    translate_transcript(minimal_transcript(segments=document["segments"]), backend, batch_size=1)

    assert backend.calls == [["Hej og velkommen."], ["Godmorgen."]]


def test_transcript_without_speech_needs_no_backend_call() -> None:
    document = minimal_document()
    music = document["segments"][1]
    backend = FakeTranslator()

    translated, outcome = translate_transcript(
        minimal_transcript(segments=[{**music, "id": 0}]), backend
    )

    assert backend.calls == []
    assert outcome.segments_translated == 0
    assert translated.segments[0].translations == {}


def test_backend_output_is_stripped() -> None:
    backend = FakeTranslator(lambda texts: [f"  {text}!\n" for text in texts])

    translated, _ = translate_transcript(minimal_transcript(), backend)

    assert translated.segments[0].translations["en"].text == "Hej og velkommen.!"


@pytest.mark.parametrize(
    ("transform", "message"),
    [
        (lambda texts: ["only one"], "returned 1 texts for 2 segments"),
        (lambda texts: ["ok", "   "], "empty translation for segment 2"),
        (lambda texts: ["ok", None], "empty translation for segment 2"),
    ],
)
def test_unusable_backend_output_fails(transform: object, message: str) -> None:
    backend = FakeTranslator(transform)  # type: ignore[arg-type]  # deliberately malformed

    with pytest.raises(TranslationOutputError, match=message):
        translate_transcript(minimal_transcript(), backend)


def test_language_mismatch_is_refused() -> None:
    with pytest.raises(TranslationError, match="does not match"):
        translate_transcript(minimal_transcript(language="sv"), FakeTranslator())


def test_target_equal_to_source_is_refused() -> None:
    backend = FakeTranslator()
    backend.target_language = "da"

    with pytest.raises(TranslationError, match="must differ"):
        translate_transcript(minimal_transcript(), backend)


def test_existing_target_translations_are_never_replaced() -> None:
    translated, _ = translate_transcript(minimal_transcript(), FakeTranslator())

    with pytest.raises(TranslationError, match="already contains 'en'"):
        translate_transcript(translated, FakeTranslator())


def test_other_languages_are_kept() -> None:
    document = minimal_document()
    document["segments"][0]["translations"] = {"de": {"text": "Hallo."}}

    translated, _ = translate_transcript(
        minimal_transcript(segments=document["segments"]), FakeTranslator()
    )

    assert set(translated.segments[0].translations) == {"de", "en"}


def test_invalid_batch_size_is_rejected() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        translate_transcript(minimal_transcript(), FakeTranslator(), batch_size=0)


def test_translated_document_is_revalidated(monkeypatch: pytest.MonkeyPatch) -> None:
    from audio_processor import translation

    def reject(data: object, label: str) -> None:
        raise TranscriptContractError(f"{label} violates the transcript contract")

    monkeypatch.setattr(translation, "validate_data", reject)

    with pytest.raises(TranscriptContractError, match="Translated transcript"):
        translate_transcript(minimal_transcript(), FakeTranslator())
