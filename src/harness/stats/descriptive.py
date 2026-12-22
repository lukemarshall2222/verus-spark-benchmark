"""Deterministic descriptive statistics over integer observations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from harness.canonical import NOT_AVAILABLE, decimal_str


@dataclass(frozen=True, slots=True)
class Summary:
    """Median and spread serialized without binary floating-point values."""

    median: str
    iqr: str
    minimum: str
    maximum: str
    count: int
    censored: int
    quantile_method: str

    @property
    def min(self) -> str:
        """Return the minimum under the compact record field name."""

        return self.minimum

    @property
    def max(self) -> str:
        """Return the maximum under the compact record field name."""

        return self.maximum


_EMPTY_SUMMARY = Summary(
    median=NOT_AVAILABLE,
    iqr=NOT_AVAILABLE,
    minimum=NOT_AVAILABLE,
    maximum=NOT_AVAILABLE,
    count=0,
    censored=0,
    quantile_method="linear",
)


def _integer_samples(values: Iterable[int], field: str) -> tuple[int, ...]:
    result = tuple(values)
    if any(isinstance(value, bool) or not isinstance(value, int) for value in result):
        raise TypeError(f"{field} must contain only integer samples")
    return result


def _linear_quantile(ordered: tuple[int, ...], numerator: int, denominator: int) -> Decimal:
    """Return the Type-7 linear quantile using exact Decimal arithmetic."""

    if not ordered:
        raise ValueError("a quantile requires at least one sample")
    scaled = (len(ordered) - 1) * numerator
    lower_index, remainder = divmod(scaled, denominator)
    lower = Decimal(ordered[lower_index])
    if remainder == 0:
        return lower
    upper = Decimal(ordered[lower_index + 1])
    return lower + (upper - lower) * Decimal(remainder) / Decimal(denominator)


def summarize(
    samples: Iterable[int],
    censored: Iterable[int] = (),
    *,
    precision: int = 6,
    quantile_method: str = "linear",
) -> Summary:
    """Summarize integer samples, including separately identified censored values.

    Censored observations remain in the distribution because their measured
    verification time is known. The separate count preserves their status for
    stability reporting. ``linear`` is the configured Type-7 quantile method.
    """

    completed_values = _integer_samples(samples, "samples")
    censored_values = _integer_samples(censored, "censored")
    if quantile_method != "linear":
        raise ValueError(f"unsupported quantile method {quantile_method!r}")
    if not completed_values and not censored_values:
        return Summary(
            median=_EMPTY_SUMMARY.median,
            iqr=_EMPTY_SUMMARY.iqr,
            minimum=_EMPTY_SUMMARY.minimum,
            maximum=_EMPTY_SUMMARY.maximum,
            count=0,
            censored=0,
            quantile_method=quantile_method,
        )

    ordered = tuple(sorted((*completed_values, *censored_values)))
    q1 = _linear_quantile(ordered, 1, 4)
    median = _linear_quantile(ordered, 1, 2)
    q3 = _linear_quantile(ordered, 3, 4)
    return Summary(
        median=decimal_str(median, precision),
        iqr=decimal_str(q3 - q1, precision),
        minimum=decimal_str(ordered[0], precision),
        maximum=decimal_str(ordered[-1], precision),
        count=len(ordered),
        censored=len(censored_values),
        quantile_method=quantile_method,
    )
