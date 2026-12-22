"""Shared immutable values for process and Solver CPU accounting."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath

_SOLVER_NAMES = {
    "z3": "z3",
    "cvc5": "cvc5",
    "alt-ergo": "alt-ergo",
    "altergo": "alt-ergo",
    "colibri": "colibri",
}


@dataclass(frozen=True, slots=True)
class ProcessCpuUsage:
    """CPU consumed by one exited process or one executable aggregate."""

    executable: str
    user_usec: int
    system_usec: int
    pid: int | None = None
    parent_pid: int | None = None

    def __post_init__(self) -> None:
        if not self.executable:
            raise ValueError("process executable must not be empty")
        for name, cpu_value in (
            ("user_usec", self.user_usec),
            ("system_usec", self.system_usec),
        ):
            if isinstance(cpu_value, bool) or not isinstance(cpu_value, int) or cpu_value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        for name, pid_value in (("pid", self.pid), ("parent_pid", self.parent_pid)):
            if pid_value is not None and (
                isinstance(pid_value, bool) or not isinstance(pid_value, int) or pid_value < 1
            ):
                raise ValueError(f"{name} must be a positive integer when present")

    @property
    def total_usec(self) -> int:
        return self.user_usec + self.system_usec


@dataclass(frozen=True, slots=True)
class SolverCpuAttribution:
    """Per-executable Solver CPU, or an explicit attribution failure."""

    per_executable_cpu_us: Mapping[str, int] | None
    solver_executables: Mapping[str, tuple[str, ...]] | None
    source: str | None
    unattributable_reason: str | None = None

    def __post_init__(self) -> None:
        available = self.per_executable_cpu_us is not None
        if available != (self.solver_executables is not None):
            raise ValueError("CPU values and Solver executable groups must be present together")
        if available and self.source is None:
            raise ValueError("an available attribution requires its source")
        if not available and self.unattributable_reason is None:
            raise ValueError("an unavailable attribution requires a reason")
        for value in (self.per_executable_cpu_us or {}).values():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("attributed CPU values must be non-negative integers")

    @classmethod
    def unavailable(cls, reason: str) -> SolverCpuAttribution:
        if not reason:
            raise ValueError("an unattributable reason must not be empty")
        return cls(None, None, None, reason)

    @property
    def per_solver_cpu_us(self) -> Mapping[str, int] | None:
        per_executable = self.per_executable_cpu_us
        executable_groups = self.solver_executables
        if per_executable is None or executable_groups is None:
            return None
        return {
            solver: sum(per_executable[path] for path in paths)
            for solver, paths in executable_groups.items()
        }

    def timing_fields(self) -> dict[str, object]:
        """Return canonical raw-timing fields consumed by ``derive_times``."""

        per_executable = self.per_executable_cpu_us
        executable_groups = self.solver_executables
        if per_executable is None or executable_groups is None:
            return {
                "per_executable_cpu_us": None,
                "solver_executables": None,
                "solver_cpu_source": "unattributable",
                "solver_cpu_unattributable_reason": self.unattributable_reason,
            }
        return {
            "per_executable_cpu_us": dict(per_executable),
            "solver_executables": {
                solver: list(paths) for solver, paths in executable_groups.items()
            },
            "solver_cpu_source": self.source,
            "solver_cpu_unattributable_reason": None,
        }


def solver_name(executable: str) -> str | None:
    """Map an executable path or process name to a configured Solver identity."""

    name = PurePath(executable).name.casefold()
    return _SOLVER_NAMES.get(name)


def attribute_processes(processes: Sequence[ProcessCpuUsage], source: str) -> SolverCpuAttribution:
    """Aggregate known Solver processes by executable identity."""

    if not source:
        raise ValueError("attribution source must not be empty")
    per_executable: dict[str, int] = {}
    grouped: dict[str, list[str]] = {}
    for process in processes:
        solver = solver_name(process.executable)
        if solver is None:
            continue
        per_executable[process.executable] = (
            per_executable.get(process.executable, 0) + process.total_usec
        )
        paths = grouped.setdefault(solver, [])
        if process.executable not in paths:
            paths.append(process.executable)
    return SolverCpuAttribution(
        dict(sorted(per_executable.items())),
        {solver: tuple(sorted(paths)) for solver, paths in sorted(grouped.items())},
        source,
    )
