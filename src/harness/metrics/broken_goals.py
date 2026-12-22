"""Broken_Goal classification for Change_Request maintenance runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from harness.canonical import NOT_AVAILABLE
from harness.metrics.cr_matching import match_across_cr
from harness.metrics.goals import GoalOutcome, MappedGoal, goal_identity
from harness.metrics.outcome import TaskOutcome
from harness.metrics.patch import LineMap


@dataclass(frozen=True, slots=True)
class ChangeRequest:
    identifier: str
    applied_to_version: str
    patches: Mapping[str, LineMap]


@dataclass(frozen=True, slots=True)
class MaintenanceSolution:
    identifier: str
    tool: str


@dataclass(frozen=True, slots=True)
class MaintenanceRun:
    run_id: str
    solution_version: str
    condition: str
    start_time: int
    end_time: int
    termination_cause: str
    goal_results_state: str
    outcome_incomplete: bool
    task_outcome: TaskOutcome | None
    goals: tuple[MappedGoal, ...]
    tool_error: str | None = None


class EligibilityView(Protocol):
    def is_eligible(self, run_id: str, at_time: int) -> bool: ...


type GateView = EligibilityView | Mapping[str, bool]


class BrokenGoalKind(StrEnum):
    BROKE = "broke"
    ADDED = "added"
    REMOVED = "removed"


@dataclass(frozen=True, slots=True)
class BrokenGoal:
    kind: BrokenGoalKind
    identity: tuple[str, str, str, str, int | str]
    goal_category: str
    goal_outcome: GoalOutcome | None
    run_id: str


@dataclass(frozen=True, slots=True)
class BrokenGoalResults:
    broke: tuple[BrokenGoal, ...] | str
    added: tuple[BrokenGoal, ...] | str
    removed: tuple[BrokenGoal, ...] | str
    counts: Mapping[str, int] | str
    reasons: tuple[str, ...] = ()
    pre_change_run_id: str | None = None
    pre_repair_run_id: str | None = None

    @property
    def available(self) -> bool:
        return not self.reasons


def _eligible(gate_view: GateView, run_id: str, at_time: int) -> bool:
    if isinstance(gate_view, Mapping):
        return gate_view.get(run_id, False)
    return gate_view.is_eligible(run_id, at_time)


def pre_change_run(
    cr: ChangeRequest,
    solution: MaintenanceSolution,
    runs: Sequence[MaintenanceRun],
    gate_view: GateView,
    *,
    pre_repair_end: int,
) -> MaintenanceRun | None:
    """Select Requirement 31.14's deterministic pre-change run."""

    del solution  # The CR identifies the version; the Solution identifies the patch Tool.
    candidates = sorted(
        (
            run
            for run in runs
            if run.solution_version == cr.applied_to_version and run.condition == "primary"
        ),
        key=lambda run: (run.start_time, run.run_id),
    )
    eligible_verified = [
        run
        for run in candidates
        if run.task_outcome is TaskOutcome.FULLY_VERIFIED
        and _eligible(gate_view, run.run_id, pre_repair_end)
    ]
    if eligible_verified:
        return eligible_verified[0]
    fallback = [
        run
        for run in candidates
        if run.termination_cause == "completed"
        and run.goal_results_state == "has_results"
        and not run.outcome_incomplete
    ]
    return fallback[0] if fallback else None


def _classified(kind: BrokenGoalKind, goal: MappedGoal, run_id: str) -> BrokenGoal:
    return BrokenGoal(kind, goal_identity(goal), goal.goal_category, goal.goal_outcome, run_id)


def _not_available(reasons: Sequence[str], pre_repair_run_id: str) -> BrokenGoalResults:
    return BrokenGoalResults(
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        tuple(dict.fromkeys(reasons)),
        pre_repair_run_id=pre_repair_run_id,
    )


def broken_goals(
    cr: ChangeRequest,
    solution: MaintenanceSolution,
    runs: Sequence[MaintenanceRun],
    gate_view: GateView,
    pre_repair: MaintenanceRun,
) -> BrokenGoalResults:
    """Classify broke, added, and removed goals with their source-run values."""

    reasons: list[str] = []
    if (
        pre_repair.termination_cause != "completed"
        or pre_repair.goal_results_state != "has_results"
    ):
        reason = f"Pre_Repair run ended with {pre_repair.termination_cause}"
        if pre_repair.tool_error:
            reason += f": {pre_repair.tool_error}"
        reasons.append(reason)
    if pre_repair.outcome_incomplete:
        reasons.append("Pre_Repair run is outcome-incomplete")

    selected = pre_change_run(
        cr,
        solution,
        runs,
        gate_view,
        pre_repair_end=pre_repair.end_time,
    )
    if selected is None:
        reasons.append("no pre-change Verification_Run")
    patch = cr.patches.get(solution.tool)
    if patch is None:
        reasons.append(f"no Change_Request patch for {solution.tool}")
    if reasons:
        return _not_available(reasons, pre_repair.run_id)
    assert selected is not None and patch is not None

    matching = match_across_cr(selected.goals, pre_repair.goals, patch)
    broke = tuple(
        _classified(BrokenGoalKind.BROKE, match.post_goal, pre_repair.run_id)
        for match in matching.matched
        if match.pre_goal.goal_outcome is GoalOutcome.PROVED
        and match.post_goal.goal_outcome is not GoalOutcome.PROVED
    )
    added = tuple(
        _classified(BrokenGoalKind.ADDED, goal, pre_repair.run_id) for goal in matching.added
    )
    removed = tuple(
        _classified(BrokenGoalKind.REMOVED, goal, selected.run_id) for goal in matching.removed
    )
    counts = {
        BrokenGoalKind.BROKE.value: len(broke),
        BrokenGoalKind.ADDED.value: len(added),
        BrokenGoalKind.REMOVED.value: len(removed),
    }
    return BrokenGoalResults(
        broke,
        added,
        removed,
        counts,
        pre_change_run_id=selected.run_id,
        pre_repair_run_id=pre_repair.run_id,
    )
