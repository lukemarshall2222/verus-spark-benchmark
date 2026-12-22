"""Version-independent values parsed from archived verifier output."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from harness.metrics.categories import VerusFunctionResult
from harness.metrics.coverage import AnalyzedUnits
from harness.metrics.goals import ReportedGoal


@dataclass(frozen=True, slots=True)
class GoalStatistics:
    """Tool-reported proof statistics attached to one parsed goal."""

    prover: str | None = None
    steps: int | None = None
    time_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ParsedToolOutput:
    """Common parser result consumed by the Metric_Collector.

    The parsers retain Tool statuses verbatim. Versioned configuration maps
    them to protocol Goal_Outcomes later, so an unfamiliar status is evidence,
    not a parser error.
    """

    tool: str
    goals: tuple[ReportedGoal, ...]
    goal_statistics: tuple[GoalStatistics, ...]
    analyzed_units: AnalyzedUnits
    summary_totals: Mapping[str, int] = field(default_factory=dict)
    function_results: tuple[VerusFunctionResult, ...] = ()
    tool_reported_solver_ms: Mapping[str, int] = field(default_factory=dict)
    per_function_smt_ms: Mapping[str, int] = field(default_factory=dict)
    effective_command: tuple[str, ...] = ()
    summary_cross_check: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        if len(self.goals) != len(self.goal_statistics):
            raise ValueError("each parsed goal must have exactly one statistics entry")
