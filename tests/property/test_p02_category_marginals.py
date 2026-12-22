"""Property 2: Category-count marginal invariant.

**Validates: Requirements 12.3, 12.9**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.categories import CategoryConfig, categorize
from harness.metrics.goals import GoalOutcome, ReportedGoal, map_goals


@given(
    st.lists(
        st.tuples(
            st.sampled_from(tuple(outcome.value for outcome in GoalOutcome)),
            st.sampled_from(("range", "assertion", "unknown", None)),
        ),
        max_size=100,
    )
)
def test_category_marginals_equal_outcome_counts(
    goal_data: list[tuple[str, str | None]],
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 2: Category-count marginal invariant
    reported = [
        ReportedGoal("spark", outcome, "p.adb", index + 1, "P.F", check_kind)
        for index, (outcome, check_kind) in enumerate(goal_data)
    ]
    mapping = {outcome.value: outcome.value for outcome in GoalOutcome}
    goals = map_goals(reported, {"version": "1", "spark": mapping}).goals

    result = categorize(
        goals,
        {"range": "runtime_checks", "assertion": "assertions"},
        CategoryConfig("1", "spark", ("runtime_checks", "assertions")),
    )

    assert isinstance(result.counts, dict)
    for outcome in GoalOutcome:
        marginal = sum(values[outcome.value] for values in result.counts.values())
        assert marginal == sum(goal.goal_outcome is outcome for goal in goals)
