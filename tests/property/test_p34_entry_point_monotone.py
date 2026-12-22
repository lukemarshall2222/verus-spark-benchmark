"""Property 34: Entry_Point fully-proved is monotone in proved goals.

**Validates: Requirements 11.27**
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.callgraph import CallGraph
from harness.metrics.entry_points import EntryPointRun, entry_point_results
from harness.metrics.goals import GoalOutcome, MappedGoal


def _goal(node: str, outcome: GoalOutcome) -> MappedGoal:
    return MappedGoal("verus", outcome.value, "main.rs", 1, node, "assert", 1, outcome, None)


@st.composite
def graphs_and_goals(
    draw: st.DrawFn,
) -> tuple[CallGraph, tuple[MappedGoal, ...], tuple[str, ...]]:
    size = draw(st.integers(min_value=1, max_value=12))
    nodes = tuple(f"n{index}" for index in range(size))
    # Arbitrary directed edges cover DAGs, self-loops, and larger cycles.
    edges = draw(
        st.sets(
            st.tuples(
                st.integers(min_value=0, max_value=size - 1),
                st.integers(min_value=0, max_value=size - 1),
            ),
            max_size=min(size * size, 40),
        )
    )
    graph = CallGraph(nodes, ((nodes[source], nodes[target]) for source, target in edges))
    outcomes = draw(st.lists(st.sampled_from(tuple(GoalOutcome)), min_size=size, max_size=size))
    goals = tuple(_goal(node, outcome) for node, outcome in zip(nodes, outcomes, strict=True))
    entry_points = draw(st.lists(st.sampled_from(nodes), unique=True, max_size=size))
    return graph, goals, tuple(entry_points)


@given(case=graphs_and_goals())
def test_proving_more_goals_never_unproves_an_entry_point(
    case: tuple[CallGraph, tuple[MappedGoal, ...], tuple[str, ...]],
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 34: Entry_Point fully-proved is
    # monotone in proved goals.
    graph, goals, entry_points = case
    run = EntryPointRun("verus", "completed", "has_results")
    before = entry_point_results(run, goals, graph, entry_points, {"call_graph_version": "v1"})
    proved = tuple(
        replace(goal, goal_outcome=GoalOutcome.PROVED, unmapped_status=None) for goal in goals
    )
    after = entry_point_results(run, proved, graph, entry_points, {"call_graph_version": "v1"})

    assert before.available and after.available
    assert isinstance(before.per_entry, tuple)
    assert isinstance(after.per_entry, tuple)
    before_values = {result.qualified_name: result.fully_proved for result in before.per_entry}
    after_values = {result.qualified_name: result.fully_proved for result in after.per_entry}
    assert all(not value or after_values[name] for name, value in before_values.items())
