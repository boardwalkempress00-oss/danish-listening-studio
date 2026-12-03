"""Deterministic Danish text normalization and word/character error rates.

Normalization (version :data:`NORMALIZATION_VERSION`), applied identically to the reference
and to every hypothesis before scoring:

1. Unicode NFC, so a decomposed ``a`` + combining ring becomes ``å``.
2. Lower case (``str.lower``). ``æ``, ``ø`` and ``å`` are kept; accents such as ``é`` are
   kept; nothing is transliterated (``aa`` is **not** rewritten to ``å``).
3. Every character that is not a letter, digit or combining mark (Unicode categories
   ``L*``, ``N*``, ``M*``) becomes a space: punctuation, hyphens, apostrophes, symbols.
   ``tv-program`` therefore scores as two words, ``Peter's`` as ``peter s``.
4. Whitespace runs collapse to one space; leading and trailing spaces are removed.

Not normalized, so they count as errors: numbers written as digits versus words, compound
words written together versus apart, filler words (``øh``), and spelling variants. Keep
references consistent with these rules (see the benchmark runbook).

Scores:

- **WER** = (substitutions + deletions + insertions) / reference words.
- **CER** = character edit distance / reference characters, on the normalized text
  including its single separating spaces.

Both are undefined (reported unavailable) for an empty normalized reference. The edit
distance uses a bit-parallel algorithm (Hyyrö 2003), which is exact and fast enough for
long transcripts; the substitution/deletion/insertion breakdown uses dynamic programming
and is only computed when the alignment table is small enough.
"""

import unicodedata
from collections.abc import Hashable, Sequence
from typing import Self

from pydantic import BaseModel, ConfigDict, NonNegativeInt, model_validator

from audio_processor.benchmark.metrics import Metric, measured, unavailable

NORMALIZATION_VERSION = "da-v1"
#: Largest alignment table (reference length x hypothesis length) for the S/D/I breakdown.
MAX_BREAKDOWN_CELLS = 4_000_000
_KEPT_CATEGORIES = frozenset("LNM")


def normalize_danish(text: str) -> str:
    """Normalize Danish text for scoring (see the module documentation)."""
    composed = unicodedata.normalize("NFC", text).lower()
    kept = "".join(
        character if unicodedata.category(character)[0] in _KEPT_CATEGORIES else " "
        for character in composed
    )
    return " ".join(kept.split())


def edit_distance(reference: Sequence[Hashable], hypothesis: Sequence[Hashable]) -> int:
    """Levenshtein distance between two sequences (bit-parallel, Hyyrö 2003)."""
    length = len(reference)
    if length == 0:
        return len(hypothesis)
    masks: dict[Hashable, int] = {}
    for position, token in enumerate(reference):
        masks[token] = masks.get(token, 0) | (1 << position)
    full = (1 << length) - 1
    top = 1 << (length - 1)
    positive, negative, score = full, 0, length
    for token in hypothesis:
        equal = masks.get(token, 0)
        vertical = equal | negative
        horizontal = ((((equal & positive) + positive) & full) ^ positive) | equal
        horizontal_positive = (negative | ~(horizontal | positive)) & full
        horizontal_negative = positive & horizontal
        if horizontal_positive & top:
            score += 1
        elif horizontal_negative & top:
            score -= 1
        horizontal_positive = ((horizontal_positive << 1) | 1) & full
        horizontal_negative = (horizontal_negative << 1) & full
        positive = (horizontal_negative | ~(vertical | horizontal_positive)) & full
        negative = horizontal_positive & vertical
    return score


class ErrorBreakdown(BaseModel):
    """Edit operations of a minimum-cost alignment (one of possibly several)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    substitutions: NonNegativeInt
    deletions: NonNegativeInt
    insertions: NonNegativeInt


def error_breakdown(
    reference: Sequence[Hashable], hypothesis: Sequence[Hashable]
) -> ErrorBreakdown | None:
    """Substitutions, deletions and insertions of a minimum-cost alignment.

    Among minimum-cost alignments the one with the fewest substitutions, then the fewest
    deletions, is chosen, so results are deterministic. Returns ``None`` when the table would
    exceed :data:`MAX_BREAKDOWN_CELLS`.
    """
    if (len(reference) + 1) * (len(hypothesis) + 1) > MAX_BREAKDOWN_CELLS:
        return None
    # Each cell: (cost, substitutions, deletions, insertions); tuples compare by cost first.
    previous = [(column, 0, 0, column) for column in range(len(hypothesis) + 1)]
    for row, expected in enumerate(reference, start=1):
        current = [(row, 0, row, 0)]
        for column, actual in enumerate(hypothesis, start=1):
            diagonal = previous[column - 1]
            if expected == actual:
                match = diagonal
            else:
                match = (diagonal[0] + 1, diagonal[1] + 1, diagonal[2], diagonal[3])
            up = previous[column]
            delete = (up[0] + 1, up[1], up[2] + 1, up[3])
            left = current[column - 1]
            insert = (left[0] + 1, left[1], left[2], left[3] + 1)
            current.append(min(match, delete, insert))
        previous = current
    _, substitutions, deletions, insertions = previous[-1]
    return ErrorBreakdown(substitutions=substitutions, deletions=deletions, insertions=insertions)


class ErrorRate(BaseModel):
    """An error rate with its counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rate: Metric
    errors: NonNegativeInt
    reference_length: NonNegativeInt
    hypothesis_length: NonNegativeInt
    breakdown: ErrorBreakdown | None

    @model_validator(mode="after")
    def _breakdown_adds_up(self) -> Self:
        if self.breakdown is not None:
            parts = self.breakdown
            if parts.substitutions + parts.deletions + parts.insertions != self.errors:
                raise ValueError("the breakdown must add up to the edit distance")
        return self


def error_rate(
    reference: Sequence[Hashable], hypothesis: Sequence[Hashable], unit: str
) -> ErrorRate:
    errors = edit_distance(reference, hypothesis)
    if reference:
        rate = measured(errors / len(reference), unit)
    else:
        rate = unavailable(unit, "the normalized reference is empty")
    return ErrorRate(
        rate=rate,
        errors=errors,
        reference_length=len(reference),
        hypothesis_length=len(hypothesis),
        breakdown=error_breakdown(reference, hypothesis),
    )


class AccuracyScore(BaseModel):
    """WER and CER of one hypothesis against a human-verified reference."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    normalization: str = NORMALIZATION_VERSION
    wer: ErrorRate
    cer: ErrorRate
    identical_to_reference: bool


def score(reference_text: str, hypothesis_text: str) -> AccuracyScore:
    """Score a hypothesis against a reference after :func:`normalize_danish`."""
    reference = normalize_danish(reference_text)
    hypothesis = normalize_danish(hypothesis_text)
    return AccuracyScore(
        wer=error_rate(reference.split(), hypothesis.split(), "ratio"),
        cer=error_rate(reference, hypothesis, "ratio"),
        identical_to_reference=reference == hypothesis,
    )
