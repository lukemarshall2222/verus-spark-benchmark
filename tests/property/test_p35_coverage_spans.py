"""Property 35: Coverage never reports a unit inside an escape span.

**Validates: Requirements 15.7**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.coverage import CoverageRun, ExecutableUnit, coverage_check
from harness.spec.elements import SourceSpan


@given(
    starts_and_lengths=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=500),
            st.integers(min_value=0, max_value=20),
        ),
        max_size=40,
    ),
    escaped=st.sets(st.integers(min_value=0, max_value=39)),
    analyzed=st.sets(st.integers(min_value=0, max_value=39)),
)
def test_units_inside_escape_spans_are_never_reported(
    starts_and_lengths: list[tuple[int, int]], escaped: set[int], analyzed: set[int]
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 35: Coverage check never reports a unit
    # inside an Escape_Hatch span.
    units = tuple(
        ExecutableUnit(f"unit_{index}", "solution.rs", start, start + length, "crate")
        for index, (start, length) in enumerate(starts_and_lengths)
    )
    valid_escaped = escaped & set(range(len(units)))
    spans = tuple(
        SourceSpan(units[index].file, units[index].first_line, units[index].last_line)
        for index in valid_escaped
    )
    analyzed_names = {units[index].name for index in analyzed if index < len(units)}

    result = coverage_check(
        CoverageRun("verus", "completed", "has_results"),
        units,
        {unit.name: unit.name in analyzed_names for unit in units},
        spans,
    )

    reported = {occurrence.enclosing_unit for occurrence in result.occurrences}
    assert reported.isdisjoint({units[index].name for index in valid_escaped})
