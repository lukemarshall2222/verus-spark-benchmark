"""Property 4: Line-count sum invariant and single assignment.

**Validates: Requirements 14.7, 14.8, 14.13**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.lines import (
    ConstructSpan,
    LineCategory,
    LineClassificationRules,
    LineCounts,
    classify_lines,
)

CATEGORY_SETS = st.lists(
    st.sampled_from(tuple(LineCategory)), min_size=1, max_size=len(LineCategory), unique=True
)


@given(lines=st.lists(CATEGORY_SETS, min_size=0, max_size=40))
def test_each_counted_line_is_assigned_once_and_counts_sum(
    lines: list[list[LineCategory]],
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 4: Line-count sum invariant and single assignment
    source = "\n".join(f"statement_{index};" for index in range(len(lines)))
    mapping = {category.value: category for category in LineCategory}
    spans = tuple(
        ConstructSpan("solution.rs", line_number, line_number, category.value)
        for line_number, categories in enumerate(lines, start=1)
        for category in categories
    )
    result = classify_lines(
        {"solution.rs": source},
        spans,
        (),
        LineClassificationRules("rules-v1", mapping),
    )

    assert isinstance(result, LineCounts)
    assert result.total == len(lines)
    assert sum(result.by_category.values()) == result.total
    assert len(result.assignments) == result.total
    for line_number, categories in enumerate(lines, start=1):
        expected = next(category for category in LineCategory if category in categories)
        assert result.assignments[("solution.rs", line_number)] is expected
