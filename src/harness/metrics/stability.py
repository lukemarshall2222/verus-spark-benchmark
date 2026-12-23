"""Pass/fail classification and derived stability metrics."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from harness.canonical import NOT_AVAILABLE, decimal_str
from harness.metrics.goals import GoalOutcome, MappedGoal, goal_identity
from harness.metrics.outcome import TaskOutcome
from harness.stats.descriptive import Summary, summarize

type GoalId = tuple[str, str, str, str, int | str]


class GoalDecisionStatus(StrEnum):
    PASS = "passing"
    FAIL = "failing"
    NOT_DECIDED = "not_decided"


@dataclass(frozen=True, slots=True)
class QueryExecution:
    """One archived query execution sent to one Solver."""

    proof_goal: GoalId
    solver: str
    solver_version: str
    result: str
    solver_cpu_ms: int
    applicable: bool = True
    within_base_limits: bool = True


@dataclass(frozen=True, slots=True)
class GoalDecision:
    proof_goal: GoalId
    status: GoalDecisionStatus


@dataclass(frozen=True, slots=True)
class MutatedRun:
    """The fields needed to re-derive one Mutated_Run's stability metrics."""

    run_id: str
    family: str
    kind: str
    task_outcome: TaskOutcome | str | None = None
    goals: tuple[MappedGoal, ...] = ()
    query_executions: tuple[QueryExecution, ...] = ()
    base_goal_ids: tuple[GoalId, ...] = ()
    discarded: bool = False
    invalid: bool = False
    default_seed: bool = False
    reproduction: bool = False
    verification_time_ms: int | str = NOT_AVAILABLE
    termination_cause: str = "completed"
    inverse_rename_map: Mapping[str, str] = field(default_factory=dict)
    inverse_position_map: Mapping[int, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MutatedRunEvaluation:
    run_id: str
    passed: bool | None
    goal_decisions: tuple[GoalDecision, ...]
    query_records: tuple[QueryExecution, ...]

    @property
    def all_not_decided(self) -> bool:
        return bool(self.goal_decisions) and all(
            decision.status is GoalDecisionStatus.NOT_DECIDED for decision in self.goal_decisions
        )


@dataclass(frozen=True, slots=True)
class PerGoalRate:
    proof_goal: GoalId
    stability_rate: str
    passing: int
    counted: int


@dataclass(frozen=True, slots=True)
class TimeSpread:
    summary: Summary | str
    included: int
    censored: int
    timeouts: int


@dataclass(frozen=True, slots=True)
class PerGoalTimeSpread:
    proof_goal: GoalId
    summary: Summary


@dataclass(frozen=True, slots=True)
class StabilityMetrics:
    task_id: str
    tool: str
    mutation_family: str
    stability_rate: str
    passing: int
    failing: int
    counted: int
    per_goal_rates: tuple[PerGoalRate, ...]
    discarded_counts: Mapping[str, int]
    time_spread: TimeSpread
    per_goal_time_spreads: tuple[PerGoalTimeSpread, ...]


def _query_family(family: str) -> bool:
    normalized = family.lower().replace("-", "_")
    return normalized in {"query", "query_mutation"}


def _source_family(family: str) -> bool:
    normalized = family.lower().replace("-", "_")
    return normalized in {"source", "source_mutation"}


def _proved_result(result: str) -> bool:
    return result.lower() in {"unsat", "proved", "valid", "sat_proved", "success"}


def query_goal_decisions(run: MutatedRun) -> tuple[GoalDecision, ...]:
    """Classify every query-backed base goal as passing, failing, or not decided."""

    goal_ids = list(run.base_goal_ids)
    for query in run.query_executions:
        if query.proof_goal not in goal_ids:
            goal_ids.append(query.proof_goal)

    decisions: list[GoalDecision] = []
    for proof_goal in goal_ids:
        applicable = tuple(
            query
            for query in run.query_executions
            if query.proof_goal == proof_goal and query.applicable
        )
        if not applicable:
            status = GoalDecisionStatus.NOT_DECIDED
        elif any(query.within_base_limits and _proved_result(query.result) for query in applicable):
            status = GoalDecisionStatus.PASS
        else:
            status = GoalDecisionStatus.FAIL
        decisions.append(GoalDecision(proof_goal, status))
    return tuple(decisions)


def _map_identifier(value: str, inverse_map: Mapping[str, str]) -> str:
    if value in inverse_map:
        return inverse_map[value]
    result = value
    for renamed, original in sorted(inverse_map.items(), key=lambda item: -len(item[0])):
        result = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(renamed)}(?![A-Za-z0-9_])", original, result)
    return result


