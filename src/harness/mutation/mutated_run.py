"""Execution pipeline for Source, Query, and Solver-version Mutated_Runs."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, cast

from harness.adapters.base import QueryFile, SolverResult
from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.ids import uuid7
from harness.mutation.common import (
    MutatedSources,
    MutationFamily,
    MutationNotRun,
    QueryMutationKind,
    SourceMutationKind,
    SourceSolution,
    encode_files,
)
from harness.mutation.query import (
    MutatedQuery,
    QueryMutation,
    SavedQuery,
    SolverMutationFact,
    encode_queries,
    mutate_queries,
)
from harness.mutation.source_rename import BindingResolver, mutate_rename
from harness.mutation.source_reorder import Regions, mutate_reorder
from harness.records import MutationNotRunRecord, RunRecord, record_to_dict
from harness.runner.assemble import append_once, assemble
from harness.runner.execution import ArtifactSink, Clock, RecordStore, SystemClock


@dataclass(frozen=True, slots=True)
class CandidateBaseRun:
    """The immutable Primary run selected for Track 5 fan-out."""

    run_id: str
    task_id: str
    task_version: str
    tool: str
    solution_commit: str
    condition: str
    task_outcome: str
    eligible: bool
    newest_gate_decision_id: str | None
    source_solution: SourceSolution
    saved_queries: tuple[SavedQuery, ...]
    applied_prover_settings: Mapping[str, CanonicalValue]
    solver_set: tuple[str, ...]
    solver_versions: Mapping[str, str]
    image_digest: str
    run_level_wall_clock_limit_ms: int
    study_phase: str = "pilot"
    participant_id: str | None = None
    default_solver_seed: int | None = None
    provenance: Mapping[str, CanonicalValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourceSemanticsResult:
    compile_succeeded: bool
    failing_test_vectors: tuple[str, ...] = ()
    compiler_output: bytes = b""

    @property
    def passed(self) -> bool:
        return self.compile_succeeded and not self.failing_test_vectors


@dataclass(frozen=True, slots=True)
class VerificationMutationResult:
    task_outcome: str
    termination_cause: str = "completed"
    tool_exit_status: int = 0
    exit_status_class: str = "success"
    artifacts: Mapping[str, bytes | Sequence[bytes]] = field(default_factory=dict)
    metrics: Mapping[str, CanonicalValue] = field(default_factory=dict)
    wall_clock_ms: int = 0
    total_cpu_ms: int = 0


class SourceMutationBackend(Protocol):
    def compile_and_test(
        self, base: CandidateBaseRun, files: Mapping[str, bytes]
    ) -> SourceSemanticsResult: ...

    def verify(
        self,
        base: CandidateBaseRun,
        files: Mapping[str, bytes],
        *,
        image_digest: str,
        solver_versions: Mapping[str, str],
    ) -> VerificationMutationResult: ...


class QueryMutationBackend(Protocol):
    def replay_query(
        self, query: QueryFile, solver: str, limits: Mapping[str, int]
    ) -> SolverResult: ...


ExpectedSpecification = Callable[
    [CandidateBaseRun, MutatedSources], Sequence[Mapping[str, CanonicalValue]]
]


@dataclass(frozen=True, slots=True)
class MutationRunServices:
    store: RecordStore
    archive: ArtifactSink
    source_backend: SourceMutationBackend | None = None
    query_backend: QueryMutationBackend | None = None
    expected_specification: ExpectedSpecification | None = None
    clock: Clock | None = None


@dataclass(frozen=True, slots=True)
class MutationPlanItem:
    family: MutationFamily
    kind: str
    seed: int | None = None
    solver: str | None = None
    solver_version: str | None = None


def mutation_plan(
    config: Config, *, seed_base: int = 0
) -> tuple[MutationPlanItem, ...] | MutationNotRun:
    """Expand configured equal-per-Task mutation counts into deterministic work."""

    raw_mutation = config.raw.get("mutation")
    if not isinstance(raw_mutation, Mapping):
        return MutationNotRun("configured Mutation counts are absent")
    source_count = raw_mutation.get("source_per_kind")
    query_count = raw_mutation.get("query_per_kind_per_query")
    seed_count = raw_mutation.get("solver_seeds_per_query")
    counts = (source_count, query_count, seed_count)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in counts):
        return MutationNotRun("configured Mutation counts are absent")
    result: list[MutationPlanItem] = []
    next_seed = seed_base
    for source_kind in SourceMutationKind:
        for _ in range(cast(int, source_count)):
            result.append(MutationPlanItem(MutationFamily.SOURCE, source_kind.value, next_seed))
            next_seed += 1
    query_kinds = (
        QueryMutationKind.SYMBOL_RENAMING,
        QueryMutationKind.ASSERTION_SHUFFLING,
    )
    for query_kind in query_kinds:
        for _ in range(cast(int, query_count)):
            result.append(MutationPlanItem(MutationFamily.QUERY, query_kind.value, next_seed))
            next_seed += 1
    for _ in range(cast(int, seed_count)):
        result.append(
            MutationPlanItem(
                MutationFamily.QUERY,
                QueryMutationKind.SOLVER_SEED_CHANGE.value,
                next_seed,
            )
        )
        next_seed += 1

    configured_solvers: set[str] = set()
    raw_sets = config.raw.get("solver_sets")
    if isinstance(raw_sets, Mapping):
        for tool_sets in raw_sets.values():
            if not isinstance(tool_sets, Mapping):
                continue
            primary = tool_sets.get("primary")
            if isinstance(primary, Sequence) and not isinstance(primary, (str, bytes)):
                configured_solvers.update(str(item) for item in primary)
    raw_alternates = config.raw.get("alternate_solvers", {})
    if isinstance(raw_alternates, Mapping):
        for solver, versions in raw_alternates.items():
            if str(solver) not in configured_solvers:
                continue
            if isinstance(versions, Sequence) and not isinstance(versions, (str, bytes)):
                result.extend(
                    MutationPlanItem(
                        MutationFamily.SOLVER_VERSION_CHANGE,
                        "solver_version_change",
                        solver=str(solver),
                        solver_version=str(version),
                    )
                    for version in versions
                )
    return tuple(result)


def _candidate_reason(base: CandidateBaseRun) -> str | None:
    if base.condition != "primary":
        return "candidate base run is not under Primary_Condition"
    if base.newest_gate_decision_id is None:
        return "candidate base run has no Gate_Decision"
    if not base.eligible:
        return "candidate base run is not Eligible"
    if base.task_outcome != "fully_verified":
        return "candidate base run is not fully verified"
    return None


def record_not_run(
    base: CandidateBaseRun,
    mutation_kind: str,
    reason: str,
    *,
    services: MutationRunServices,
) -> MutationNotRunRecord:
    """Append a non-discard MutationNotRunRecord with its precise reason."""

    clock = services.clock or SystemClock()
    record = MutationNotRunRecord(
        record_id=str(uuid7()),
        created_at=clock.now_ms(),
        payload={
            "task_id": base.task_id,
            "tool": base.tool,
            "solution": base.solution_commit,
            "mutation_kind": mutation_kind,
            "base_run_record": base.run_id,
            "reason": reason,
            "discarded": False,
        },
    )
    services.store.append(cast(Mapping[str, object], record_to_dict(record)))
    return record


def _base_applied(
    base: CandidateBaseRun, family: str, kind: str, run_id: str, start: int
) -> dict[str, CanonicalValue]:
    result: dict[str, CanonicalValue] = dict(base.provenance)
    result.update(
        {
            "task_id": base.task_id,
            "task_version": base.task_version,
            "tool": base.tool,
            "solution_version_commit": base.solution_commit,
            "participant_id": base.participant_id or "not applicable",
            "study_phase": base.study_phase,
            "condition": "primary",
            "referenced_run_record": base.run_id,
            "run_level_wall_clock_limit_ms": base.run_level_wall_clock_limit_ms,
            "start_timestamp": start,
            "applied_prover_settings": dict(base.applied_prover_settings),
            "solver_set": list(base.solver_set),
            "solver_versions": dict(base.solver_versions),
            "container_image_digest": base.image_digest,
            "mutation_family": family,
            "mutation_kind": kind,
            "base_gate_decision": base.newest_gate_decision_id or "not available",
        }
    )
    return result


def _source_params(mutant: MutatedSources) -> dict[str, CanonicalValue]:
    return {
        "random_seed": mutant.seed,
        "rename_map": dict(mutant.rename_map),
        "permutation": {key: list(value) for key, value in mutant.permutation.items()},
    }


def _source_text(files: Mapping[str, bytes]) -> dict[str, str]:
    return {path: content.decode("utf-8") for path, content in files.items()}


def run_source_mutation(
    base: CandidateBaseRun,
    mutant: MutatedSources | MutationNotRun,
    *,
    services: MutationRunServices,
) -> RunRecord | MutationNotRunRecord:
    """Compile/test a source mutant before invoking the verifier."""

    kind = mutant.kind.value if isinstance(mutant, MutatedSources) else "source_mutation"
    candidate_reason = _candidate_reason(base)
    if candidate_reason is not None:
        return record_not_run(base, kind, candidate_reason, services=services)
    if isinstance(mutant, MutationNotRun):
        return record_not_run(base, kind, mutant.reason, services=services)
    if services.source_backend is None:
        return record_not_run(
            base, kind, "Source_Mutation backend is unavailable", services=services
        )

    clock = services.clock or SystemClock()
    run_id = str(uuid7())
    start = clock.now_ms()
    services.archive.store(run_id, "mutated_sources", encode_files(mutant.files))
    semantics = services.source_backend.compile_and_test(base, mutant.files)
    services.archive.store(run_id, "compiler_output", semantics.compiler_output)
    mutation: dict[str, CanonicalValue] = {
        "family": MutationFamily.SOURCE.value,
        "kind": mutant.kind.value,
        "params": _source_params(mutant),
        "rename_map": dict(mutant.rename_map),
        "permutation": {key: list(value) for key, value in mutant.permutation.items()},
    }
    applied = _base_applied(base, MutationFamily.SOURCE.value, mutant.kind.value, run_id, start)
    applied["mutation_parameters"] = _source_params(mutant)
    applied["solution_files"] = cast(CanonicalValue, _source_text(mutant.files))
    expected = (
        tuple(services.expected_specification(base, mutant))
        if services.expected_specification is not None
        else ()
    )
    if expected:
        mutation["expected_specification_elements"] = cast(
            CanonicalValue, [dict(item) for item in expected]
        )

    if not semantics.passed:
        if not semantics.compile_succeeded:
            reason: CanonicalValue = {"kind": "compile_failure"}
        else:
            reason = {
                "kind": "test_vector_failure",
                "failing_test_vectors": list(semantics.failing_test_vectors),
            }
        mutation.update({"semantics_preserving": False, "discarded": reason})
        end = clock.now_ms()
        return _append_mutated(
            services,
            applied,
            {
                "end_timestamp": end,
                "termination_cause": "completed",
                "mutation": mutation,
                "discarded": True,
                "passed": "not applicable",
                "tool_invoked": False,
                "task_outcome": "unset",
            },
            run_id,
            start,
        )

    mutation["semantics_preserving"] = True
    result = services.source_backend.verify(
        base,
        mutant.files,
        image_digest=base.image_digest,
        solver_versions=base.solver_versions,
    )
    for artifact_kind, data in result.artifacts.items():
        if isinstance(data, bytes):
            services.archive.store(run_id, artifact_kind, data)
        else:
            for item in data:
                services.archive.store(run_id, artifact_kind, item)
    passed = result.task_outcome == "fully_verified"
    mutation["result"] = "passed" if passed else "failed"
    end = clock.now_ms()
    collected: dict[str, CanonicalValue] = {
        "end_timestamp": end,
        "termination_cause": result.termination_cause,
        "tool_exit_status": result.tool_exit_status,
        "exit_status_class": result.exit_status_class,
        "mutation": mutation,
        "discarded": False,
        "passed": passed,
        "tool_invoked": True,
        "task_outcome": result.task_outcome,
        "metrics": dict(result.metrics),
        "times": {
            "wall_clock_ms": result.wall_clock_ms,
            "total_cpu_ms": result.total_cpu_ms,
            "verification_time_ms": result.wall_clock_ms,
        },
    }
    return _append_mutated(services, applied, collected, run_id, start)


def execute_source_mutation(
    base: CandidateBaseRun,
    kind: SourceMutationKind,
    seed: int,
    helper: BindingResolver | Regions,
    *,
    services: MutationRunServices,
) -> RunRecord | MutationNotRunRecord:
    """Generate and execute one source mutation from recorded parameters."""

    if kind is SourceMutationKind.IDENTIFIER_RENAMING:
        mutant = mutate_rename(base.source_solution, cast(BindingResolver, helper), seed)
    else:
        mutant = mutate_reorder(base.source_solution, cast(Regions, helper), seed)
    if isinstance(mutant, MutationNotRun):
        return record_not_run(base, kind.value, mutant.reason, services=services)
    return run_source_mutation(base, mutant, services=services)


def _proved(value: str) -> bool:
    return value.casefold() in {"unsat", "proved", "valid", "success", "sat_proved"}


def _query_lookup(base: CandidateBaseRun) -> dict[tuple[str, str, str], SavedQuery]:
    return {
        (item.proof_goal, item.query.solver, item.query.key): item for item in base.saved_queries
    }


def _query_record(mutant: MutatedQuery, result: SolverResult) -> dict[str, CanonicalValue]:
    return {
        "proof_goal": mutant.proof_goal,
        "query_key": mutant.original_key,
        "solver": result.solver,
        "solver_version": result.version,
        "result": result.result,
        "solver_cpu_ms": result.time_ms,
        "exit_status": result.exit_status,
    }


def run_query_mutation(
    base: CandidateBaseRun,
    mutation: QueryMutation | MutationNotRun,
    *,
    services: MutationRunServices,
) -> RunRecord | MutationNotRunRecord:
    """Replay every applicable mutated query and derive per-goal pass/fail."""

    kind = mutation.kind.value if isinstance(mutation, QueryMutation) else "query_mutation"
    candidate_reason = _candidate_reason(base)
    if candidate_reason is not None:
        return record_not_run(base, kind, candidate_reason, services=services)
    if isinstance(mutation, MutationNotRun):
        return record_not_run(base, kind, mutation.reason, services=services)
    if services.query_backend is None:
        return record_not_run(
            base, kind, "Query_Mutation backend is unavailable", services=services
        )

    clock = services.clock or SystemClock()
    run_id = str(uuid7())
    start = clock.now_ms()
    services.archive.store(run_id, "mutated_smt_queries", encode_queries(mutation.queries))
    lookup = _query_lookup(base)
    executions: list[dict[str, CanonicalValue]] = []
    solver_cpu = 0
    for mutant in mutation.queries:
        original = lookup[(mutant.proof_goal, mutant.solver, mutant.original_key)].query
        query = QueryFile(
            original.key,
            original.solver,
            mutant.content,
            original.query_format,
            original.command,
            original.limits,
        )
        result = services.query_backend.replay_query(query, mutant.solver, original.limits)
        solver_cpu += result.time_ms
        executions.append(_query_record(mutant, result))

    goal_results: list[dict[str, CanonicalValue]] = []
    for goal in mutation.excluded_solvers_per_goal:
        relevant = [item for item in executions if item["proof_goal"] == goal]
        applicable_count = len(base.solver_set) - len(mutation.excluded_solvers_per_goal[goal])
        if applicable_count == 0:
            status = "not_decided"
        elif any(_proved(cast(str, item["result"])) for item in relevant):
            status = "passing"
        else:
            status = "failing"
        goal_results.append({"proof_goal": goal, "status": status})
    decided = [item for item in goal_results if item["status"] != "not_decided"]
    passed = bool(decided) and all(item["status"] == "passing" for item in decided)
    end = clock.now_ms()
    raw_timing = json.dumps(
        {"run_start_ms": start, "run_end_ms": end, "solver_cpu_ms": solver_cpu},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    services.archive.store(run_id, "raw_timing", raw_timing)
    params: dict[str, CanonicalValue] = {"random_seed": mutation.seed}
    solver_seeds = {item.solver_seed for item in mutation.queries if item.solver_seed is not None}
    if solver_seeds:
        params["solver_seed"] = next(iter(solver_seeds))
    mutation_payload: dict[str, CanonicalValue] = {
        "family": MutationFamily.QUERY.value,
        "kind": mutation.kind.value,
        "params": params,
        "semantics_preserving": "by_construction",
        "result": "passed" if passed else "failed",
        "excluded_solvers_per_goal": {
            key: list(value) for key, value in mutation.excluded_solvers_per_goal.items()
        },
        "solvers_without_saved_query": {
            key: list(value) for key, value in mutation.solvers_without_saved_query.items()
        },
        "query_executions": cast(CanonicalValue, executions),
        "per_goal_results": cast(CanonicalValue, goal_results),
    }
    applied = _base_applied(base, MutationFamily.QUERY.value, mutation.kind.value, run_id, start)
    applied["mutation_parameters"] = params
    return _append_mutated(
        services,
        applied,
        {
            "end_timestamp": end,
            "termination_cause": "completed",
            "mutation": mutation_payload,
            "discarded": False,
            "passed": passed,
            "task_outcome": "not applicable",
            "times": {
                "wall_clock_ms": end - start,
                "total_cpu_ms": solver_cpu,
                "solver_cpu_ms": solver_cpu,
                "verification_time_ms": solver_cpu,
            },
        },
        run_id,
        start,
    )


def run_seed_batch(
    base: CandidateBaseRun,
    *,
    seed: int,
    solver_seed: int,
    facts: Mapping[str, SolverMutationFact],
    services: MutationRunServices,
) -> tuple[RunRecord | MutationNotRunRecord, RunRecord | MutationNotRunRecord]:
    """Run a changed-seed mutant and one default-seed rerun over identical Solvers."""

    changed = mutate_queries(
        base.saved_queries,
        QueryMutationKind.SOLVER_SEED_CHANGE,
        seed=seed,
        solver_set=base.solver_set,
        facts=facts,
        solver_seed=solver_seed,
    )
    default = mutate_queries(
        base.saved_queries,
        QueryMutationKind.DEFAULT_SEED_RERUN,
        seed=seed,
        solver_set=base.solver_set,
        facts=facts,
    )
    if isinstance(changed, QueryMutation) and isinstance(default, QueryMutation):
        changed_keys = {
            (item.proof_goal, item.solver, item.original_key) for item in changed.queries
        }
        default_keys = {
            (item.proof_goal, item.solver, item.original_key) for item in default.queries
        }
        if changed_keys != default_keys:
            raise ValueError("default-seed rerun Solver set differs from seed-change run")
    return (
        run_query_mutation(base, changed, services=services),
        run_query_mutation(base, default, services=services),
    )


def run_solver_version_change(
    base: CandidateBaseRun,
    *,
    solver: str,
    version: str,
    alternate_image_digest: str,
    services: MutationRunServices,
) -> RunRecord | MutationNotRunRecord:
    """Re-run source in the alternate-Solver image without compile/Test_Vector checks."""

    candidate_reason = _candidate_reason(base)
    if candidate_reason is not None:
        return record_not_run(base, "solver_version_change", candidate_reason, services=services)
    if solver not in base.solver_set:
        return record_not_run(
            base,
            "solver_version_change",
            f"Solver {solver} is not in the base Solver set",
            services=services,
        )
    if services.source_backend is None:
        return record_not_run(
            base,
            "solver_version_change",
            "Solver-version backend is unavailable",
            services=services,
        )
    clock = services.clock or SystemClock()
    run_id = str(uuid7())
    start = clock.now_ms()
    versions = dict(base.solver_versions)
    versions[solver] = version
    result = services.source_backend.verify(
        base,
        base.source_solution.files,
        image_digest=alternate_image_digest,
        solver_versions=versions,
    )
    passed = result.task_outcome == "fully_verified"
    applied = _base_applied(
        base,
        MutationFamily.SOLVER_VERSION_CHANGE.value,
        "solver_version_change",
        run_id,
        start,
    )
    applied["container_image_digest"] = alternate_image_digest
    applied["solver_versions"] = cast(CanonicalValue, versions)
    applied["mutation_parameters"] = cast(
        CanonicalValue, {"solver": solver, "solver_version": version}
    )
    end = clock.now_ms()
    return _append_mutated(
        services,
        applied,
        {
            "end_timestamp": end,
            "termination_cause": result.termination_cause,
            "mutation": {
                "family": MutationFamily.SOLVER_VERSION_CHANGE.value,
                "kind": "solver_version_change",
                "params": {"solver": solver, "solver_version": version},
                "semantics_preserving": "by_construction",
                "result": "passed" if passed else "failed",
            },
            "discarded": False,
            "passed": passed,
            "task_outcome": result.task_outcome,
            "times": {
                "wall_clock_ms": result.wall_clock_ms,
                "total_cpu_ms": result.total_cpu_ms,
                "verification_time_ms": result.wall_clock_ms,
            },
        },
        run_id,
        start,
    )


def _append_mutated(
    services: MutationRunServices,
    applied: Mapping[str, CanonicalValue],
    collected: Mapping[str, CanonicalValue],
    run_id: str,
    created_at: int,
) -> RunRecord:
    record = assemble(applied, collected, run_id=run_id, run_kind="mutated", created_at=created_at)
    append_once(services.store, record)
    return record
