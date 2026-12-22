"""Proof-goal status mapping, identity, and count derivation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from harness.canonical import NOT_AVAILABLE
from harness.metrics.markers import MarkerKind, Markers


class GoalOutcome(StrEnum):
    PROVED = "proved"
    UNPROVED = "unproved"
    ERROR = "error"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class ReportedGoal:
    """One goal exactly as parsed from archived Tool output."""

    tool: str
    tool_status: str
    file: str | None = None
    line: int | None = None
    enclosing_unit: str | None = None
    check_kind: str | None = None


@dataclass(frozen=True, slots=True)
class GoalStatusMapping:
    """A versioned Tool-status to Goal_Outcome mapping."""

    version: str
    by_tool: Mapping[str, Mapping[str, str | GoalOutcome]]


@dataclass(frozen=True, slots=True)
class MappedGoal:
    tool: str
    tool_status: str
    file: str
    line: int | str
    enclosing_unit: str
    check_kind: str
    position_ordinal: int | str
    goal_outcome: GoalOutcome | None
    unmapped_status: str | None
    goal_category: str = NOT_AVAILABLE

    @property
    def unmapped(self) -> bool:
        return self.goal_outcome is None


@dataclass(frozen=True, slots=True)
class GoalCounts:
    proved: int = 0
    unproved: int = 0
    error: int = 0
    timeout: int = 0

    def total(self) -> int:
        return self.proved + self.unproved + self.error + self.timeout

    def for_outcome(self, outcome: GoalOutcome) -> int:
        if outcome is GoalOutcome.PROVED:
            return self.proved
        if outcome is GoalOutcome.UNPROVED:
            return self.unproved
        if outcome is GoalOutcome.ERROR:
            return self.error
        return self.timeout


@dataclass(frozen=True, slots=True)
class GoalResults:
    goals: tuple[MappedGoal, ...]
    counts: GoalCounts
    unmapped_count: int
    total: int
    mapping_version: str
    markers: Markers

    @property
    def outcome_incomplete(self) -> bool:
        return self.markers.has(MarkerKind.OUTCOME)


class GoalCountInvariantViolation(RuntimeError):
    """Raised when goal count marginals do not equal the reported total."""


def _mapping_parts(
    goal_status_map: GoalStatusMapping | Mapping[str, object],
) -> tuple[str, Mapping[str, Mapping[str, str | GoalOutcome]]]:
    if isinstance(goal_status_map, GoalStatusMapping):
        return goal_status_map.version, goal_status_map.by_tool

    version_value = goal_status_map.get("version", "unknown")
    version = str(version_value)
    nested: dict[str, Mapping[str, str | GoalOutcome]] = {}
    direct: dict[str, str | GoalOutcome] = {}
    for key, value in goal_status_map.items():
        if key == "version":
            continue
        if isinstance(value, Mapping):
            nested[str(key)] = {
                str(status): outcome
                for status, outcome in value.items()
                if isinstance(outcome, (str, GoalOutcome))
            }
        elif isinstance(value, (str, GoalOutcome)):
            direct[str(key)] = value
    if direct:
        nested["*"] = direct
    return version, nested


def _ordinal_by_index(reported: tuple[ReportedGoal, ...]) -> dict[int, int]:
    groups: dict[tuple[str, str, str], list[int]] = {}
    for index, goal in enumerate(reported):
        if (
            goal.file is None
            or goal.line is None
            or goal.enclosing_unit is None
            or goal.check_kind is None
        ):
            continue
        key = (goal.tool, goal.enclosing_unit, goal.check_kind)
        groups.setdefault(key, []).append(index)

    ordinals: dict[int, int] = {}
    for indices in groups.values():
        indices.sort(
            key=lambda item: (
                reported[item].file or "",
                reported[item].line if reported[item].line is not None else 0,
                item,
            )
        )
        for ordinal, index in enumerate(indices, start=1):
            ordinals[index] = ordinal
    return ordinals


def map_goals(
    reported: Iterable[ReportedGoal],
    goal_status_map: GoalStatusMapping | Mapping[str, object],
) -> GoalResults:
    """Map reported statuses and derive stable goal positions and counts."""

    reported_goals = tuple(reported)
    mapping_version, by_tool = _mapping_parts(goal_status_map)
    ordinals = _ordinal_by_index(reported_goals)
    mapped: list[MappedGoal] = []
    counts = {outcome: 0 for outcome in GoalOutcome}
    unmapped_statuses: list[str] = []

    for index, goal in enumerate(reported_goals):
        tool_map = by_tool.get(goal.tool, by_tool.get("*", {}))
        raw_outcome = tool_map.get(goal.tool_status)
        outcome: GoalOutcome | None
        try:
            outcome = GoalOutcome(raw_outcome) if raw_outcome is not None else None
        except ValueError:
            outcome = None
        if outcome is None:
            unmapped_statuses.append(f"{goal.tool}:{goal.tool_status}")
        else:
            counts[outcome] += 1
        mapped.append(
            MappedGoal(
                tool=goal.tool,
                tool_status=goal.tool_status,
                file=goal.file if goal.file is not None else NOT_AVAILABLE,
                line=goal.line if goal.line is not None else NOT_AVAILABLE,
                enclosing_unit=(
                    goal.enclosing_unit if goal.enclosing_unit is not None else NOT_AVAILABLE
                ),
                check_kind=goal.check_kind if goal.check_kind is not None else NOT_AVAILABLE,
                position_ordinal=ordinals.get(index, NOT_AVAILABLE),
                goal_outcome=outcome,
                unmapped_status=goal.tool_status if outcome is None else None,
            )
        )

    goal_counts = GoalCounts(**{outcome.value: counts[outcome] for outcome in GoalOutcome})
    total = len(mapped)
    unmapped_count = len(unmapped_statuses)
    if total != goal_counts.total() + unmapped_count:
        raise GoalCountInvariantViolation("goal total does not equal outcome counts plus unmapped")
    markers = Markers()
    if unmapped_statuses:
        markers = markers.add(MarkerKind.OUTCOME, *unmapped_statuses)
    return GoalResults(tuple(mapped), goal_counts, unmapped_count, total, mapping_version, markers)


def goal_identity(goal: MappedGoal) -> tuple[str, str, str, str, int | str]:
    """Return the within-Solution Proof_Goal identity, excluding line number."""

    return (
        goal.tool,
        goal.file,
        goal.enclosing_unit,
        goal.check_kind,
        goal.position_ordinal,
    )
