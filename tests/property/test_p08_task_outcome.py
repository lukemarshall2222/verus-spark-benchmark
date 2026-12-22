"""Property 8: Task_Outcome derivation is total and single-valued.

**Validates: Requirements 11.15, 11.16, 11.17, 11.18, 11.19**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.goals import ReportedGoal, map_goals
from harness.metrics.outcome import RunOutcomeInput, TaskOutcome, task_outcome


@given(
    outcome_incomplete=st.booleans(),
    goal_results_state=st.sampled_from(("has_results", "no_results", "partial")),
    termination_cause=st.sampled_from(("completed", "wall_clock_exceeded", "abnormal")),
    all_proved=st.booleans(),
    zero_goals=st.booleans(),
)
def test_task_outcome_matches_independent_decision_table(
    outcome_incomplete: bool,
    goal_results_state: str,
    termination_cause: str,
    all_proved: bool,
    zero_goals: bool,
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 8:
    # Task_Outcome derivation is total and single-valued
    statuses = [] if zero_goals else ["proved" if all_proved else "unproved"]
    goals = map_goals(
        [ReportedGoal("spark", status, "p.adb", 1, "P.F", "check") for status in statuses],
        {"version": "1", "spark": {"proved": "proved", "unproved": "unproved"}},
    ).goals

    result = task_outcome(
        RunOutcomeInput(outcome_incomplete, goal_results_state, termination_cause, goals)
    )

    if outcome_incomplete:
        expected = None
    elif goal_results_state != "has_results" or termination_cause != "completed":
        expected = TaskOutcome.NOT_VERIFIED
    elif not goals or all_proved:
        expected = TaskOutcome.FULLY_VERIFIED
    else:
        expected = TaskOutcome.PARTIALLY_VERIFIED
    assert result.outcome is expected
    assert result.zero_goal_attention is (expected is TaskOutcome.FULLY_VERIFIED and not goals)
