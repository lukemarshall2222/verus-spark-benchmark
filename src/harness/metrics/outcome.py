"""Task-level outcome and within-Tool unit metrics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from harness.canonical import NOT_AVAILABLE
from harness.metrics.categories import VerusFunctionResult
from harness.metrics.goals import GoalOutcome, MappedGoal


class TaskOutcome(StrEnum):
    FULLY_VERIFIED = "fully_verified"
    PARTIALLY_VERIFIED = "partially_verified"
    NOT_VERIFIED = "not_verified"


@dataclass(frozen=True, slots=True)
class RunOutcomeInput:
    outcome_incomplete: bool
    goal_results_state: str
    termination_cause: str
    goals: Sequence[MappedGoal]


@dataclass(frozen=True, slots=True)
class TaskOutcomeResult:
    outcome: TaskOutcome | None
    zero_goal_attention: bool = False


@dataclass(frozen=True, slots=True)
class WithinToolUnitCounts:
    reported: int | str
    fully_proved: int | str


def task_outcome(run: RunOutcomeInput) -> TaskOutcomeResult:
    """Derive exactly one Task_Outcome from the protocol decision table."""

    if run.outcome_incomplete:
        return TaskOutcomeResult(None)
    if run.goal_results_state != "has_results" or run.termination_cause != "completed":
        return TaskOutcomeResult(TaskOutcome.NOT_VERIFIED)
    if all(goal.goal_outcome is GoalOutcome.PROVED for goal in run.goals):
        return TaskOutcomeResult(TaskOutcome.FULLY_VERIFIED, zero_goal_attention=not run.goals)
    return TaskOutcomeResult(TaskOutcome.PARTIALLY_VERIFIED)


def _confirmation_values(confirmations: Mapping[str, object]) -> Mapping[str, object]:
    confirmation = confirmations.get("E", confirmations)
    if isinstance(confirmation, Mapping):
        return confirmation
    values = getattr(confirmation, "values", {})
    return values if isinstance(values, Mapping) else {}


def _function_results(
    values: Mapping[str, object],
) -> tuple[VerusFunctionResult, ...] | None:
    raw = values.get("function_results")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    results: list[VerusFunctionResult] = []
    for item in raw:
        if isinstance(item, VerusFunctionResult):
            results.append(item)
        elif isinstance(item, Mapping):
            name = item.get("name")
            verified = item.get("verified_count")
            errors = item.get("error_count")
            if isinstance(name, str) and isinstance(verified, int) and isinstance(errors, int):
                results.append(VerusFunctionResult(name, verified, errors))
    return tuple(results)


def within_tool_units(
    goals: Sequence[MappedGoal], tool: str, confirmations: Mapping[str, object]
) -> WithinToolUnitCounts:
    """Count SPARK goal-bearing subprograms or confirmed Verus functions."""

    if tool == "spark":
        units: dict[str, list[MappedGoal]] = {}
        for goal in goals:
            if goal.enclosing_unit == NOT_AVAILABLE or "'Elab_" in goal.enclosing_unit:
                continue
            units.setdefault(goal.enclosing_unit, []).append(goal)
        fully_proved = sum(
            all(goal.goal_outcome is GoalOutcome.PROVED for goal in unit_goals)
            for unit_goals in units.values()
        )
        return WithinToolUnitCounts(len(units), fully_proved)

    if tool == "verus":
        values = _confirmation_values(confirmations)
        if values.get("function_details") is not True:
            return WithinToolUnitCounts(NOT_AVAILABLE, NOT_AVAILABLE)
        results = _function_results(values)
        if results is None:
            return WithinToolUnitCounts(NOT_AVAILABLE, NOT_AVAILABLE)
        return WithinToolUnitCounts(
            len(results), sum(result.error_count == 0 for result in results)
        )

    raise ValueError(f"unknown Tool {tool!r}")
