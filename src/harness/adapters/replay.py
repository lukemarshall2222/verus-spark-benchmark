"""Replay captured queries with their recorded Solver limits."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from harness.adapters.base import ProcessResult, QueryFile, SolverResult, first_output_line


@dataclass(frozen=True, slots=True)
class Solver:
    name: str
    executable: str
    version_argv: tuple[str, ...] = ("--version",)
    default_argv: tuple[str, ...] = ()


ReplayExec = Callable[[Sequence[str], bytes, int | None], ProcessResult]


def local_replay_exec(
    argv: Sequence[str], stdin: bytes, timeout_seconds: int | None
) -> ProcessResult:
    """Run a Solver locally. Production can inject a container executor."""

    try:
        completed = subprocess.run(
            list(argv),
            input=stdin,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as error:
        return ProcessResult(124, error.stdout or b"", error.stderr or b"timeout")
    return ProcessResult(completed.returncode, completed.stdout, completed.stderr)


def _query_with_rlimit(query: bytes, limits: Mapping[str, int]) -> bytes:
    rlimit = limits.get("rlimit")
    scale = limits.get("rlimit_scale", 1)
    if rlimit is None:
        return query
    if rlimit < 0 or scale < 1:
        raise ValueError("rlimit must be non-negative and rlimit_scale must be positive")
    option = f"(set-option :rlimit {rlimit * scale})\n".encode()
    return option + query


def _solver_result(stdout: bytes, stderr: bytes, exit_status: int) -> str:
    if exit_status == 124:
        return "timeout"
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        value = line.strip().casefold()
        if value in {"sat", "unsat", "unknown"}:
            return value
    return "error" if exit_status != 0 else "unknown"


def replay_query(
    query: QueryFile,
    solver: Solver,
    limits: Mapping[str, int],
    *,
    executor: ReplayExec = local_replay_exec,
) -> SolverResult:
    """Replay one query with its recorded command and resource limits."""

    if query.solver.casefold() != solver.name.casefold():
        raise ValueError(f"query is for {query.solver}, not {solver.name}")
    if query.query_format.casefold() not in {"smtlib", "smt-lib", "smt2"}:
        raise ValueError(f"query format {query.query_format!r} is not replayable as SMT-LIB")
    command = query.command or (solver.executable, *solver.default_argv)
    if not command:
        raise ValueError("recorded Solver command is empty")
    timeout = limits.get("timeout_seconds")
    if timeout is not None and timeout < 1:
        raise ValueError("timeout_seconds must be positive")
    content = _query_with_rlimit(query.content, limits)
    started = time.monotonic_ns()
    process = executor(command, content, timeout)
    elapsed_ms = (time.monotonic_ns() - started) // 1_000_000
    version_process = executor((solver.executable, *solver.version_argv), b"", 10)
    version = first_output_line(version_process.stdout or version_process.stderr)
    return SolverResult(
        solver.name,
        version,
        _solver_result(process.stdout, process.stderr, process.exit_status),
        elapsed_ms,
        process.exit_status,
        process.stdout,
        process.stderr,
    )
