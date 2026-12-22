"""Time metrics derived only from archived raw timing data."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from harness.canonical import NOT_AVAILABLE
from harness.metrics.markers import MarkerKind, Markers


class InvariantViolation(RuntimeError):
    """Raised when measured Solver CPU exceeds total cgroup CPU."""


@dataclass(frozen=True, slots=True)
class RawTimingFile:
    """Integer-microsecond observations archived by the Runner."""

    tool: str
    tool_start_us: int | None
    tool_exit_us: int | None
    container_startup_us: int | None
    cgroup_usage_before_us: int | None
    cgroup_usage_after_us: int | None
    cores: int
    termination_cause: str = "completed"
    first_solver_start_us: int | None = None
    last_solver_exit_us: int | None = None
    per_executable_cpu_us: Mapping[str, int] | None = None
    solver_executables: Mapping[str, tuple[str, ...]] | None = None
    tool_reported_solver_ms: Mapping[str, int] | None = None
    cpu_accounting_method: str | None = None
    solver_cpu_source: str | None = None
    solver_cpu_unattributable_reason: str | None = None
    verus_z3_cross_check: Mapping[str, int | str | bool | None] | None = None


@dataclass(frozen=True, slots=True)
class Times:
    wall_clock_ms: int | str
    container_startup_ms: int | str
    total_cpu_ms: int | str
    solver_cpu_ms: int | str
    per_solver_cpu_ms: Mapping[str, int] | str
    tool_reported_per_solver_ms: Mapping[str, int]
    cpu_accounting_method: str | None
    solver_cpu_source: str
    solver_cpu_unattributable_reason: str | None
    verus_z3_cross_check: Mapping[str, int | str | bool | None]
    cores: int
    verification_time_ms: int | str
    truncated_by_termination: bool
    markers: Markers


_QUERY_RUN_KINDS = {"query_mutation", "default_seed_rerun", "default-seed-rerun"}


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("raw timing values must be integer microseconds")
    return value


def _int_mapping(value: object) -> dict[str, int] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("raw timing accumulator must be a mapping")
    result: dict[str, int] = {}
    for key, item in value.items():
        if not isinstance(key, str) or isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("raw timing accumulator entries must be string-to-integer")
        result[key] = item
    return result


def _executable_mapping(value: object) -> dict[str, tuple[str, ...]] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("solver executable table must be a mapping")
    result: dict[str, tuple[str, ...]] = {}
    for solver, paths in value.items():
        if not isinstance(solver, str) or not isinstance(paths, (list, tuple)):
            raise ValueError("solver executable entries must contain path lists")
        if not all(isinstance(path, str) for path in paths):
            raise ValueError("solver executable paths must be strings")
        result[solver] = tuple(paths)
    return result


def _crosscheck_mapping(value: object) -> dict[str, int | str | bool | None] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("Verus Z3 cross-check must be a mapping")
    result: dict[str, int | str | bool | None] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not (item is None or isinstance(item, (bool, int, str))):
            raise ValueError("Verus Z3 cross-check entries must contain canonical scalars")
        result[key] = item
    return result


def _optional_string(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string when present")
    return value


def _from_mapping(value: Mapping[str, object]) -> RawTimingFile:
    tool = value.get("tool")
    cores = value.get("cores")
    termination = value.get("termination_cause", "completed")
    if not isinstance(tool, str) or isinstance(cores, bool) or not isinstance(cores, int):
        raise ValueError("raw timing file requires string tool and integer cores")
    if not isinstance(termination, str):
        raise ValueError("termination_cause must be a string")
    return RawTimingFile(
        tool=tool,
        tool_start_us=_optional_int(value.get("tool_start_us")),
        tool_exit_us=_optional_int(value.get("tool_exit_us")),
        container_startup_us=_optional_int(value.get("container_startup_us")),
        cgroup_usage_before_us=_optional_int(value.get("cgroup_usage_before_us")),
        cgroup_usage_after_us=_optional_int(value.get("cgroup_usage_after_us")),
        cores=cores,
        termination_cause=termination,
        first_solver_start_us=_optional_int(value.get("first_solver_start_us")),
        last_solver_exit_us=_optional_int(value.get("last_solver_exit_us")),
        per_executable_cpu_us=_int_mapping(value.get("per_executable_cpu_us")),
        solver_executables=_executable_mapping(value.get("solver_executables")),
        tool_reported_solver_ms=_int_mapping(value.get("tool_reported_solver_ms")),
        cpu_accounting_method=_optional_string(
            value.get("cpu_accounting_method"), "cpu_accounting_method"
        ),
        solver_cpu_source=_optional_string(value.get("solver_cpu_source"), "solver_cpu_source"),
        solver_cpu_unattributable_reason=_optional_string(
            value.get("solver_cpu_unattributable_reason"),
            "solver_cpu_unattributable_reason",
        ),
        verus_z3_cross_check=_crosscheck_mapping(value.get("verus_z3_cross_check")),
    )


def _parse_timing_file(
    timing_file: RawTimingFile | Mapping[str, object] | bytes | str,
) -> RawTimingFile:
    if isinstance(timing_file, RawTimingFile):
        return timing_file
    if isinstance(timing_file, (bytes, str)):
        decoded = json.loads(timing_file)
        if not isinstance(decoded, dict):
            raise ValueError("raw timing JSON must contain an object")
        return _from_mapping(decoded)
    return _from_mapping(timing_file)


def _duration_ms(start: int | None, end: int | None) -> int | str:
    if start is None or end is None or end < start:
        return NOT_AVAILABLE
    return (end - start) // 1000


def _confirmation_g_values(confirmations: Mapping[str, object]) -> Mapping[str, object]:
    confirmation = confirmations.get("G", confirmations)
    if isinstance(confirmation, Mapping):
        return confirmation
    values = getattr(confirmation, "values", {})
    return values if isinstance(values, Mapping) else {}


def _solver_applicable(tool: str, confirmations: Mapping[str, object]) -> bool:
    if tool == "spark":
        return True
    if tool == "verus":
        values = _confirmation_g_values(confirmations)
        return values.get("z3_separate_process") is True
    return False


def _solver_cpu(raw: RawTimingFile) -> tuple[int | str, Mapping[str, int] | str]:
    if raw.per_executable_cpu_us is None:
        return NOT_AVAILABLE, NOT_AVAILABLE
    executable_groups = raw.solver_executables
    if executable_groups is None:
        known = {"z3", "cvc5", "altergo", "colibri"}
        executable_groups = {
            name: (path,)
            for path in raw.per_executable_cpu_us
            if (name := path.rsplit("/", 1)[-1]) in known
        }
    per_solver_us: dict[str, int] = {}
    for solver, paths in executable_groups.items():
        per_solver_us[solver] = sum(
            cpu
            for executable, cpu in raw.per_executable_cpu_us.items()
            if executable in paths or executable.rsplit("/", 1)[-1] in paths
        )
    total_us = sum(per_solver_us.values())
    return total_us // 1000, {solver: value // 1000 for solver, value in per_solver_us.items()}


def derive_times(
    timing_file: RawTimingFile | Mapping[str, object] | bytes | str,
    run_kind: str,
    confirmations: Mapping[str, object],
) -> Times:
    """Derive reproducible integer-millisecond metrics from a timing artifact."""

    raw = _parse_timing_file(timing_file)
    query_run = run_kind in _QUERY_RUN_KINDS
    if query_run:
        wall_clock = _duration_ms(raw.first_solver_start_us, raw.last_solver_exit_us)
    else:
        wall_clock = _duration_ms(raw.tool_start_us, raw.tool_exit_us)
    container_startup = (
        raw.container_startup_us // 1000
        if raw.container_startup_us is not None and raw.container_startup_us >= 0
        else NOT_AVAILABLE
    )
    total_cpu = _duration_ms(raw.cgroup_usage_before_us, raw.cgroup_usage_after_us)

    markers = Markers()
    if wall_clock == NOT_AVAILABLE:
        markers = markers.add(MarkerKind.TIMING, "wall_clock_ms")
    if total_cpu == NOT_AVAILABLE:
        markers = markers.add(MarkerKind.TIMING, "total_cpu_ms")

    if _solver_applicable(raw.tool, confirmations):
        solver_cpu, per_solver = _solver_cpu(raw)
        if solver_cpu == NOT_AVAILABLE:
            markers = markers.add(MarkerKind.TIMING, "solver_cpu_ms")
    else:
        solver_cpu, per_solver = NOT_AVAILABLE, NOT_AVAILABLE

    if isinstance(solver_cpu, int) and isinstance(total_cpu, int) and solver_cpu > total_cpu:
        raise InvariantViolation(f"Solver CPU {solver_cpu} ms exceeds total CPU {total_cpu} ms")
    verification_time = solver_cpu if query_run else wall_clock
    truncated = raw.termination_cause != "completed"
    cpu_accounting_method = raw.cpu_accounting_method
    if cpu_accounting_method is None and (
        raw.cgroup_usage_before_us is not None and raw.cgroup_usage_after_us is not None
    ):
        cpu_accounting_method = "cgroup_v2"
    solver_source = raw.solver_cpu_source or NOT_AVAILABLE
    return Times(
        wall_clock_ms=wall_clock,
        container_startup_ms=container_startup,
        total_cpu_ms=total_cpu,
        solver_cpu_ms=solver_cpu,
        per_solver_cpu_ms=per_solver,
        tool_reported_per_solver_ms=raw.tool_reported_solver_ms or {},
        cpu_accounting_method=cpu_accounting_method,
        solver_cpu_source=solver_source,
        solver_cpu_unattributable_reason=raw.solver_cpu_unattributable_reason,
        verus_z3_cross_check=raw.verus_z3_cross_check or {},
        cores=raw.cores,
        verification_time_ms=verification_time,
        truncated_by_termination=truncated,
        markers=markers,
    )