def source_goal_identity(run: MutatedRun, goal: MappedGoal) -> GoalId:
    """Map a Source_Mutation goal through the recorded inverse mutation."""

    identity = goal_identity(goal)
    ordinal = identity[4]
    if isinstance(ordinal, int):
        ordinal = run.inverse_position_map.get(ordinal, ordinal)
    return (
        identity[0],
        _map_identifier(identity[1], run.inverse_rename_map),
        _map_identifier(identity[2], run.inverse_rename_map),
        identity[3],
        ordinal,
    )


def _goal_decisions(run: MutatedRun) -> tuple[GoalDecision, ...]:
    if _query_family(run.family) or run.default_seed:
        return query_goal_decisions(run)

    decisions: list[GoalDecision] = []
    for goal in run.goals:
        if goal.goal_outcome is None:
            continue
        proof_goal = (
            source_goal_identity(run, goal) if _source_family(run.family) else goal_identity(goal)
        )
        status = (
            GoalDecisionStatus.PASS
            if goal.goal_outcome is GoalOutcome.PROVED
            else GoalDecisionStatus.FAIL
        )
        decisions.append(GoalDecision(proof_goal, status))
    return tuple(decisions)


def evaluate_mutated_run(run: MutatedRun) -> MutatedRunEvaluation:
    """Derive protocol pass/fail and per-goal results for one run."""

    if run.discarded:
        return MutatedRunEvaluation(run.run_id, None, (), run.query_executions)

    decisions = _goal_decisions(run)
    if _query_family(run.family) or run.default_seed:
        decided = tuple(
            decision
            for decision in decisions
            if decision.status is not GoalDecisionStatus.NOT_DECIDED
        )
        passed = (
            run.termination_cause == "completed"
            and bool(decided)
            and all(decision.status is GoalDecisionStatus.PASS for decision in decided)
        )
    else:
        outcome = (
            run.task_outcome.value
            if isinstance(run.task_outcome, TaskOutcome)
            else run.task_outcome
        )
        passed = outcome == TaskOutcome.FULLY_VERIFIED.value
    return MutatedRunEvaluation(run.run_id, passed, decisions, run.query_executions)


def _excluded_from_rate(run: MutatedRun, evaluation: MutatedRunEvaluation) -> bool:
    return (
        run.discarded
        or run.invalid
        or run.default_seed
        or run.reproduction
        or ((_query_family(run.family)) and evaluation.all_not_decided)
    )


def _rate_exact(passing: int, counted: int, precision: int) -> str:
    if counted == 0:
        return NOT_AVAILABLE
    return decimal_str(Decimal(passing) / Decimal(counted), precision)


def _per_goal_rates(
    counted: tuple[tuple[MutatedRun, MutatedRunEvaluation], ...],
    family_runs: tuple[MutatedRun, ...],
    precision: int,
) -> tuple[PerGoalRate, ...]:
    ordered_ids: list[GoalId] = []
    observations: dict[GoalId, list[GoalDecisionStatus]] = {}
    for run in family_runs:
        for proof_goal in run.base_goal_ids:
            if proof_goal not in observations:
                ordered_ids.append(proof_goal)
                observations[proof_goal] = []
    for _run, evaluation in counted:
        for decision in evaluation.goal_decisions:
            if decision.proof_goal not in observations:
                ordered_ids.append(decision.proof_goal)
                observations[decision.proof_goal] = []
            if decision.status is GoalDecisionStatus.NOT_DECIDED:
                continue
            observations[decision.proof_goal].append(decision.status)
    return tuple(
        PerGoalRate(
            proof_goal,
            _rate_exact(
                sum(status is GoalDecisionStatus.PASS for status in observations[proof_goal]),
                len(observations[proof_goal]),
                precision,
            ),
            sum(status is GoalDecisionStatus.PASS for status in observations[proof_goal]),
            len(observations[proof_goal]),
        )
        for proof_goal in ordered_ids
    )


