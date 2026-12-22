"""GNATprove command construction and adapter implementation."""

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
from harness.adapters.queries_spark import SparkQueryDescriptor, collect_saved_queries
from harness.adapters.replay import ReplayExec, Solver, replay_query
from harness.config.model import Config
from harness.metrics.coverage import AnalyzedUnits
from harness.parsers.protocols import CallGraphExtractor
from harness.toolout.gnatprove import parse_gnatprove


@dataclass(frozen=True, slots=True)
class GnatproveMode:
    condition: str = "primary"
    archive_queries: bool = False
    checks_as_errors_distinct: bool = False
    query_capture_switch: str = "--debug-save-vcs"
    primary_provers: tuple[str, ...] = ()
    why3_conf: str | None = None
    why3_configuration_switch: str = "--why3-conf"


def _bool(settings: Mapping[str, object], key: str, expected: bool | None = None) -> bool:
    value = settings.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be boolean")
    if expected is not None and value is not expected:
        raise ValueError(f"{key} must be {str(expected).lower()}")
    return value


def _provers(settings: Mapping[str, object]) -> tuple[str, ...]:
    raw = settings.get("provers")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError("provers must be a non-empty sequence")
    values = tuple(str(value) for value in raw if str(value))
    if not values or len(set(values)) != len(values):
        raise ValueError("provers must be non-empty and unique")
    return values


def build_command(
    settings: Mapping[str, object],
    cores: int,
    mode: GnatproveMode,
    *,
    project_file: str = "project.gpr",
) -> tuple[str, ...]:
    """Build the explicit, cache-free GNATprove command required by the protocol."""

    if cores < 1:
        raise ValueError("cores must be positive")
    project_file = require_nonempty_path(project_file, "project_file")
    condition = mode.condition.casefold()
    if condition not in {"primary", "z3_only"}:
        raise ValueError(f"unsupported SPARK condition {mode.condition!r}")
    configured_provers = _provers(settings)
    if condition == "primary":
        if mode.primary_provers and configured_provers != mode.primary_provers:
            raise ValueError("Task provers differ from the configured SPARK Primary solver set")
        provers = mode.primary_provers or configured_provers
    else:
        provers = ("z3",)

    proof_mode = settings.get("proof_mode")
    if proof_mode != "per_check:lazy":
        raise ValueError("proof_mode must be 'per_check:lazy'")
    _bool(settings, "counterexamples", False)
    _bool(settings, "proof_warnings", False)
    _bool(settings, "keep_going", True)
    _bool(settings, "force", True)
    _bool(settings, "analyze_all_units", True)
    command = [
        "gnatprove",
        "-P",
        project_file,
        f"--prover={','.join(provers)}",
        f"--steps={require_positive_int(settings, 'steps')}",
        f"--timeout={require_positive_int(settings, 'timeout_seconds')}",
        f"--memlimit={require_positive_int(settings, 'memory_limit_mb')}",
        "--proof=per_check:lazy",
        "--counterexamples=off",
        "--proof-warnings=off",
        "-k",
        f"-j{cores}",
        "-f",
        "-U",
        "--output-header",
        "--report=statistics",
    ]
    if _bool(settings, "checks_as_errors") and mode.checks_as_errors_distinct:
        command.append("--checks-as-errors=on")
    if mode.archive_queries:
        switch = shlex.split(mode.query_capture_switch)
        if not switch:
            raise ValueError("query capture switch is empty")
        command.extend(switch)
    if condition == "z3_only":
        why3_conf = require_nonempty_path(mode.why3_conf, "why3_conf")
        command.append(f"{mode.why3_configuration_switch}={why3_conf}")

    forbidden = {"--level", "--replay", "--memcached-server"}
    if any(item.split("=", 1)[0] in forbidden for item in command):
        raise ValueError("GNATprove command contains a forbidden switch")
    return tuple(command)


