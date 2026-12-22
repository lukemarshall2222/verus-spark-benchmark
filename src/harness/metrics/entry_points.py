"""Entry_Point goal attribution and fully-proved results."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from harness.canonical import NOT_AVAILABLE
from harness.metrics.callgraph import CallGraph
from harness.metrics.goals import GoalOutcome, MappedGoal


@dataclass(frozen=True, slots=True)
class EntryPointRun:
    tool: str
    termination_cause: str
    goal_results_state: str


@dataclass(frozen=True, slots=True)
class EntryPointResult:
    qualified_name: str
    fully_proved: bool


@dataclass(frozen=True, slots=True)
class EntryPointResults:
    declared: int | str
    fully_proved: int | str
    per_entry: tuple[EntryPointResult, ...] | str
    call_graph_version: str
    reasons: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return not self.reasons


def _call_graph_version(cfg: object) -> str:
    if isinstance(cfg, Mapping):
        value = cfg.get("call_graph_extraction_version", cfg.get("call_graph_version", "unknown"))
    else:
        value = getattr(
            cfg,
            "call_graph_extraction_version",
            getattr(cfg, "call_graph_version", "unknown"),
        )
    return str(value)


def _not_available(version: str, reasons: Sequence[str]) -> EntryPointResults:
    return EntryPointResults(
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        version,
        tuple(dict.fromkeys(reasons)),
    )


def entry_point_results(
    run: EntryPointRun,
    goals: Sequence[MappedGoal],
    graph: CallGraph | None,
    entry_points: Sequence[str],
    cfg: object,
    *,
    extraction_error: str | None = None,
) -> EntryPointResults:
    """Determine whether each declared Entry_Point's reachable goals are proved."""

    version = _call_graph_version(cfg)
    reasons: list[str] = []
    if run.termination_cause != "completed" or run.goal_results_state != "has_results":
        reasons.append("run did not complete with goal results")
    if graph is None:
        reasons.append(
            f"call graph extraction failed: {extraction_error}"
            if extraction_error
            else "call graph extraction failed"
        )
    if any(goal.unmapped for goal in goals):
        reasons.append("reported goal has an unmapped status")
    if any(goal.enclosing_unit == NOT_AVAILABLE or goal.file == NOT_AVAILABLE for goal in goals):
        reasons.append("reported goal has no attributable enclosing unit")

    attributions: list[str | None] = []
    if graph is not None:
        for goal in goals:
            if goal.enclosing_unit == NOT_AVAILABLE or goal.file == NOT_AVAILABLE:
                attributions.append(None)
                continue
            node = graph.attribution_node(goal.enclosing_unit, goal.file)
            attributions.append(node)
            if node is None:
                reasons.append(
                    f"reported goal is not attributable to a graph node: {goal.enclosing_unit}"
                )

    if reasons:
        return _not_available(version, reasons)
    assert graph is not None

    per_entry: list[EntryPointResult] = []
    for entry_point in entry_points:
        if entry_point not in graph.nodes:
            per_entry.append(EntryPointResult(entry_point, False))
            continue
        reachable = {entry_point, *graph.descendants(entry_point)}
        reachable_goals = (
            goal for goal, node in zip(goals, attributions, strict=True) if node in reachable
        )
        fully_proved = all(goal.goal_outcome is GoalOutcome.PROVED for goal in reachable_goals)
        per_entry.append(EntryPointResult(entry_point, fully_proved))

    results = tuple(per_entry)
    return EntryPointResults(
        declared=len(results),
        fully_proved=sum(result.fully_proved for result in results),
        per_entry=results,
        call_graph_version=version,
    )
