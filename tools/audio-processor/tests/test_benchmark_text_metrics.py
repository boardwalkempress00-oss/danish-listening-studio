"""Danish normalization, WER and CER on synthetic text (no Whisper output involved)."""

import random

import pytest
from pydantic import ValidationError

from audio_processor.benchmark import text_metrics
from audio_processor.benchmark.metrics import (
    Metric,
    estimated,
    measured,
    summarize,
    unavailable,
)
from audio_processor.benchmark.text_metrics import (
    ErrorBreakdown,
    ErrorRate,
    edit_distance,
    error_breakdown,
    normalize_danish,
    score,
)


def reference_distance(first: list[str] | str, second: list[str] | str) -> int:
    """Textbook Levenshtein dynamic programming, as an independent oracle."""
    previous = list(range(len(second) + 1))
    for row, a in enumerate(first, start=1):
        current = [row]
        for column, b in enumerate(second, start=1):
            current.append(
                min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (a != b))
            )
        previous = current
    return previous[-1]


# --- Normalization -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ÆBLE, ØL og ÅEN!", "æble øl og åen"),
        ("Blåmalet porcelæn.", "blåmalet porcelæn"),
        ("å", "å"),  # decomposed å is composed (NFC)
        ("Tv-program", "tv program"),
        ("Peter's bil", "peter s bil"),
        ("«Hej» — sagde hun…", "hej sagde hun"),
        ("Café i Århus", "café i århus"),  # accents kept, nothing transliterated
        ("Aarhus", "aarhus"),  # aa is not rewritten to å
        ("Kl. 12.30 kom 3 gæster", "kl 12 30 kom 3 gæster"),  # digits are kept as digits
        ("  flere   \n mellemrum\t", "flere mellemrum"),
        ("", ""),
        ("?!.,", ""),
    ],
)
def test_danish_normalization(text: str, expected: str) -> None:
    assert normalize_danish(text) == expected


def test_normalization_is_idempotent_and_keeps_danish_letters() -> None:
    text = "Rødgrød med fløde på Ærø — ÅÅ!"
    once = normalize_danish(text)

    assert normalize_danish(once) == once
    assert {"æ", "ø", "å"} <= set(once)
    assert text_metrics.NORMALIZATION_VERSION == "da-v1"


# --- Edit distance and breakdown -------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_bit_parallel_distance_matches_dynamic_programming(seed: int) -> None:
    generator = random.Random(seed)  # noqa: S311 - reproducible test data, not security
    alphabet = ["æ", "ø", "å", "a", "b", " "]
    for _ in range(25):
        first = [generator.choice(alphabet) for _ in range(generator.randint(0, 90))]
        second = [generator.choice(alphabet) for _ in range(generator.randint(0, 90))]
        expected = reference_distance(first, second)

        assert edit_distance(first, second) == expected
        breakdown = error_breakdown(first, second)
        assert breakdown is not None
        assert breakdown.substitutions + breakdown.deletions + breakdown.insertions == expected


def test_distance_handles_long_references_beyond_machine_words() -> None:
    first = ["ord"] * 150 + ["slut"]
    second = ["ord"] * 149 + ["slut", "ekstra"]

    assert edit_distance(first, second) == reference_distance(first, second) == 2


def test_breakdown_is_unavailable_for_very_large_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(text_metrics, "MAX_BREAKDOWN_CELLS", 10)
    rate = text_metrics.error_rate(list("abcdef"), list("abcxef"), "ratio")

    assert rate.breakdown is None
    assert rate.errors == 1  # the rate itself is still exact
    assert rate.rate.value == pytest.approx(1 / 6)


def test_breakdown_must_add_up_to_the_error_count() -> None:
    with pytest.raises(ValidationError, match="add up"):
        ErrorRate(
            rate=measured(0.5, "ratio"),
            errors=2,
            reference_length=4,
            hypothesis_length=4,
            breakdown=ErrorBreakdown(substitutions=1, deletions=0, insertions=0),
        )


# --- WER and CER -----------------------------------------------------------------------------


def test_identical_text_after_normalization_scores_zero() -> None:
    result = score("Jeg kan godt lide rødgrød med fløde.", "jeg kan godt lide RØDGRØD med fløde")

    assert result.wer.rate.value == 0.0
    assert result.cer.rate.value == 0.0
    assert result.identical_to_reference


def test_word_errors_are_counted_by_type() -> None:
    # reference: 7 words. One substitution (godt -> gerne), one deletion (med),
    # one insertion (meget).
    result = score("jeg kan godt lide rødgrød med fløde", "jeg kan gerne lide rødgrød fløde meget")

    assert result.wer.errors == 3
    assert result.wer.reference_length == 7
    assert result.wer.hypothesis_length == 7
    assert result.wer.rate.value == pytest.approx(3 / 7)
    assert result.wer.breakdown == ErrorBreakdown(substitutions=1, deletions=1, insertions=1)
    assert not result.identical_to_reference


def test_character_error_rate_uses_normalized_characters_and_spaces() -> None:
    result = score("Blåmalet", "blommaled")

    # blåmalet (8) -> blommaled (9): å->o, insert m, t->d.
    assert result.cer.errors == 3
    assert result.cer.reference_length == 8
    assert result.cer.rate.value == pytest.approx(3 / 8)
    assert result.wer.rate.value == 1.0


def test_split_compound_counts_as_substitution_plus_insertion() -> None:
    result = score("porcelæn", "på salén")

    assert result.wer.errors == 2
    assert result.wer.rate.value == 2.0  # WER can exceed 100% with insertions


def test_empty_hypothesis_is_all_deletions() -> None:
    result = score("en to tre", "")

    assert result.wer.rate.value == 1.0
    assert result.wer.breakdown == ErrorBreakdown(substitutions=0, deletions=3, insertions=0)


def test_empty_reference_makes_rates_unavailable() -> None:
    result = score("...", "hej")

    assert result.wer.rate.status == "unavailable"
    assert result.wer.rate.value is None
    assert result.cer.rate.status == "unavailable"
    assert result.wer.errors == 1


# --- Metric values ---------------------------------------------------------------------------


def test_metric_constructors_label_their_provenance() -> None:
    assert measured(1.5, "s").status == "measured"
    assert estimated(1.0, "s", "derived").note == "derived"
    missing = unavailable("s", "not measured")
    assert (missing.value, missing.status) == (None, "unavailable")


@pytest.mark.parametrize(
    "fields",
    [
        {"value": 1.0, "unit": "s", "status": "unavailable", "note": "why"},
        {"value": None, "unit": "s", "status": "unavailable"},
        {"value": None, "unit": "s", "status": "measured"},
        {"value": float("nan"), "unit": "s", "status": "measured"},
        {"value": 1.0, "unit": "s", "status": "estimated"},
    ],
)
def test_inconsistent_metrics_are_rejected(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Metric.model_validate(fields)


def test_summary_reports_median_minimum_and_maximum() -> None:
    summary = summarize([3.0, 1.0, 2.0, 10.0], "s")

    assert summary.count == 4
    assert summary.median.value == 2.5
    assert (summary.minimum.value, summary.maximum.value) == (1.0, 10.0)
    assert summarize([2.0], "s", status="estimated").median.status == "estimated"


def test_empty_summary_is_unavailable() -> None:
    summary = summarize([], "ratio")

    assert summary.count == 0
    assert summary.median.status == "unavailable"
