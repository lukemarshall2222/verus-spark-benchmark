"""Property 29: Broken_Goal kinds partition matched and unmatched goals.

**Validates: Requirements 31.3, 11.12**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.broken_goals import (
    ChangeRequest,
    MaintenanceRun,
    MaintenanceSolution,
    broken_goals,
)
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.outcome import TaskOutcome
from harness.metrics.patch import parse_patch


def _goal(line: int, ordinal: int, outcome: GoalOutcome) -> MappedGoal:
    return MappedGoal(
        "verus",
        outcome.value,
        "main.rs",
        line,
        "crate::f",
        "assert",
        ordinal,
        outcome,
        None,
        "assertions",
    )


@st.composite
def maintenance_cases(
    draw: st.DrawFn,
) -> tuple[tuple[MappedGoal, ...], tuple[MappedGoal, ...], str]:
    pre_count = draw(st.integers(min_value=0, max_value=10))
    post_count = draw(st.integers(min_value=0, max_value=10))
    outcomes = tuple(GoalOutcome)
    pre_outcomes = draw(st.lists(st.sampled_from(outcomes), min_size=pre_count, max_size=pre_count))
    post_outcomes = draw(
        st.lists(st.sampled_from(outcomes), min_size=post_count, max_size=post_count)
    )
    pre = tuple(_goal(index + 1, index + 1, outcome) for index, outcome in enumerate(pre_outcomes))
    post = tuple(
        _goal(index + 1, index + 1, outcome) for index, outcome in enumerate(post_outcomes)
    )
    patch = "\n".join(
        [
            "diff --git a/main.rs b/main.rs",
            "--- a/main.rs",
            "+++ b/main.rs",
            f"@@ -1,{pre_count} +1,{post_count} @@",
            *(f"-old-{index}" for index in range(pre_count)),
            *(f"+new-{index}" for index in range(post_count)),
        ]
    )
    return pre, post, patch


@given(case=maintenance_cases())
def test_broken_goal_kinds_use_disjoint_matched_and_unmatched_origins(
    case: tuple[tuple[MappedGoal, ...], tuple[MappedGoal, ...], str],
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 29: Broken_Goal kinds partition
    # the matched and unmatched goals.
    pre, post, patch_text = case
    patch = parse_patch(patch_text)
    pre_run = MaintenanceRun(
        "pre",
        "v1",
        "primary",
        1,
        2,
        "completed",
        "has_results",
        False,
        TaskOutcome.FULLY_VERIFIED,
        pre,
    )
    pre_repair = MaintenanceRun(
        "repair",
        "v2",
        "primary",
        3,
        4,
        "completed",
        "has_results",
        False,
        TaskOutcome.PARTIALLY_VERIFIED,
        post,
    )
    result = broken_goals(
        ChangeRequest("cr", "v1", {"verus": patch}),
        MaintenanceSolution("solution", "verus"),
        (pre_run,),
        {"pre": True},
        pre_repair,
    )

    assert result.available
    assert isinstance(result.broke, tuple)
    assert isinstance(result.added, tuple)
    assert isinstance(result.removed, tuple)
    assert isinstance(result.counts, dict)
    paired = min(len(pre), len(post))
    expected_broke = sum(
        pre[index].goal_outcome is GoalOutcome.PROVED
        and post[index].goal_outcome is not GoalOutcome.PROVED
        for index in range(paired)
    )
    assert result.counts == {
        "broke": expected_broke,
        "added": max(0, len(post) - len(pre)),
        "removed": max(0, len(pre) - len(post)),
    }
    assert all(goal.run_id == "repair" for goal in (*result.broke, *result.added))
    assert all(goal.run_id == "pre" for goal in result.removed)
