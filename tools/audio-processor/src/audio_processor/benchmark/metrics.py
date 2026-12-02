"""Benchmark values that always state whether they were measured, estimated or unavailable."""

import math
import statistics
from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, NonNegativeInt, model_validator

MetricStatus = Literal["measured", "estimated", "unavailable"]


class Metric(BaseModel):
    """One value with its unit and provenance.

    ``measured`` values were observed directly; ``estimated`` values are derived and say how
    in ``note``; ``unavailable`` values have no value and say why in ``note``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: float | None
    unit: str
    status: MetricStatus
    note: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status == "unavailable":
            if self.value is not None:
                raise ValueError("an unavailable metric has no value")
            if not self.note:
                raise ValueError("an unavailable metric must explain why")
        else:
            if self.value is None or not math.isfinite(self.value):
                raise ValueError(f"a {self.status} metric needs a finite value")
            if self.status == "estimated" and not self.note:
                raise ValueError("an estimated metric must explain how it was derived")
        return self


def measured(value: float, unit: str, note: str | None = None) -> Metric:
    return Metric(value=value, unit=unit, status="measured", note=note)


def estimated(value: float, unit: str, note: str) -> Metric:
    return Metric(value=value, unit=unit, status="estimated", note=note)


def unavailable(unit: str, note: str) -> Metric:
    return Metric(value=None, unit=unit, status="unavailable", note=note)


class Summary(BaseModel):
    """Median, minimum and maximum of repeated values (all ``unavailable`` when empty)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    count: NonNegativeInt
    median: Metric
    minimum: Metric
    maximum: Metric


def summarize(
    values: Sequence[float], unit: str, *, status: Literal["measured", "estimated"] = "measured"
) -> Summary:
    """Summarize repeated values; the median is the primary statistic."""
    if not values:
        missing = unavailable(unit, "no completed runs")
        return Summary(count=0, median=missing, minimum=missing, maximum=missing)
    note = None if status == "measured" else "summary of estimated values"

    def make(value: float) -> Metric:
        return Metric(value=value, unit=unit, status=status, note=note)

    return Summary(
        count=len(values),
        median=make(statistics.median(values)),
        minimum=make(min(values)),
        maximum=make(max(values)),
    )