class GnatproveAdapter:
    tool = "spark"

    def __init__(
        self,
        config: Config,
        executor: AdapterExecutor,
        parser: CallGraphExtractor,
        *,
        image: str | None = None,
        query_descriptors: tuple[SparkQueryDescriptor, ...] = (),
        solvers: Mapping[str, Solver] | None = None,
        replay_executor: ReplayExec | None = None,
    ) -> None:
        self.config = config
        self.executor = executor
        self.parser = parser
        images = config.raw.get("images", {})
        configured_image = images.get("spark") if isinstance(images, Mapping) else None
        self.image = image or str(configured_image or "")
        if not self.image:
            raise ValueError("SPARK image is missing")
        self.query_descriptors = query_descriptors
        self.solvers = dict(solvers or {})
        self.replay_executor = replay_executor
        self._effective: dict[str, object] = {}

    def _mode(self, invocation: AdapterInvocation) -> GnatproveMode:
        b_values = self.config.confirmation("B", required=False).values
        c_values = self.config.confirmation("C", required=False).values
        d_values = self.config.confirmation("D", required=False).values
        k_values = self.config.confirmation("K", required=False).values
        primary_raw = c_values.get("primary_solvers", ())
        primary = (
            tuple(str(value) for value in primary_raw)
            if isinstance(primary_raw, Sequence) and not isinstance(primary_raw, (str, bytes))
            else ()
        )
        return GnatproveMode(
            condition=invocation.condition,
            archive_queries=invocation.archive_queries,
            checks_as_errors_distinct=k_values.get("checks_as_errors") is True,
            query_capture_switch=str(b_values.get("query_capture_switch", "--debug-save-vcs")),
            primary_provers=primary,
            why3_conf=invocation.why3_conf,
            why3_configuration_switch=str(d_values.get("why3_configuration_switch", "--why3-conf")),
        )

    def invoke(self, command_environment: AdapterInvocation) -> ToolRunResult:
        project = require_nonempty_path(command_environment.project_file, "project_file")
        command = build_command(
            command_environment.settings,
            command_environment.cores,
            self._mode(command_environment),
            project_file=project,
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
        parsed = parse_gnatprove(
            process.artifacts,
            self.config.confirmation("A", required=False),
            self.config.confirmation("M", required=False),
        )
        self._effective = {
            "command": parsed.effective_command or command,
            "provers": next(
                item.removeprefix("--prover=").split(",")
                for item in command
                if item.startswith("--prover=")
            ),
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

        solver_sets = self.config.raw.get("solver_sets", {})
        spark_sets = solver_sets.get("spark", {}) if isinstance(solver_sets, Mapping) else {}
        primary = spark_sets.get("primary", ()) if isinstance(spark_sets, Mapping) else ()
        solver_versions = {
            str(solver): probe((str(solver), "--version"))
            for solver in cast(Sequence[object], primary)
        }
        return VersionInfo(
            self.tool,
            probe(("gnatprove", "--version")),
            {"gnat": probe(("gnat", "--version"))},
            solver_versions,
        )

    def capture_queries(
        self, artifacts: Mapping[str, bytes | Sequence[bytes]]
    ) -> Sequence[QueryFile]:
        files = {path: value for path, value in artifacts.items() if isinstance(value, bytes)}
        return tuple(item.query for item in collect_saved_queries(files, self.query_descriptors))

    def replay_query(
        self, query: QueryFile, solver: str, limits: Mapping[str, int]
    ) -> SolverResult:
        try:
            solver_config = self.solvers[solver]
        except KeyError as error:
            raise ValueError(f"no replay configuration for Solver {solver!r}") from error
        if self.replay_executor is None:
            return replay_query(query, solver_config, limits)
        return replay_query(query, solver_config, limits, executor=self.replay_executor)

    def call_graph(self, solution: Mapping[str, bytes]) -> Mapping[str, Sequence[str]]:
        return self.parser.call_graph(self.tool, solution)

    def analyzed_units(self, raw: Mapping[str, bytes | Sequence[bytes]]) -> AnalyzedUnits:
        return parse_gnatprove(
            raw,
            self.config.confirmation("A", required=False),
            self.config.confirmation("M", required=False),
        ).analyzed_units

    def expected_artifacts(self, run_kind: str) -> tuple[str, ...]:
        raw = self.config.raw.get("raw_artifacts", {})
        expected = raw.get("expected", {}) if isinstance(raw, Mapping) else {}
        spark = expected.get("spark", {}) if isinstance(expected, Mapping) else {}
        values = spark.get(run_kind, ()) if isinstance(spark, Mapping) else ()
        return tuple(str(value) for value in cast(Sequence[object], values))

    def exit_class(self, status: int) -> str:
        raw = self.config.raw.get("exit_status_maps", {})
        return classify_exit(status, normalized_exit_map(raw, self.tool))
