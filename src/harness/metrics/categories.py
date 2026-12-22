"""Per-goal Tool category assignment and marginal checks."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from harness.canonical import NOT_AVAILABLE
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.markers import MarkerKind, Markers


@dataclass(frozen=True, slots=True)
class VerusFunctionResult:
    name: str
    verified_count: int
    error_count: int


@dataclass(frozen=True, slots=True)
class CategoryConfig:
    version: str
    tool: str
    categories: tuple[str, ...]
    goal_results_state: str = "has_results"
    data_and_flow_dependencies: str = "separate"
    verus_function_results: tuple[VerusFunctionResult, ...] = ()


CategoryCounts = dict[str, dict[str, int]]


@dataclass(frozen=True, slots=True)
class CategorizationResult:
    goals: tuple[MappedGoal, ...]
    counts: CategoryCounts | str
    configuration_version: str
    unrecognized_labels: tuple[str, ...]
    markers: Markers
    verus_function_results: tuple[VerusFunctionResult, ...] = ()

    @property
    def outcome_incomplete(self) -> bool:
        return self.markers.has(MarkerKind.OUTCOME)


class CategoryMarginalViolation(RuntimeError):
    """Raised when category marginals differ from per-outcome goal counts."""


class CategoryCrossCheckError(RuntimeError):
    """Raised when per-goal category totals disagree with a Tool summary."""


def _configured_categories(config: CategoryConfig) -> tuple[str, ...]:
    categories = list(config.categories)
    if config.data_and_flow_dependencies == "combined":
        categories = [
            category
            for category in categories
            if category not in {"data_dependencies", "flow_dependencies"}
        ]
        if "data_and_flow_dependencies" not in categories:
            categories.insert(0, "data_and_flow_dependencies")
    elif config.data_and_flow_dependencies != "separate":
        raise ValueError("data_and_flow_dependencies must be 'separate' or 'combined'")
    return tuple(categories)


def categorize(
    goals: Iterable[MappedGoal],
    check_kind_map: Mapping[str, str],
    category_config: CategoryConfig,
) -> CategorizationResult:
    """Assign each goal from its own check kind and zero-fill marginals."""

    input_goals = tuple(goals)
    if category_config.goal_results_state == "no_results":
        return CategorizationResult(
            input_goals,
            NOT_AVAILABLE,
            category_config.version,
            (),
            Markers(),
            category_config.verus_function_results,
        )

    categories = _configured_categories(category_config)
    all_categories = (*categories, NOT_AVAILABLE)
    counts: CategoryCounts = {
        category: {outcome.value: 0 for outcome in GoalOutcome} for category in all_categories
    }
    categorized: list[MappedGoal] = []
    unrecognized: list[str] = []

    for goal in input_goals:
        category: str
        if goal.check_kind == NOT_AVAILABLE:
            category = NOT_AVAILABLE
        else:
            category = check_kind_map.get(goal.check_kind, NOT_AVAILABLE)
            if category_config.data_and_flow_dependencies == "combined" and category in {
                "data_dependencies",
                "flow_dependencies",
            }:
                category = "data_and_flow_dependencies"
            if category == NOT_AVAILABLE or category not in categories:
                unrecognized.append(goal.check_kind)
                category = NOT_AVAILABLE
        categorized_goal = replace(goal, goal_category=category)
        categorized.append(categorized_goal)
        if categorized_goal.goal_outcome is not None:
            counts[category][categorized_goal.goal_outcome.value] += 1

    for outcome in GoalOutcome:
        expected = sum(
            goal.goal_outcome == outcome for goal in categorized if goal.goal_outcome is not None
        )
        actual = sum(per_outcome[outcome.value] for per_outcome in counts.values())
        if actual != expected:
            raise CategoryMarginalViolation(
                f"{outcome.value} category marginal {actual} differs from goal count {expected}"
            )

    unique_labels = tuple(dict.fromkeys(unrecognized))
    markers = Markers()
    if unique_labels:
        markers = markers.add(MarkerKind.OUTCOME, *unique_labels)
    return CategorizationResult(
        tuple(categorized),
        counts,
        category_config.version,
        unique_labels,
        markers,
        category_config.verus_function_results,
    )


def cross_check(summary_totals: Mapping[str, int], counts: CategoryCounts | str) -> None:
    """Check GNATprove summary category totals against per-goal totals."""

    if counts == NOT_AVAILABLE:
        raise CategoryCrossCheckError("category counts are not available")
    if not isinstance(counts, dict):  # pragma: no cover - narrowed above
        raise CategoryCrossCheckError("invalid category counts")
    mismatches: list[str] = []
    for category, summary_total in summary_totals.items():
        per_outcome = counts.get(category)
        actual = sum(per_outcome.values()) if per_outcome is not None else 0
        if actual != summary_total:
            mismatches.append(f"{category}: summary={summary_total}, per-goal={actual}")
    if mismatches:
        raise CategoryCrossCheckError("; ".join(mismatches))
