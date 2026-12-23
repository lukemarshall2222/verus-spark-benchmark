"""Verus command construction and adapter implementation."""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.adapters.base import (
    AdapterExecutor,
    AdapterInvocation,
    ExecutionRequest,
    QueryFile,
    SolverResult,
    ToolRunResult,
    VersionInfo,
    classify_exit,
    first_output_line,
    normalized_exit_map,
    require_nonempty_path,
    require_positive_int,
)
from harness.adapters.queries_verus import capture_verus_queries
from harness.adapters.replay import ReplayExec, Solver, replay_query
from harness.config.model import Config
from harness.metrics.coverage import AnalyzedUnits
from harness.parsers.protocols import CallGraphExtractor
from harness.toolout.verus import parse_verus


@dataclass(frozen=True, slots=True)
class VerusMode:
    condition: str = "primary"
    archive_queries: bool = False
    solver_version_change: bool = False
    smt_random_seed: int | None = None
    query_log_switch: str = "--log smt"
    transcript_switch: str = "--log smt-transcript"


def _bool(settings: Mapping[str, object], key: str, expected: bool | None = None) -> bool:
    value = settings.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be boolean")
    if expected is not None and value is not expected:
        raise ValueError(f"{key} must be {str(expected).lower()}")
    return value


def _nonnegative_int(settings: Mapping[str, object], key: str) -> int:
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer")
    return value


def build_command(
    settings: Mapping[str, object],
    cores: int,
    mode: VerusMode,
    *,
    source_file: str = "src/main.rs",
) -> tuple[str, ...]:
    """Build a Verus command with every timing-relevant setting explicit."""

    if mode.condition.casefold() != "primary":
        raise ValueError("Z3_Only_Condition applies only to SPARK")
    if cores < 1:
        raise ValueError("cores must be positive")
    source_file = require_nonempty_path(source_file, "source_file")
    seed = (
        mode.smt_random_seed
        if mode.smt_random_seed is not None
        else _nonnegative_int(settings, "smt_random_seed")
    )
    if seed < 0:
        raise ValueError("smt_random_seed must be non-negative")
    command = [
        "verus",
        source_file,
        "--num-threads",
        str(cores),
        "--rlimit",
        str(require_positive_int(settings, "rlimit")),
        "--multiple-errors",
        str(_nonnegative_int(settings, "multiple_errors")),
    ]
    if not _bool(settings, "auto_recommends_check"):
        command.append("--no-auto-recommends-check")
    _bool(settings, "output_json", True)
    command.extend(("--time", "--output-json", "--smt-option", f"smt.random_seed={seed}"))
    if mode.archive_queries:
        query_switch = shlex.split(mode.query_log_switch)
        transcript_switch = shlex.split(mode.transcript_switch)
        if not query_switch or not transcript_switch:
            raise ValueError("Verus query logging switches must be non-empty")
        command.extend(query_switch)
        command.extend(transcript_switch)
    if mode.solver_version_change:
        command.extend(("-V", "no-solver-version-check"))
    return tuple(command)


def build_cargo_command(
    manifest_path: str,
    target_dir: str,
    *,
    release: bool = False,
) -> tuple[str, ...]:
    """Build through the Corpus Cargo files, vendored and offline."""

    manifest_path = require_nonempty_path(manifest_path, "manifest_path")
    target_dir = require_nonempty_path(target_dir, "target_dir")
    command = [
        "cargo",
        "build",
        "--offline",
        "--manifest-path",
        manifest_path,
        "--target-dir",
        target_dir,
    ]
    if release:
        command.append("--release")
    return tuple(command)


