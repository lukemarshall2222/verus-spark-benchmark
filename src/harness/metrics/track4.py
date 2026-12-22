"""Track 4 annotation density and runtime-check coverage metrics."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

from harness.canonical import NOT_AVAILABLE, decimal_str
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.lines import LineCategory, LineCounts, LineCountsNotAvailable


@dataclass(frozen=True, slots=True)
class FullyProvedFunctionFallback:
    reported_functions: int | str
    fully_proved_functions: int | str


@dataclass(frozen=True, slots=True)
class RuntimeCheckMetrics:
    total: int | str
    proved: int | str
    partial: bool
    unidentified: int
    fully_proved_function_fallback: FullyProvedFunctionFallback | None = None


@dataclass(frozen=True, slots=True)
class GoalCategoryMetrics:
    total: int | str
    proved: int | str


@dataclass(frozen=True, slots=True)
class Track4Metrics:
    annotation_lines_per_kloc: str
    per_category_per_kloc: Mapping[str, str]
    annotation_line_config_version: str
    runtime_checks: RuntimeCheckMetrics
    initialization: GoalCategoryMetrics


def _raw_config(cfg: object) -> Mapping[str, Any]:
    if isinstance(cfg, Mapping):
        return cfg
    raw = getattr(cfg, "raw", {})
    return raw if isinstance(raw, Mapping) else {}


def _decimal_precision(cfg: object, raw: Mapping[str, Any]) -> int:
    value = getattr(cfg, "decimal_precision", raw.get("decimal_precision", 6))
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("decimal_precision must be a non-negative integer")
    return value


def _annotation_config(raw: Mapping[str, Any]) -> tuple[str, tuple[LineCategory, ...]]:
    value = raw.get("annotation_lines", {})
    if not isinstance(value, Mapping):
        raise ValueError("annotation_lines configuration is missing")
    version = str(value.get("version", "unknown"))
    categories = value.get(
        "categories",
        (
            LineCategory.SPECIFICATION.value,
            LineCategory.FLOW_CONTRACT.value,
            LineCategory.PROOF_ANNOTATION.value,
            LineCategory.TRUSTED_ESCAPE_HATCH.value,
        ),
    )
    if not isinstance(categories, Sequence) or isinstance(categories, (str, bytes)):
        raise ValueError("annotation-line categories must be a sequence")
    try:
        parsed = tuple(LineCategory(str(category)) for category in categories)
    except ValueError as error:
        raise ValueError("annotation-line configuration names an unknown category") from error
    if len(set(parsed)) != len(parsed):
        raise ValueError("annotation-line categories must be unique")
    if LineCategory.EXECUTABLE in parsed:
        raise ValueError("executable code cannot be an annotation-line category")
    return version, parsed


def _line_count(line_counts: LineCounts, category: LineCategory) -> int:
    counts = cast(Mapping[object, int], line_counts.by_category)
    value = counts.get(category)
    if value is None:
        # Supporting plain-string maps keeps re-derivation compatible with
        # canonical JSON decoded from an archived Run_Record.
        value = counts.get(category.value)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"line count for {category.value!r} is missing or invalid")
    return value


def _density(numerator: int, executable: int, precision: int) -> str:
    return decimal_str(Decimal(numerator) * Decimal(1000) / Decimal(executable), precision)


def _confirmation_values(
    confirmations: Mapping[str, object], item: str
) -> tuple[bool, Mapping[str, object]]:
    confirmation = confirmations.get(item)
    if confirmation is None:
        return False, {}
    if isinstance(confirmation, Mapping):
        values = confirmation.get("values", confirmation)
        status = confirmation.get("status", "confirmed")
        return status == "confirmed", values if isinstance(values, Mapping) else {}
    values = getattr(confirmation, "values", {})
    return getattr(confirmation, "status", "unconfirmed") == "confirmed", (
        values if isinstance(values, Mapping) else {}
    )


def _is_user_assertion(goal: MappedGoal) -> bool:
    check_kind = str(goal.check_kind).lower().replace("-", "_").replace(" ", "_")
    category = str(goal.goal_category).lower().replace("-", "_").replace(" ", "_")
    return check_kind in {"assert", "assertion", "user_assertion"} or category in {
        "assertion",
        "assertions",
        "user_assertion",
    }


def _runtime_rule(raw: Mapping[str, Any], tool: str) -> Mapping[str, object]:
    rules = raw.get("runtime_check_goals", {})
    if not isinstance(rules, Mapping):
        return {}
    value = rules.get(tool, {})
    return value if isinstance(value, Mapping) else {}


def _runtime_counts(
    goals: tuple[MappedGoal, ...], rule: Mapping[str, object]
) -> RuntimeCheckMetrics:
    category = str(rule.get("category", "runtime_checks"))
    raw_kinds = rule.get("check_kinds", ())
    kinds = (
        frozenset(str(item) for item in raw_kinds)
        if isinstance(raw_kinds, Sequence) and not isinstance(raw_kinds, (str, bytes))
        else frozenset()
    )
    total = 0
    proved = 0
    unidentified = 0
    for goal in goals:
        if _is_user_assertion(goal):
            continue
        if goal.goal_category == NOT_AVAILABLE and goal.check_kind == NOT_AVAILABLE:
            unidentified += 1
            continue
        is_runtime = goal.goal_category == category or goal.check_kind in kinds
        if is_runtime:
            total += 1
            if goal.goal_outcome is GoalOutcome.PROVED:
                proved += 1
    return RuntimeCheckMetrics(total, proved, unidentified > 0, unidentified)


def _initialization_counts(goals: tuple[MappedGoal, ...]) -> GoalCategoryMetrics:
    selected = tuple(goal for goal in goals if goal.goal_category == "initialization")
    return GoalCategoryMetrics(
        len(selected), sum(goal.goal_outcome is GoalOutcome.PROVED for goal in selected)
    )


def _verus_fallback(
    raw: Mapping[str, Any], confirmations: Mapping[str, object]
) -> FullyProvedFunctionFallback:
    direct = raw.get("within_tool_units", {})
    if isinstance(direct, Mapping):
        reported = direct.get("reported", direct.get("reported_functions"))
        proved = direct.get("fully_proved", direct.get("fully_proved_functions"))
        if isinstance(reported, int) and isinstance(proved, int):
            return FullyProvedFunctionFallback(reported, proved)

    _confirmed, values = _confirmation_values(confirmations, "E")
    function_results = values.get("function_results")
    if isinstance(function_results, Sequence) and not isinstance(function_results, (str, bytes)):
        reported_count = 0
        proved_count = 0
        for item in function_results:
            if isinstance(item, Mapping):
                errors = item.get("error_count")
                if isinstance(errors, int):
                    reported_count += 1
                    proved_count += errors == 0
        return FullyProvedFunctionFallback(reported_count, proved_count)
    return FullyProvedFunctionFallback(NOT_AVAILABLE, NOT_AVAILABLE)


def track4_metrics(
    line_counts: LineCounts | LineCountsNotAvailable,
    goals: Iterable[MappedGoal] | None,
    cfg: object,
    confirmations: Mapping[str, object],
) -> Track4Metrics:
    """Derive all Track 4 metrics from line counts, goals, and pinned rules."""

    raw = _raw_config(cfg)
    precision = _decimal_precision(cfg, raw)
    annotation_version, annotation_categories = _annotation_config(raw)

    annotation_total: str
    per_category: dict[str, str]
    if isinstance(line_counts, LineCountsNotAvailable):
        annotation_total = NOT_AVAILABLE
        per_category = {category.value: NOT_AVAILABLE for category in annotation_categories}
    else:
        executable = _line_count(line_counts, LineCategory.EXECUTABLE)
        if executable == 0:
            annotation_total = NOT_AVAILABLE
            per_category = {category.value: NOT_AVAILABLE for category in annotation_categories}
        else:
            per_category = {
                category.value: _density(_line_count(line_counts, category), executable, precision)
                for category in annotation_categories
            }
            annotation_total = _density(
                sum(_line_count(line_counts, category) for category in annotation_categories),
                executable,
                precision,
            )

    goal_tuple = tuple(goals) if goals is not None else None
    tool = str(raw.get("tool", "")).lower()
    if not tool and goal_tuple:
        tool = goal_tuple[0].tool.lower()
    if tool not in {"spark", "verus"}:
        raise ValueError("Track 4 metrics require Tool 'spark' or 'verus'")

    if goal_tuple is None:
        runtime = RuntimeCheckMetrics(NOT_AVAILABLE, NOT_AVAILABLE, False, 0)
        initialization = GoalCategoryMetrics(NOT_AVAILABLE, NOT_AVAILABLE)
    elif tool == "spark":
        runtime = _runtime_counts(goal_tuple, _runtime_rule(raw, tool))
        initialization = _initialization_counts(goal_tuple)
    else:
        confirmed, values = _confirmation_values(confirmations, "H")
        if confirmed and values.get("per_assertion_results") is True:
            runtime = _runtime_counts(goal_tuple, _runtime_rule(raw, tool))
        else:
            runtime = RuntimeCheckMetrics(
                NOT_AVAILABLE,
                NOT_AVAILABLE,
                False,
                0,
                _verus_fallback(raw, confirmations),
            )
        initialization = GoalCategoryMetrics(NOT_AVAILABLE, NOT_AVAILABLE)

    return Track4Metrics(
        annotation_total,
        per_category,
        annotation_version,
        runtime,
        initialization,
    )
