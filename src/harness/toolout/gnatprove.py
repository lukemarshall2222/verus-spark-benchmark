"""Pure parser for archived GNATprove SARIF, ``.spark``, and text output."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping, Sequence

from harness.metrics.coverage import AnalyzedUnits, CompilationUnitStatus
from harness.metrics.goals import ReportedGoal
from harness.toolout.model import GoalStatistics, ParsedToolOutput

_TABLE_ROW = re.compile(r"^\s*\|?\s*([A-Za-z][A-Za-z /_-]*?)\s*\|\s*(\d+)\b")
_COMMAND = re.compile(r"^\s*(?:command(?: line)?|gnatprove command)\s*:\s*(.+)$", re.I)
_UNIT_STATUS = re.compile(
    r"^\s*(?:unit\s+)?(?P<unit>[A-Za-z0-9_.']+)\s*:\s*"
    r"(?P<status>complete|incomplete(?: because of errors)?|error)\s*$",
    re.I,
)
_ANALYZED = re.compile(r"^\s*(?:analyzed|proved)\s+(?:subprogram\s+)?(?P<name>\S+)\s*$", re.I)
_CATEGORY_NAMES = {
    "data dependencies": "data_dependencies",
    "flow dependencies": "flow_dependencies",
    "data and flow dependencies": "data_and_flow_dependencies",
    "initialization": "initialization",
    "run-time checks": "runtime_checks",
    "runtime checks": "runtime_checks",
    "assertions": "assertions",
    "functional contracts": "functional_contracts",
    "termination": "termination",
}


def _json(data: bytes | str, source: str) -> object:
    try:
        return json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON in {source}: {error}") from error


def _values(confirmation: object) -> Mapping[str, object]:
    if isinstance(confirmation, Mapping):
        nested = confirmation.get("values", confirmation)
        return nested if isinstance(nested, Mapping) else {}
    nested = getattr(confirmation, "values", {})
    return nested if isinstance(nested, Mapping) else {}


def _path(value: object, path: object) -> object | None:
    if not isinstance(path, str) or not path:
        return None
    current = value
    for part in path.split("."):
        if isinstance(current, Mapping):
            current = current.get(part)
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes)):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if current is None:
            return None
    return current


def _first(value: object, paths: Iterable[str]) -> object | None:
    for path in paths:
        result = _path(value, path)
        if result is not None:
            return result
    return None


def _string(value: object | None) -> str | None:
    return value if isinstance(value, str) and value else None


def _integer(value: object | None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _milliseconds(value: object | None, unit: str = "ms") -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        if isinstance(value, str) and "." in value:
            whole, fraction = value.split(".", 1)
            milliseconds = int(whole) * 1000 + int((fraction + "000")[:3])
        else:
            milliseconds = int(value)
    except ValueError:
        return None
    return milliseconds * 1000 if unit in {"s", "seconds"} else milliseconds


def _field_map(values: Mapping[str, object], source: str) -> Mapping[str, object]:
    raw = values.get(f"{source}_field_map", values.get("field_map", {}))
    return raw if isinstance(raw, Mapping) else {}


def _mapped(
    item: object, field_map: Mapping[str, object], name: str, defaults: tuple[str, ...]
) -> object | None:
    configured = field_map.get(name)
    paths: list[str] = []
    if isinstance(configured, str):
        paths.append(configured)
    elif isinstance(configured, Sequence) and not isinstance(configured, (str, bytes)):
        paths.extend(str(path) for path in configured)
    paths.extend(defaults)
    return _first(item, paths)


def _sarif_goals(
    raw: object, values: Mapping[str, object]
) -> tuple[tuple[ReportedGoal, GoalStatistics], ...]:
    if not isinstance(raw, Mapping):
        raise ValueError("GNATprove SARIF must contain an object")
    field_map = _field_map(values, "sarif")
    runs = raw.get("runs")
    if not isinstance(runs, Sequence) or isinstance(runs, (str, bytes)):
        raise ValueError("GNATprove SARIF has no runs array")
    parsed: list[tuple[ReportedGoal, GoalStatistics]] = []
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        results = run.get("results", ())
        if not isinstance(results, Sequence) or isinstance(results, (str, bytes)):
            continue
        for result in results:
            if not isinstance(result, Mapping):
                continue
            status = _string(
                _mapped(
                    result, field_map, "status", ("properties.status", "properties.result", "level")
                )
            )
            if status is None:
                status = "unknown"
            file = _string(
                _mapped(
                    result,
                    field_map,
                    "file",
                    ("locations.0.physicalLocation.artifactLocation.uri", "properties.file"),
                )
            )
            line = _integer(
                _mapped(
                    result,
                    field_map,
                    "line",
                    ("locations.0.physicalLocation.region.startLine", "properties.line"),
                )
            )
            check_kind = _string(
                _mapped(result, field_map, "check_kind", ("properties.check_kind", "ruleId"))
            )
            enclosing = _string(
                _mapped(
                    result,
                    field_map,
                    "enclosing_unit",
                    ("properties.enclosing_unit", "properties.subprogram", "properties.entity"),
                )
            )
            prover = _string(
                _mapped(result, field_map, "prover", ("properties.prover", "properties.how_proved"))
            )
            steps = _integer(_mapped(result, field_map, "steps", ("properties.steps",)))
            time_value = _mapped(
                result,
                field_map,
                "time",
                (
                    "properties.time_ms",
                    "properties.time",
                ),
            )
            time_unit = str(field_map.get("time_unit", "ms"))
            parsed.append(
                (
                    ReportedGoal("spark", status, file, line, enclosing, check_kind),
                    GoalStatistics(prover, steps, _milliseconds(time_value, time_unit)),
                )
            )
    return tuple(parsed)


def _goal_items(raw: object) -> Sequence[object]:
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return raw
    if not isinstance(raw, Mapping):
        return ()
    for key in ("goals", "checks", "proof_goals", "messages", "results"):
        value = raw.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            return value
    return ()


def _spark_goals(
    raw: object, values: Mapping[str, object]
) -> tuple[tuple[ReportedGoal, GoalStatistics], ...]:
    field_map = _field_map(values, "spark")
    parsed: list[tuple[ReportedGoal, GoalStatistics]] = []
    for item in _goal_items(raw):
        if not isinstance(item, Mapping):
            continue
        status = (
            _string(_mapped(item, field_map, "status", ("status", "result", "proof"))) or "unknown"
        )
        file = _string(_mapped(item, field_map, "file", ("file", "location.file")))
        line = _integer(_mapped(item, field_map, "line", ("line", "location.line")))
        enclosing = _string(
            _mapped(item, field_map, "enclosing_unit", ("enclosing_unit", "subprogram", "entity"))
        )
        check_kind = _string(_mapped(item, field_map, "check_kind", ("check_kind", "kind", "rule")))
        prover = _string(_mapped(item, field_map, "prover", ("prover", "how_proved")))
        steps = _integer(_mapped(item, field_map, "steps", ("steps", "statistics.steps")))
        time_value = _mapped(item, field_map, "time", ("time_ms", "statistics.time_ms", "time"))
        parsed.append(
            (
                ReportedGoal("spark", status, file, line, enclosing, check_kind),
                GoalStatistics(
                    prover, steps, _milliseconds(time_value, str(field_map.get("time_unit", "ms")))
                ),
            )
        )
    return tuple(parsed)


def _summary(
    text: str,
) -> tuple[dict[str, int], tuple[str, ...], dict[str, CompilationUnitStatus], tuple[str, ...]]:
    totals: dict[str, int] = {}
    command: tuple[str, ...] = ()
    statuses: dict[str, CompilationUnitStatus] = {}
    analyzed: list[str] = []
    for line in text.splitlines():
        command_match = _COMMAND.match(line)
        if command_match:
            command = tuple(shlex.split(command_match.group(1)))
        unit_match = _UNIT_STATUS.match(line)
        if unit_match:
            raw_status = unit_match.group("status").casefold()
            statuses[unit_match.group("unit")] = (
                CompilationUnitStatus.COMPLETE
                if raw_status == "complete"
                else CompilationUnitStatus.INCOMPLETE_BECAUSE_OF_ERRORS
            )
        analyzed_match = _ANALYZED.match(line)
        if analyzed_match:
            analyzed.append(analyzed_match.group("name"))
        table_match = _TABLE_ROW.match(line)
        if table_match:
            label = " ".join(table_match.group(1).casefold().replace("_", " ").split())
            category = _CATEGORY_NAMES.get(label)
            if category is not None:
                totals[category] = int(table_match.group(2))
    return totals, command, statuses, tuple(analyzed)


def parse_gnatprove(
    artifacts: Mapping[str, bytes | Sequence[bytes]],
    confirmation_a: object,
    confirmation_m: object | None = None,
) -> ParsedToolOutput:
    """Parse archived GNATprove output without invoking GNATprove.

    SARIF is preferred only when it exists and confirmation A selects it.
    Otherwise all archived ``.spark`` JSON files are read. The summary text is
    never treated as the per-goal source of truth.
    """

    values = _values(confirmation_a)
    preferred = str(values.get("preferred_goal_source", "sarif")).casefold()
    sarif = artifacts.get("sarif", artifacts.get("gnatprove.sarif"))
    spark_files = artifacts.get("spark_files", artifacts.get(".spark", ()))
    pairs: tuple[tuple[ReportedGoal, GoalStatistics], ...]
    if preferred == "sarif" and isinstance(sarif, bytes):
        pairs = _sarif_goals(_json(sarif, "gnatprove.sarif"), values)
    else:
        files = (spark_files,) if isinstance(spark_files, bytes) else spark_files
        parsed: list[tuple[ReportedGoal, GoalStatistics]] = []
        for index, content in enumerate(files):
            parsed.extend(_spark_goals(_json(content, f"spark_files[{index}]"), values))
        pairs = tuple(parsed)
        if not pairs and isinstance(sarif, bytes):
            pairs = _sarif_goals(_json(sarif, "gnatprove.sarif"), values)

    summary_data = artifacts.get("gnatprove.out", b"")
    if not isinstance(summary_data, bytes):
        summary_data = summary_data[0] if summary_data else b""
    text = summary_data.decode("utf-8", errors="strict")
    totals, command, statuses, summary_analyzed = _summary(text)

    analyzed = {goal.enclosing_unit for goal, _ in pairs if goal.enclosing_unit is not None}
    analyzed.update(summary_analyzed)
    m_values = _values(confirmation_m) if confirmation_m is not None else {}
    # Synthetic confirmation fixtures may provide a complete unit-status table.
    configured_status = m_values.get("compilation_status")
    if isinstance(configured_status, Mapping):
        for unit, status in configured_status.items():
            try:
                statuses[str(unit)] = CompilationUnitStatus(str(status))
            except ValueError:
                statuses[str(unit)] = CompilationUnitStatus.UNKNOWN

    return ParsedToolOutput(
        tool="spark",
        goals=tuple(goal for goal, _ in pairs),
        goal_statistics=tuple(statistics for _, statistics in pairs),
        analyzed_units=AnalyzedUnits(frozenset(analyzed), statuses),
        summary_totals=totals,
        tool_reported_solver_ms={
            prover: sum(
                stat.time_ms or 0 for stat in (stats for _, stats in pairs) if stat.prover == prover
            )
            for prover in sorted({stats.prover for _, stats in pairs if stats.prover is not None})
        },
        effective_command=command,
    )
