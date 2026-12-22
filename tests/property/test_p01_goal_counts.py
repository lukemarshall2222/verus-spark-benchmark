"""Property 1: Goal-count sum invariant.

**Validates: Requirements 11.13, 11.14**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.goals import GoalOutcome, ReportedGoal, map_goals

_STATUSES = ("valid", "invalid", "timeout", "error", "new-status")
_OUTCOMES = tuple(outcome.value for outcome in GoalOutcome)


@given(
    st.lists(st.sampled_from(_STATUSES), max_size=100),
    st.dictionaries(st.sampled_from(_STATUSES), st.sampled_from(_OUTCOMES)),
)
def test_goal_count_sum_invariant(statuses: list[str], mapping: dict[str, str]) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 1: Goal-count sum invariant
    goals = [
        ReportedGoal("spark", status, "p.adb", index + 1, "P.F", "check")
        for index, status in enumerate(statuses)
    ]

    result = map_goals(goals, {"version": "generated", "spark": mapping})

    assert result.total == result.counts.total() + result.unmapped_count
    assert result.unmapped_count == sum(status not in mapping for status in statuses)