class VerusAdapter:
    tool = "verus"

    def __init__(
        self,
        config: Config,
        executor: AdapterExecutor,
        parser: CallGraphExtractor,
        *,
        image: str | None = None,
        solver: Solver | None = None,
        replay_executor: ReplayExec | None = None,
    ) -> None:
        self.config = config
        self.executor = executor
        self.parser = parser
        images = config.raw.get("images", {})
        configured_image = images.get("verus") if isinstance(images, Mapping) else None
        self.image = image or str(configured_image or "")
        if not self.image:
            raise ValueError("Verus image is missing")
        self.solver = solver or Solver("z3", "z3", default_argv=("-smt2", "-in"))
        self.replay_executor = replay_executor
        self._effective: dict[str, object] = {}

    def _mode(self, invocation: AdapterInvocation) -> VerusMode:
        n_values = self.config.confirmation("N", required=False).values
        return VerusMode(
            condition=invocation.condition,
            archive_queries=invocation.archive_queries,
            solver_version_change=invocation.solver_version_change,
            smt_random_seed=invocation.smt_random_seed,
            query_log_switch=str(n_values.get("query_log_switch", "--log smt")),
            transcript_switch=str(n_values.get("transcript_switch", "--log smt-transcript")),
        )

    def invoke(self, command_environment: AdapterInvocation) -> ToolRunResult:
        source = require_nonempty_path(command_environment.source_file, "source_file")
        command = build_command(
            command_environment.settings,
            command_environment.cores,
            self._mode(command_environment),
            source_file=source,
        )
        process = self.executor(
            ExecutionRequest(
                self.image,
                command,
                command_environment.workdir,
                command_environment.environment,
                timeout_seconds=require_positive_int(
                    command_environment.settings, "timeout_seconds"
                ),
            )
        )
        self._effective = {
            "command": command,
            "num_threads": command_environment.cores,
            "rlimit": require_positive_int(command_environment.settings, "rlimit"),
            "multiple_errors": _nonnegative_int(command_environment.settings, "multiple_errors"),
            "auto_recommends_check": _bool(command_environment.settings, "auto_recommends_check"),
        }
        return ToolRunResult(
            self.tool,
            command,
            process.stdout,
            process.stderr,
            process.exit_status,
            self.exit_class(process.exit_status),
            process.artifacts,
        )

    def effective_settings(self, workdir: str) -> Mapping[str, object]:
        del workdir
        if not self._effective:
            raise RuntimeError("effective settings are unavailable before an invocation")
        return dict(self._effective)

    def versions(self, image: str | None = None) -> VersionInfo:
        selected_image = image or self.image

        def probe(argv: tuple[str, ...]) -> str:
            result = self.executor(ExecutionRequest(selected_image, argv, "."))
            return first_output_line(result.stdout or result.stderr)

        return VersionInfo(
            self.tool,
            probe(("verus", "--version")),
            {"rustc": probe(("rustc", "--version")), "cargo": probe(("cargo", "--version"))},
            {"z3": probe(("z3", "--version"))},
        )

    def capture_queries(
        self, artifacts: Mapping[str, bytes | Sequence[bytes]]
    ) -> Sequence[QueryFile]:
        logs: dict[str, bytes] = {
            path: value
            for path, value in artifacts.items()
            if path.endswith(".smt2") and isinstance(value, bytes)
        }
        raw_logs = artifacts.get("smt_logs")
        if isinstance(raw_logs, bytes):
            logs.setdefault("query.smt2", raw_logs)
        elif isinstance(raw_logs, Sequence):
            for index, value in enumerate(raw_logs, start=1):
                if isinstance(value, bytes):
                    logs.setdefault(f"query-{index}.smt2", value)
        return tuple(item.query for item in capture_verus_queries(logs))

    def replay_query(
        self, query: QueryFile, solver: str, limits: Mapping[str, int]
    ) -> SolverResult:
        if solver.casefold() != self.solver.name.casefold():
            raise ValueError(f"Verus query replay supports {self.solver.name}, not {solver}")
        if self.replay_executor is None:
            return replay_query(query, self.solver, limits)
        return replay_query(query, self.solver, limits, executor=self.replay_executor)

    def call_graph(self, solution: Mapping[str, bytes]) -> Mapping[str, Sequence[str]]:
        return self.parser.call_graph(self.tool, solution)

    def analyzed_units(self, raw: Mapping[str, bytes | Sequence[bytes]]) -> AnalyzedUnits:
        structured = raw.get("structured_output", b"")
        stdout = raw.get("stdout", b"")
        if not isinstance(structured, bytes) or not isinstance(stdout, bytes):
            raise ValueError("Verus structured_output and stdout must be singular artifacts")
        return parse_verus(
            structured,
            stdout,
            self.config.confirmation("E", required=False),
            self.config.confirmation("H", required=False),
        ).analyzed_units

    def expected_artifacts(self, run_kind: str) -> tuple[str, ...]:
        raw = self.config.raw.get("raw_artifacts", {})
        expected = raw.get("expected", {}) if isinstance(raw, Mapping) else {}
        verus = expected.get("verus", {}) if isinstance(expected, Mapping) else {}
        values = verus.get(run_kind, ()) if isinstance(verus, Mapping) else ()
        return tuple(str(value) for value in cast(Sequence[object], values))

    def exit_class(self, status: int) -> str:
        raw = self.config.raw.get("exit_status_maps", {})
        return classify_exit(status, normalized_exit_map(raw, self.tool))
