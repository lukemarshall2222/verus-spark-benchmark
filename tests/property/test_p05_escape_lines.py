"""Property 5: Escape-hatch lines are trusted lines.

**Validates: Requirements 14.9, 14.16**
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
from harness.spec.elements import SourceSpan


@given(
    line_count=st.integers(min_value=1, max_value=80),
    data=st.data(),
)
def test_every_counted_escape_span_line_is_trusted(line_count: int, data: st.DataObject) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 5: Escape-hatch lines are trusted lines
    first = data.draw(st.integers(min_value=1, max_value=line_count), label="first")
    last = data.draw(st.integers(min_value=first, max_value=line_count), label="last")
    source = "\n".join("execute();" for _ in range(line_count))
    spans = tuple(
        ConstructSpan("solution.adb", line, line, "executable") for line in range(1, line_count + 1)
    )
    result = classify_lines(
        {"solution.adb": source},
        spans,
        (SourceSpan("solution.adb", first, last),),
        LineClassificationRules("rules-v1", {"executable": LineCategory.EXECUTABLE}),
    )

    assert isinstance(result, LineCounts)
    for line in range(first, last + 1):
        assert result.assignments[("solution.adb", line)] is LineCategory.TRUSTED_ESCAPE_HATCH
