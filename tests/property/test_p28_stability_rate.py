"""Property 28: Stability_Rate is a proportion of counted runs.

**Validates: Requirements 29.5, 29.6, 29.8, 29.9**
"""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from harness.canonical import NOT_AVAILABLE
from harness.metrics.outcome import TaskOutcome
from harness.metrics.stability import MutatedRun, stability_metrics


@given(
    passing=st.integers(min_value=0, max_value=30),
    failing=st.integers(min_value=0, max_value=30),
    discarded=st.integers(min_value=0, max_value=10),
    invalid=st.integers(min_value=0, max_value=10),
)
def test_stability_rate_is_counted_pass_proportion(
    passing: int, failing: int, discarded: int, invalid: int
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 28: Stability_Rate is a
    # proportion of counted runs.
    runs = [
        MutatedRun(
            f"pass-{index}",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.FULLY_VERIFIED,
        )
        for index in range(passing)
    ]
    runs.extend(
        MutatedRun(
            f"fail-{index}",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.PARTIALLY_VERIFIED,
        )
        for index in range(failing)
    )
    runs.extend(
        MutatedRun(
            f"discard-{index}",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.FULLY_VERIFIED,
            discarded=True,
        )
        for index in range(discarded)
    )
    runs.extend(
        MutatedRun(
            f"invalid-{index}",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.FULLY_VERIFIED,
            invalid=True,
        )
        for index in range(invalid)
    )

    result = stability_metrics("task", "spark", "source_mutation", runs)

    assert result.counted == passing + failing
    assert result.counted == result.passing + result.failing
    if result.counted == 0:
        assert result.stability_rate == NOT_AVAILABLE
    else:
        rate = Decimal(result.stability_rate)
        assert Decimal(0) <= rate <= Decimal(1)
        assert rate == (Decimal(passing) / Decimal(passing + failing)).quantize(Decimal("0.000001"))
