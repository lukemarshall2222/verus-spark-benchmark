"""Pure parser for archived Verus JSON and standard output."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

from harness.metrics.categories import VerusFunctionResult
from harness.metrics.coverage import AnalyzedUnits
from harness.metrics.goals import ReportedGoal
from harness.toolout.model import GoalStatistics, ParsedToolOutput

_SUMMARY = re.compile(r"verification results::\s*(\d+)\s+verified,\s*(\d+)\s+errors?", re.I)


def _values(confirmation: object) -> Mapping[str, object]:
    if isinstance(confirmation, Mapping):
        nested = confirmation.get("values", confirmation)
        return nested if isinstance(nested, Mapping) else {}
    nested = getattr(confirmation, "values", {})
    return nested if isinstance(nested, Mapping) else {}


def _decode_json(data: bytes | str) -> object:
    text = data.decode("utf-8") if isinstance(data, bytes) else data
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        documents: list[object] = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                documents.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid Verus JSON at line {line_number}: {error}") from error
        if not documents:
            raise ValueError("Verus structured output is empty") from None
        merged: dict[str, object] = {}
        for document in documents:
            if isinstance(document, Mapping):
                merged.update(document)
        return merged


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return default


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _location(item: Mapping[str, object]) -> tuple[str | None, int | None]:
    location = _mapping(item.get("location", item.get("span", {})))
    file = _string(item.get("file")) or _string(location.get("file"))
    line_value = item.get("line", location.get("line", location.get("start_line")))
    line = _int(line_value, -1)
    return file, line if line >= 1 else None


def _function_counts(name: str, details: Mapping[str, object]) -> VerusFunctionResult:
    verification = _mapping(
        details.get("verification-results", details.get("verification_results", {}))
    )
    verified_value = details.get("verified", verification.get("verified"))
    errors_value = details.get("errors", verification.get("errors"))
    success = details.get("success", verification.get("success"))
    verified = _int(verified_value, 1 if success is True else 0)
    errors = _int(errors_value, 0 if success is True else (1 if success is False else 0))
    return VerusFunctionResult(name, verified, errors)


def _function_breakdown(raw: Mapping[str, object]) -> tuple[Mapping[str, object], ...]:
    times = _mapping(raw.get("times-ms", raw.get("times_ms", {})))
    smt = _mapping(times.get("smt", {}))
    module_times = smt.get("smt-run-module-times", smt.get("smt_run_module_times", ()))
    if not isinstance(module_times, Sequence) or isinstance(module_times, (str, bytes)):
        return ()
    result: list[Mapping[str, object]] = []
    for module in module_times:
        breakdown = _mapping(module).get("function-breakdown", ())
        if not isinstance(breakdown, Sequence) or isinstance(breakdown, (str, bytes)):
            continue
        result.extend(item for item in breakdown if isinstance(item, Mapping))
    return tuple(result)


def _breakdown_smt_ms(item: Mapping[str, object]) -> int | None:
    micros = item.get("time-micros", item.get("time_micros"))
    if isinstance(micros, int) and not isinstance(micros, bool):
        return (micros + 999) // 1000
    value = item.get("time")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _obligations(details: Mapping[str, object]) -> Sequence[object]:
    for key in ("obligations", "proof-obligations", "proof_obligations", "assertions", "results"):
        value = details.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            return value
    return ()


def _smt_time(details: Mapping[str, object]) -> int | None:
    times = _mapping(details.get("times-ms", details.get("times_ms", details.get("times", {}))))
    for key in ("smt", "smt-ms", "smt_ms", "solver"):
        value = details.get(key, times.get(key))
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _total_smt_ms(raw: Mapping[str, object]) -> int | None:
    times = _mapping(raw.get("times-ms", raw.get("times_ms", {})))
    smt = _mapping(times.get("smt", {}))
    value = smt.get("total")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _summary_counts(stdout: bytes | str) -> tuple[int, int] | None:
    text = stdout.decode("utf-8", errors="strict") if isinstance(stdout, bytes) else stdout
    matches = tuple(_SUMMARY.finditer(text))
    if not matches:
        return None
    last = matches[-1]
    return int(last.group(1)), int(last.group(2))


def parse_verus(
    structured_output: bytes | str,
    stdout: bytes | str,
    confirmation_e: object,
    confirmation_h: object | None = None,
) -> ParsedToolOutput:
    """Parse archived ``--output-json`` evidence and cross-check stdout.

    Function results are retained independently from per-obligation results.
    The latter are emitted only when present in the archived schema and
    confirmation H allows per-assertion interpretation.
    """

    raw = _decode_json(structured_output)
    if not isinstance(raw, Mapping):
        raise ValueError("Verus structured output must contain an object")
    e_values = _values(confirmation_e)
    h_values = _values(confirmation_h) if confirmation_h is not None else {}
    details_raw = raw.get("func-details", raw.get("func_details", {}))
    if not isinstance(details_raw, Mapping):
        raise ValueError("Verus structured output has no func-details object")

    function_results: list[VerusFunctionResult] = []
    goals: list[ReportedGoal] = []
    statistics: list[GoalStatistics] = []
    per_function_smt: dict[str, int] = {}
    per_assertion = h_values.get("per_assertion_results") is True

    breakdown = _function_breakdown(raw)
    breakdown_by_name = {
        str(item.get("function")): item
        for item in breakdown
        if isinstance(item.get("function"), str) and item.get("function")
    }
    if breakdown_by_name:
        for name, item in sorted(breakdown_by_name.items()):
            success = item.get("success")
            if not isinstance(success, bool):
                raise ValueError(f"Verus function breakdown omitted success for {name}")
            function_results.append(
                VerusFunctionResult(name, 1 if success else 0, 0 if success else 1)
            )
            if (smt_ms := _breakdown_smt_ms(item)) is not None:
                per_function_smt[name] = smt_ms
    else:
        for function_name, raw_details in sorted(
            details_raw.items(), key=lambda item: str(item[0])
        ):
            name = str(function_name)
            details = _mapping(raw_details)
            function_results.append(_function_counts(name, details))
            if (smt_ms := _smt_time(details)) is not None:
                per_function_smt[name] = smt_ms

    if per_assertion:
        for function_name, raw_details in sorted(
            details_raw.items(), key=lambda item: str(item[0])
        ):
            name = str(function_name)
            details = _mapping(raw_details)
            for raw_obligation in _obligations(details):
                if not isinstance(raw_obligation, Mapping):
                    continue
                status = (
                    _string(raw_obligation.get("status", raw_obligation.get("result", "unknown")))
                    or "unknown"
                )
                file, line = _location(raw_obligation)
                check_kind = _string(
                    raw_obligation.get(
                        "check-kind", raw_obligation.get("check_kind", raw_obligation.get("kind"))
                    )
                )
                goals.append(ReportedGoal("verus", status, file, line, name, check_kind))
                statistics.append(GoalStatistics("z3", None, _smt_time(raw_obligation)))

    verification = _mapping(raw.get("verification-results", raw.get("verification_results", {})))
    json_counts = (_int(verification.get("verified")), _int(verification.get("errors")))
    stdout_counts = _summary_counts(stdout)
    if stdout_counts is not None and stdout_counts != json_counts:
        raise ValueError(
            "Verus stdout summary disagrees with structured output: "
            f"stdout={stdout_counts}, json={json_counts}"
        )

    # Confirmation E determines whether func-details is the analyzed-function
    # source. Keeping the set empty when unconfirmed makes coverage incomplete
    # rather than silently claiming analysis.
    analyzed = (
        frozenset(result.name for result in function_results)
        if e_values.get("function_details") is True
        else frozenset()
    )
    total_smt_ms = _total_smt_ms(raw)
    return ParsedToolOutput(
        tool="verus",
        goals=tuple(goals),
        goal_statistics=tuple(statistics),
        analyzed_units=AnalyzedUnits(analyzed, {}),
        function_results=tuple(function_results),
        tool_reported_solver_ms={
            "z3": total_smt_ms if total_smt_ms is not None else sum(per_function_smt.values())
        },
        per_function_smt_ms=per_function_smt,
        summary_cross_check=stdout_counts or json_counts,
    )