def _seed_runs(
    runs: tuple[MutatedRun, ...],
) -> tuple[tuple[MutatedRun, MutatedRunEvaluation], ...]:
    included: list[tuple[MutatedRun, MutatedRunEvaluation]] = []
    for run in runs:
        normalized_kind = run.kind.lower().replace("-", "_")
        if normalized_kind != "solver_seed_change" and not run.default_seed:
            continue
        evaluation = evaluate_mutated_run(run)
        if run.discarded or run.invalid or run.reproduction or evaluation.all_not_decided:
            continue
        if not isinstance(run.verification_time_ms, int) or isinstance(
            run.verification_time_ms, bool
        ):
            continue
        included.append((run, evaluation))
    return tuple(included)


def _time_spreads(
    runs: tuple[MutatedRun, ...], precision: int, quantile_method: str
) -> tuple[TimeSpread, tuple[PerGoalTimeSpread, ...]]:
    included = _seed_runs(runs)
    censored_values = tuple(
        run.verification_time_ms
        for run, evaluation in included
        if evaluation.passed is False and isinstance(run.verification_time_ms, int)
    )
    completed_values = tuple(
        run.verification_time_ms
        for run, evaluation in included
        if evaluation.passed is True and isinstance(run.verification_time_ms, int)
    )
    timeouts = sum(
        run.termination_cause.lower() in {"solver_timeout", "timeout", "time_limit_exceeded"}
        for run, evaluation in included
        if evaluation.passed is False
    )
    if len(included) < 2:
        spread = TimeSpread(NOT_AVAILABLE, len(included), len(censored_values), timeouts)
    else:
        spread = TimeSpread(
            summarize(
                completed_values,
                censored_values,
                precision=precision,
                quantile_method=quantile_method,
            ),
            len(included),
            len(censored_values),
            timeouts,
        )

    per_goal_values: dict[GoalId, list[int]] = {}
    for run, _evaluation in included:
        sums: dict[GoalId, int] = {}
        for query in run.query_executions:
            if query.applicable:
                sums[query.proof_goal] = sums.get(query.proof_goal, 0) + query.solver_cpu_ms
        for proof_goal, total in sums.items():
            per_goal_values.setdefault(proof_goal, []).append(total)
    per_goal_spreads = tuple(
        PerGoalTimeSpread(
            proof_goal,
            summarize(values, precision=precision, quantile_method=quantile_method),
        )
        for proof_goal, values in per_goal_values.items()
    )
    return spread, per_goal_spreads


def stability_metrics(
    task_id: str,
    tool: str,
    mutation_family: str,
    runs: Iterable[MutatedRun],
    *,
    precision: int = 6,
    quantile_method: str = "linear",
) -> StabilityMetrics:
    """Derive one StabilityDerivedRecord payload from immutable runs."""

    all_runs = tuple(runs)
    normalized_family = mutation_family.lower().replace("-", "_")
    family_runs = tuple(
        run for run in all_runs if run.family.lower().replace("-", "_") == normalized_family
    )
    evaluated = tuple((run, evaluate_mutated_run(run)) for run in family_runs)
    counted = tuple(
        (run, evaluation)
        for run, evaluation in evaluated
        if not _excluded_from_rate(run, evaluation)
    )
    passing = sum(evaluation.passed is True for _run, evaluation in counted)
    failing = sum(evaluation.passed is False for _run, evaluation in counted)
    if passing + failing != len(counted):
        raise ValueError("every counted Mutated_Run must be passing or failing")

    discarded_counts: dict[str, int] = {}
    for run in all_runs:
        if _source_family(run.family) and run.discarded:
            discarded_counts[run.kind] = discarded_counts.get(run.kind, 0) + 1
    time_spread, per_goal_time_spreads = _time_spreads(all_runs, precision, quantile_method)
    return StabilityMetrics(
        task_id=task_id,
        tool=tool,
        mutation_family=mutation_family,
        stability_rate=_rate_exact(passing, len(counted), precision),
        passing=passing,
        failing=failing,
        counted=len(counted),
        per_goal_rates=_per_goal_rates(counted, family_runs, precision),
        discarded_counts=discarded_counts,
        time_spread=time_spread,
        per_goal_time_spreads=per_goal_time_spreads,
    )
