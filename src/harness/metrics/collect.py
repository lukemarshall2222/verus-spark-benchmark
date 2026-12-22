"""Top-level pure Metric_Collector orchestration over archived inputs."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from enum import Enum
from typing import Any, Protocol, cast

from harness.canonical import NOT_AVAILABLE, CanonicalValue, decode, encode
from harness.config.model import Config
from harness.metrics.callgraph import CallGraph
from harness.metrics.categories import (
    CategorizationResult,
    CategoryConfig,
    CategoryCrossCheckError,
    categorize,
    cross_check,
)
from harness.metrics.coverage import (
    AnalyzedUnits,
    CoverageResult,
    CoverageRun,
    ExecutableUnit,
    coverage_check,
)
from harness.metrics.entry_points import EntryPointResults, EntryPointRun, entry_point_results
from harness.metrics.environment import (
    EnvironmentCapture,
    EnvironmentRun,
    ObservedEnvironment,
    environment_fields,
)
from harness.metrics.escape import (
    EscapeInventory,
    InSourceLimitInventory,
    ItemSpan,
    ScannedToken,
    scan_escape_hatches,
    scan_in_source_limits,
)
from harness.metrics.goals import GoalResults, GoalStatusMapping, map_goals
from harness.metrics.lines import ConstructSpan, LineCountsResult, classify_lines
from harness.metrics.markers import MarkerKind, Markers
from harness.metrics.outcome import (
    RunOutcomeInput,
    TaskOutcomeResult,
    WithinToolUnitCounts,
    task_outcome,
    within_tool_units,
)
from harness.metrics.test_vectors import (
    RequiredStressTest,
    RequiredTestVector,
    TestOutcomeResults,
    derive_outcomes,
)
from harness.metrics.times import RawTimingFile, Times, derive_times
from harness.metrics.track4 import Track4Metrics, track4_metrics
from harness.spec.elements import SourceSpan
from harness.toolout.gnatprove import parse_gnatprove
from harness.toolout.model import ParsedToolOutput
from harness.toolout.verus import parse_verus
from harness.version import harness_version


class MetricHelpers(Protocol):
    """Optional parser-helper facade used when prepared source data is absent."""

    def prepare(self, tool: str, files: Mapping[str, bytes]) -> PreparedSolution: ...


@dataclass(frozen=True, slots=True)
class PreparedSolution:
    """Parser/formatter products derived from one archived Solution_Version."""

    formatted_files: Mapping[str, bytes]
    starting_files: Mapping[str, bytes] = field(default_factory=dict)
    construct_spans: tuple[ConstructSpan, ...] = ()
    token_streams: Mapping[str, tuple[ScannedToken, ...] | None] = field(default_factory=dict)
    item_spans: tuple[ItemSpan, ...] = ()
    executable_units: tuple[ExecutableUnit, ...] = ()
    call_graph: CallGraph | None = None
    call_graph_error: str | None = None


@dataclass(frozen=True, slots=True)
class SolutionInputs:
    """Archived source and Corpus declarations needed for metric derivation."""

    source_files: Mapping[str, bytes]
    prepared: PreparedSolution | None = None
    entry_points: tuple[str, ...] = ()
    required_vectors: tuple[RequiredTestVector | Mapping[str, object], ...] = ()
    stress_tests: tuple[RequiredStressTest | Mapping[str, object], ...] = ()
    in_source_limit_caps: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CollectionRun:
    tool: str
    run_kind: str
    termination_cause: str
    goal_results_state: str
    condition: str = "primary"
    track: int | None = None
    solver_set: tuple[str, ...] = ()
    unverified_baseline: bool = False
    partially_expressible: bool = False
    both_tools_expressible: bool = True
    observed_environment: ObservedEnvironment | None = None


@dataclass(frozen=True, slots=True)
class Metrics:
    parsed_output: ParsedToolOutput | None
    goal_results: GoalResults
    categorization: CategorizationResult
    task_outcome: TaskOutcomeResult
    within_tool_units: WithinToolUnitCounts
    times: Times
    line_counts: LineCountsResult
    escape_hatches: EscapeInventory
    in_source_limits: InSourceLimitInventory
    coverage: CoverageResult
    entry_points: EntryPointResults
    test_vectors: TestOutcomeResults | None
    track4: Track4Metrics | None
    environment: EnvironmentCapture | None
    markers: Markers
    metric_collector_version: str

    def to_mapping(self) -> dict[str, CanonicalValue]:
        """Return the canonical persisted metric payload."""

        value = _plain(self)
        normalized = decode(encode(value))
        if not isinstance(normalized, dict):  # pragma: no cover - dataclass invariant
            raise TypeError("Metrics did not encode as an object")
        return normalized


@dataclass(frozen=True, slots=True)
class CollectionInput:
    artifacts: Mapping[str, bytes | Sequence[bytes]]
    solution: SolutionInputs
    cfg: Config | Mapping[str, object]
    helpers: MetricHelpers | None
    run: CollectionRun
    collector_version: str | None = None


def _plain(value: object) -> CanonicalValue:
    if isinstance(value, Enum):
        return str(value.value)
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _plain(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {
            str(key.value if isinstance(key, Enum) else key): _plain(item)
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (bool, int, str)):
        return cast(CanonicalValue, value)
    raise TypeError(f"metric value is not canonical: {type(value).__name__}")


def _raw(cfg: Config | Mapping[str, object]) -> Mapping[str, Any]:
    if isinstance(cfg, Config):
        return cfg.raw
    raw = cfg.get("raw")
    return raw if isinstance(raw, Mapping) else cfg


def _confirmations(cfg: Config | Mapping[str, object]) -> Mapping[str, object]:
    if isinstance(cfg, Config):
        return cfg.confirmations
    raw = cfg.get("confirmations", {})
    return raw if isinstance(raw, Mapping) else {}


def _confirmation(cfg: Config | Mapping[str, object], item: str) -> object:
    return _confirmations(cfg).get(item, {})


def _artifact(
    artifacts: Mapping[str, bytes | Sequence[bytes]], *names: str
) -> bytes | Sequence[bytes] | None:
    for name in names:
        if name in artifacts:
            return artifacts[name]
    return None


def _one_bytes(value: bytes | Sequence[bytes] | None) -> bytes | None:
    if isinstance(value, bytes):
        return value
    if isinstance(value, Sequence) and value:
        first = value[0]
        return first if isinstance(first, bytes) else None
    return None


def _parse_tool_output(
    artifacts: Mapping[str, bytes | Sequence[bytes]],
    cfg: Config | Mapping[str, object],
    tool: str,
) -> ParsedToolOutput | None:
    if tool == "spark":
        normalized: dict[str, bytes | Sequence[bytes]] = dict(artifacts)
        sarif = _artifact(artifacts, "sarif", "gnatprove.sarif", "structured_output")
        if sarif is not None:
            normalized["sarif"] = sarif
        spark_files = _artifact(artifacts, "spark_files", ".spark")
        if spark_files is not None:
            normalized["spark_files"] = spark_files
        return parse_gnatprove(normalized, _confirmation(cfg, "A"), _confirmation(cfg, "M"))
    if tool == "verus":
        structured = _one_bytes(_artifact(artifacts, "structured_output", "verus.json"))
        stdout = _one_bytes(_artifact(artifacts, "stdout")) or b""
        if structured is None:
            return None
        return parse_verus(
            structured,
            stdout,
            _confirmation(cfg, "E"),
            _confirmation(cfg, "H"),
        )
    return None


def _empty_timing(run: CollectionRun, cfg: Config | Mapping[str, object]) -> RawTimingFile:
    if isinstance(cfg, Config):
        cores = cfg.verification_core_count
    else:
        raw_cores = cfg.get("verification_core_count", 1)
        if isinstance(raw_cores, bool) or not isinstance(raw_cores, int):
            raise ValueError("verification_core_count must be an integer")
        cores = raw_cores
    return RawTimingFile(run.tool, None, None, None, None, None, cores, run.termination_cause)


def _timing(
    artifacts: Mapping[str, bytes | Sequence[bytes]],
    run: CollectionRun,
    cfg: Config | Mapping[str, object],
    parsed: ParsedToolOutput | None,
) -> Times:
    raw_timing = _one_bytes(_artifact(artifacts, "raw_timing", "timing"))
    timing_input: RawTimingFile | Mapping[str, object] | bytes
    if raw_timing is None:
        timing_input = _empty_timing(run, cfg)
    elif parsed is not None and parsed.tool_reported_solver_ms:
        decoded = json.loads(raw_timing)
        if not isinstance(decoded, dict):
            raise ValueError("raw timing artifact must contain an object")
        decoded.setdefault("tool_reported_solver_ms", dict(parsed.tool_reported_solver_ms))
        timing_input = decoded
    else:
        timing_input = raw_timing
    return derive_times(timing_input, run.run_kind, _confirmations(cfg))


def _prepared(
    solution: SolutionInputs, helpers: MetricHelpers | None, tool: str
) -> PreparedSolution:
    if solution.prepared is not None:
        return solution.prepared
    if helpers is not None:
        return helpers.prepare(tool, solution.source_files)
    return PreparedSolution(formatted_files=solution.source_files)


def _construct_rules(raw: Mapping[str, Any], tool: str) -> Mapping[str, object] | None:
    section = raw.get("line_classification", {})
    if not isinstance(section, Mapping):
        return None
    tool_rules = section.get(tool)
    if not isinstance(tool_rules, Mapping):
        return None
    merged = dict(tool_rules)
    merged.setdefault("version", str(section.get("version", "unknown")))
    return merged


def _escape_list(raw: Mapping[str, Any], tool: str) -> Mapping[str, object] | None:
    section = raw.get("escape_hatches", {})
    if not isinstance(section, Mapping):
        return None
    kinds = section.get(tool)
    if not isinstance(kinds, Sequence) or isinstance(kinds, (str, bytes)):
        return None
    return {
        "version": str(section.get("version", "unknown")),
        "kinds": [item.get("kind") if isinstance(item, Mapping) else item for item in kinds],
    }


def _limit_list(raw: Mapping[str, Any], tool: str) -> Mapping[str, object] | None:
    section = raw.get("in_source_limits", {})
    if not isinstance(section, Mapping):
        return None
    kinds = section.get(tool)
    if not isinstance(kinds, Sequence) or isinstance(kinds, (str, bytes)):
        return None
    return {"version": str(section.get("version", "unknown")), "kinds": list(kinds)}


def _goal_configuration(
    raw: Mapping[str, Any], tool: str, goal_state: str, parsed: ParsedToolOutput | None
) -> tuple[GoalStatusMapping, Mapping[str, str], CategoryConfig]:
    statuses = raw.get("goal_status_maps", {})
    status_mapping = statuses if isinstance(statuses, Mapping) else {}
    category_root = raw.get("goal_categories", {})
    category_mapping = category_root if isinstance(category_root, Mapping) else {}
    tool_categories = category_mapping.get(tool, {})
    tool_categories = tool_categories if isinstance(tool_categories, Mapping) else {}
    categories_raw = tool_categories.get("categories", ())
    categories = (
        tuple(str(item) for item in categories_raw)
        if isinstance(categories_raw, Sequence) and not isinstance(categories_raw, (str, bytes))
        else ()
    )
    check_map_raw = tool_categories.get("check_kind_map", {})
    check_map = (
        {str(key): str(value) for key, value in check_map_raw.items()}
        if isinstance(check_map_raw, Mapping)
        else {}
    )
    f_values = getattr(_confirmation_from_mapping(raw, "F"), "values", {})
    flow_mode = (
        "combined"
        if isinstance(f_values, Mapping) and f_values.get("separate_categories") is False
        else "separate"
    )
    function_results = parsed.function_results if parsed is not None else ()
    return (
        GoalStatusMapping(
            str(status_mapping.get("version", "unknown")),
            {tool: cast(Mapping[str, str], status_mapping.get(tool, {}))},
        ),
        check_map,
        CategoryConfig(
            str(category_mapping.get("version", "unknown")),
            tool,
            categories,
            goal_state,
            flow_mode,
            function_results,
        ),
    )


def _confirmation_from_mapping(raw: Mapping[str, Any], item: str) -> object:
    confirmations = raw.get("confirmations", {})
    return confirmations.get(item, {}) if isinstance(confirmations, Mapping) else {}


def _merge_markers(*markers: Markers) -> Markers:
    result = Markers()
    for marker in markers:
        for kind in MarkerKind:
            if marker.has(kind):
                result = result.add(kind, *marker.details(kind))
    return result


def _with_coverage(inventory: EscapeInventory, coverage: CoverageResult) -> EscapeInventory:
    occurrences = tuple(
        sorted(
            (*inventory.occurrences, *coverage.occurrences),
            key=lambda item: (item.file, item.line, item.kind),
        )
    )
    counts = dict(inventory.counts)
    for occurrence in coverage.occurrences:
        counts[occurrence.kind] = counts.get(occurrence.kind, 0) + 1
    return replace(
        inventory,
        occurrences=occurrences,
        counts=counts,
        markers=_merge_markers(inventory.markers, coverage.markers),
    )


def collect_metrics(
    archived_artifacts: Mapping[str, bytes | Sequence[bytes]],
    solution: SolutionInputs,
    cfg: Config | Mapping[str, object],
    helpers: MetricHelpers | None,
    *,
    run: CollectionRun,
    collector_version: str | None = None,
) -> Metrics:
    """Derive all Task-17 metrics from archived evidence only.

    This function has no Tool, Solver, process, network, or working-tree access.
    A Track 7 run that is not expressible in both Tools is rejected because its
    Track-1 metrics are outside the protocol scope.
    """

    if run.track == 7 and not run.both_tools_expressible:
        raise ValueError("Track 7 Track-1 metrics require expressibility in both Tools")
    if run.tool not in {"spark", "verus"}:
        raise ValueError(f"unsupported verifier Tool {run.tool!r}")

    raw = _raw(cfg)
    parsed = _parse_tool_output(archived_artifacts, cfg, run.tool)
    reported = parsed.goals if parsed is not None else ()
    mapping, check_map, category_config = _goal_configuration(
        raw, run.tool, run.goal_results_state, parsed
    )
    goals = map_goals(reported, mapping)
    categorized = categorize(goals.goals, check_map, category_config)
    category_markers = categorized.markers
    if parsed is not None and parsed.summary_totals and categorized.counts != NOT_AVAILABLE:
        try:
            cross_check(parsed.summary_totals, categorized.counts)
        except CategoryCrossCheckError as error:
            category_markers = category_markers.add(
                MarkerKind.OUTCOME, f"summary-cross-check:{error}"
            )
            categorized = replace(categorized, markers=category_markers)

    combined_goal_markers = _merge_markers(goals.markers, categorized.markers)
    outcome = task_outcome(
        RunOutcomeInput(
            combined_goal_markers.has(MarkerKind.OUTCOME),
            run.goal_results_state,
            run.termination_cause,
            categorized.goals,
        )
    )
    confirmations = dict(_confirmations(cfg))
    if run.tool == "verus" and parsed is not None:
        e_value = confirmations.get("E", {})
        e_values = dict(_values_for_confirmation(e_value))
        e_values["function_results"] = [
            {
                "name": item.name,
                "verified_count": item.verified_count,
                "error_count": item.error_count,
            }
            for item in parsed.function_results
        ]
        if isinstance(e_value, Mapping) and "values" in e_value:
            confirmations["E"] = {**e_value, "values": e_values}
        else:
            e_values.setdefault("function_details", bool(parsed.function_results))
            confirmations["E"] = e_values
    unit_counts = within_tool_units(categorized.goals, run.tool, confirmations)
    times = _timing(archived_artifacts, run, cfg, parsed)

    prepared = _prepared(solution, helpers, run.tool)
    escape_inventory = scan_escape_hatches(
        prepared.token_streams,
        prepared.item_spans,
        _escape_list(raw, run.tool),
    )
    limit_inventory = scan_in_source_limits(
        prepared.token_streams,
        _limit_list(raw, run.tool),
        solution.in_source_limit_caps,
    )
    escape_spans = tuple(
        SourceSpan(item.file, item.span_first_line, item.span_last_line)
        for item in escape_inventory.occurrences
        if item.span_first_line is not None and item.span_last_line is not None
    )
    line_counts = classify_lines(
        prepared.formatted_files,
        prepared.construct_spans,
        escape_spans,
        _construct_rules(raw, run.tool),
        starting_files=prepared.starting_files,
    )
    analyzed = parsed.analyzed_units if parsed is not None else AnalyzedUnits(frozenset(), {})
    coverage = coverage_check(
        CoverageRun(run.tool, run.termination_cause, run.goal_results_state),
        prepared.executable_units,
        analyzed,
        escape_inventory.occurrences,
    )
    escape_inventory = _with_coverage(escape_inventory, coverage)
    entry_results = entry_point_results(
        EntryPointRun(run.tool, run.termination_cause, run.goal_results_state),
        categorized.goals,
        prepared.call_graph,
        solution.entry_points,
        {"call_graph_extraction_version": str(_call_graph_version(raw))},
        extraction_error=prepared.call_graph_error,
    )

    test_results: TestOutcomeResults | None = None
    test_artifact = _one_bytes(_artifact(archived_artifacts, "test_vector_output"))
    if test_artifact is not None or solution.required_vectors or solution.stress_tests:
        output_value: object = {}
        if test_artifact is not None:
            output_value = json.loads(test_artifact)
        if not isinstance(output_value, Mapping):
            raise ValueError("test_vector_output must contain an object")
        test_results = derive_outcomes(
            output_value, solution.required_vectors, solution.stress_tests
        )

    track4_result: Track4Metrics | None = None
    if run.track == 4:
        track_cfg = dict(raw)
        track_cfg["tool"] = run.tool
        track_cfg["within_tool_units"] = {
            "reported": unit_counts.reported,
            "fully_proved": unit_counts.fully_proved,
        }
        track4_result = track4_metrics(line_counts, categorized.goals, track_cfg, confirmations)

    environment: EnvironmentCapture | None = None
    if run.observed_environment is not None:
        environment = environment_fields(
            run.observed_environment,
            EnvironmentRun(
                run.tool, run.run_kind, run.condition, run.solver_set, run.unverified_baseline
            ),
        )

    all_markers = _merge_markers(
        combined_goal_markers,
        times.markers,
        line_counts.markers,
        escape_inventory.markers,
        limit_inventory.markers,
        coverage.markers,
        environment.markers if environment is not None else Markers(),
    )
    version = collector_version or harness_version()
    return Metrics(
        parsed,
        replace(goals, markers=combined_goal_markers),
        categorized,
        outcome,
        unit_counts,
        times,
        line_counts,
        escape_inventory,
        limit_inventory,
        coverage,
        entry_results,
        test_results,
        track4_result,
        environment,
        all_markers,
        version,
    )


def _values_for_confirmation(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        nested = value.get("values", value)
        return nested if isinstance(nested, Mapping) else {}
    nested = getattr(value, "values", {})
    return nested if isinstance(nested, Mapping) else {}


def _call_graph_version(raw: Mapping[str, Any]) -> str:
    section = raw.get("call_graph", {})
    return (
        str(section.get("extraction_version", "unknown"))
        if isinstance(section, Mapping)
        else "unknown"
    )
