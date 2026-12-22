"""Property 31: Median lies within range and statistics are order-invariant.

**Validates: Requirements 33.2, 33.3, 29.11**
"""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from harness.stats.descriptive import summarize


@st.composite
def samples_and_permutation(draw: st.DrawFn) -> tuple[list[int], list[int]]:
    samples = draw(
        st.lists(
            st.integers(min_value=0, max_value=10**12),
            min_size=1,
            max_size=30,
        )
    )
    permutation = draw(st.permutations(samples))
    return samples, list(permutation)


@given(case=samples_and_permutation())
def test_median_range_and_order_invariance(case: tuple[list[int], list[int]]) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 31: Median lies within range
    # and statistics are order-invariant.
    samples, permutation = case
    original = summarize(samples)
    reordered = summarize(permutation)

    assert Decimal(original.minimum) <= Decimal(original.median) <= Decimal(original.maximum)
    assert Decimal(original.iqr) >= 0
    assert original == reordered
