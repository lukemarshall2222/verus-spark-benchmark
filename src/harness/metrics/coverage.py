"""Analysis-coverage checks for executable SPARK and Verus units."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from harness.metrics.escape import EscapeOccurrence
from harness.metrics.markers import MarkerKind, Markers
from harness.spec.elements import SourceSpan


@dataclass(frozen=True, slots=True)
class CoverageRun:
    tool: str
    termination_cause: str
    goal_results_state: str


@dataclass(frozen=True, slots=True)
class ExecutableUnit:
    """One parser-listed executable body checked by Requirement 15.7."""

    name: str
    file: str
    first_line: int
    last_line: int
    compilation_unit: str

    def __post_init__(self) -> None:
        if self.first_line < 1 or self.last_line < self.first_line:
            raise ValueError("executable unit lines must be positive and ordered")


class CompilationUnitStatus(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE_BECAUSE_OF_ERRORS = "incomplete_because_of_errors"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class AnalyzedUnits:
    """Tool-reported analyzed identities and SPARK compilation-unit states."""

    analyzed: frozenset[str]
    compilation_status: Mapping[str, CompilationUnitStatus | str]
    ambiguous: frozenset[str] = frozenset()


class CoverageResultKind(StrEnum):
    PERFORMED = "performed"
    NOT_PERFORMED = "not_performed"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class CoverageResult:
    result: CoverageResultKind
    occurrences: tuple[EscapeOccurrence, ...]
    unknown_units: tuple[ExecutableUnit, ...]
    cause: str | None
    markers: Markers = field(default_factory=Markers)


def _inside_escape(unit: ExecutableUnit, spans: Sequence[SourceSpan | EscapeOccurrence]) -> bool:
    for span in spans:
        first = span.span_first_line if isinstance(span, EscapeOccurrence) else span.first_line
        last = span.span_last_line if isinstance(span, EscapeOccurrence) else span.last_line
        if (
            span.file == unit.file
            and first is not None
            and last is not None
            and first <= unit.first_line
            and unit.last_line <= last
        ):
            return True
    return False


def _analyzed_parts(
    analyzed: AnalyzedUnits | Mapping[str, bool | None],
) -> tuple[frozenset[str], Mapping[str, CompilationUnitStatus | str], frozenset[str]]:
    if isinstance(analyzed, AnalyzedUnits):
        return analyzed.analyzed, analyzed.compilation_status, analyzed.ambiguous
    covered = frozenset(name for name, status in analyzed.items() if status is True)
    ambiguous = frozenset(name for name, status in analyzed.items() if status is None)
    return covered, {}, ambiguous


def coverage_check(
    run: CoverageRun,
    units: Sequence[ExecutableUnit],
    analyzed: AnalyzedUnits | Mapping[str, bool | None],
    escape_spans: Sequence[SourceSpan | EscapeOccurrence],
) -> CoverageResult:
    """Find executable units absent from completed Tool analysis results."""

    if run.termination_cause != "completed" or run.goal_results_state != "has_results":
        return CoverageResult(
            CoverageResultKind.NOT_PERFORMED,
            (),
            (),
            run.termination_cause,
        )

    analyzed_names, compilation_status, ambiguous_names = _analyzed_parts(analyzed)
    occurrences: list[EscapeOccurrence] = []
    unknown: list[ExecutableUnit] = []
    kind = "unanalyzed unit" if run.tool.casefold() == "spark" else "code outside verus!"

    for unit in units:
        if _inside_escape(unit, escape_spans):
            continue
        raw_status = compilation_status.get(unit.compilation_unit, CompilationUnitStatus.COMPLETE)
        try:
            status = CompilationUnitStatus(raw_status)
        except ValueError:
            status = CompilationUnitStatus.UNKNOWN
        if unit.name in ambiguous_names or status is CompilationUnitStatus.UNKNOWN:
            unknown.append(unit)
            continue
        covered = (
            False
            if status is CompilationUnitStatus.INCOMPLETE_BECAUSE_OF_ERRORS
            else unit.name in analyzed_names
        )
        if not covered:
            occurrences.append(
                EscapeOccurrence(
                    kind,
                    unit.file,
                    unit.first_line,
                    unit.name,
                    unit.first_line,
                    unit.last_line,
                )
            )

    occurrences.sort(key=lambda occurrence: (occurrence.file, occurrence.line, occurrence.kind))
    unknown.sort(key=lambda unit: (unit.file, unit.first_line, unit.name))
    if unknown:
        details = tuple(f"{unit.file}:{unit.first_line}:{unit.name}" for unit in unknown)
        return CoverageResult(
            CoverageResultKind.INCOMPLETE,
            tuple(occurrences),
            tuple(unknown),
            None,
            Markers().add(MarkerKind.ESCAPE_HATCH, *details),
        )
    return CoverageResult(CoverageResultKind.PERFORMED, tuple(occurrences), (), None)
