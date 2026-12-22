"""Independent Test_Vector and Track 7 Stress_Test execution."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.corpus.model import AcceptedTaskVersion, Corpus
from harness.ids import uuid7
from harness.metrics.test_vectors import TestOutcome, derive_outcomes
from harness.runner.assemble import append_once, assemble
from harness.runner.execution import (
    ArtifactSink,
    Clock,
    EnvironmentPreparer,
    RecordStore,
    SystemClock,
    config_mapping,
    positive_config_int,
)
from harness.runner.journal import StartedRun, StartedRunJournal
from harness.runner.preconditions import (
    PreconditionProbes,
    RefusalReason,
    RunRequest,
    check,
    refuse,
)
from harness.runner.verification import CommitRepository, _image
from harness.version import harness_version


@dataclass(frozen=True, slots=True)
class TestVectorCase:
    vector_id: str
    input_data: bytes
    expected_output: bytes


@dataclass(frozen=True, slots=True)
class StressTestCase:
    stress_test_id: str
    invariants: tuple[str, ...]
    schedule_count: int


@dataclass(frozen=True, slots=True)
class TestVectorTarget:
    task_version: AcceptedTaskVersion
    tool: str
    source_files: Mapping[str, bytes]
    test_vectors: tuple[TestVectorCase, ...]
    stress_tests: tuple[StressTestCase, ...] = ()
    solution_commit: str | None = None
    referenced_verification_run: str | None = None
    participant_id: str | None = None
    study_phase: str = "pilot"
    baseline_revision: str | None = None
    baseline_language: str | None = None
    applicability_key: str = "current-task-vectors"


@dataclass(frozen=True, slots=True)
class BuildExecution:
    succeeded: bool
    compiler_output: bytes
    compiler_version: str
    compiler_flags: tuple[str, ...]
    executable: str | None = None


@dataclass(frozen=True, slots=True)
class ProgramExecution:
    stdout: bytes = b""
    exit_status: int = 0
    termination_cause: str = "completed"
    violated_invariants: tuple[str, ...] = ()


class TestVectorBackend(Protocol):
    def compile(
        self,
        *,
        prepared: object,
        target: TestVectorTarget,
        test_driver: bytes,
        compiler_flags: tuple[str, ...],
        wall_clock_limit_ms: int,
    ) -> BuildExecution: ...

    def run_vector(
        self,
        build: BuildExecution,
        vector: TestVectorCase,
        *,
        time_limit_ms: int,
    ) -> ProgramExecution: ...

    def run_stress_schedule(
        self,
        build: BuildExecution,
        stress: StressTestCase,
        *,
        seed: int,
        time_limit_ms: int,
    ) -> ProgramExecution: ...


class ExecutionIndex(Protocol):
    def __call__(self, target: TestVectorTarget) -> bool: ...


@dataclass(frozen=True, slots=True)
class TestVectorServices:
    config: Config
    corpus: Corpus
    repository: CommitRepository
    store: RecordStore
    archive: ArtifactSink
    journal: StartedRunJournal
    environment: EnvironmentPreparer
    backend: TestVectorBackend
    precondition_probes: PreconditionProbes | None = None
    clock: Clock | None = None
    already_executed: ExecutionIndex = field(default=lambda _target: False)
    seed_for_schedule: Callable[[str, int], int] = field(
        default=lambda stress_id, index: abs(hash((stress_id, index))) % (2**31)
    )


def _test_driver(target: TestVectorTarget, repository: CommitRepository) -> tuple[bytes, str]:
    language = target.baseline_language or target.tool
    try:
        item = target.task_version.definition.test_drivers[language]
    except KeyError as error:
        raise ValueError(f"Task has no Test_Driver for {language}") from error
    path = f"corpus/tasks/{target.task_version.task_id}/{item.path}"
    content = repository.read_file(target.task_version.repository_commit, path)
    import hashlib

    digest = hashlib.sha256(content).hexdigest()
    if digest != item.sha256:
        raise ValueError(f"Test_Driver hash mismatch for {item.path}")
    return content, digest


def _compiler_flags(config: Config, target: TestVectorTarget) -> tuple[str, ...]:
    performance = config_mapping(config, "performance")
    values = performance.get("compiler_flags", {})
    if not isinstance(values, Mapping):
        return ()
    key = {
        "spark": "spark_checks_on",
        "verus": "verus_release_overflow",
        "c": "c_baseline",
        "rust": "rust_baseline",
    }[target.baseline_language or target.tool]
    raw = values.get(key, ())
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    return tuple(str(item) for item in raw)


def _required_image(config: Config, target: TestVectorTarget) -> str:
    if target.baseline_language == "c":
        value = config_mapping(config, "images").get("baseline_c")
        if not isinstance(value, str):
            raise ValueError("no pinned C baseline image")
        return value
    if target.baseline_language == "rust":
        return _image(config, "verus")
    return _image(config, target.tool)


def _outcome_mapping(value: TestOutcome) -> dict[str, CanonicalValue]:
    result: dict[str, CanonicalValue] = {
        "test_id": value.test_id,
        "kind": value.kind,
        "outcome": str(value.outcome),
        "flaky": value.flaky,
    }
    observed = value.observed_output
    if isinstance(observed, bytes):
        result["observed_output"] = observed.decode("utf-8", errors="replace")
    elif isinstance(observed, str):
        result["observed_output"] = observed
    causes = tuple(str(item) for item in value.termination_causes)
    if causes:
        result["termination_causes"] = list(causes)
    if value.reason is not None:
        result["reason"] = value.reason
    schedules: list[CanonicalValue] = []
    for item in value.failing_schedules:
        schedules.append(
            {
                "seed": item.seed,
                "violated_invariants": list(item.violated_invariants),
                "termination_cause": item.termination_cause or "not applicable",
            }
        )
    if schedules:
        result["failing_schedules"] = schedules
    return result


def _json_artifact(
    vector_runs: list[dict[str, object]],
    stress_runs: list[dict[str, object]],
    build: BuildExecution,
    driver_hash: str,
) -> bytes:
    return json.dumps(
        {
            "compile_succeeded": build.succeeded,
            "compiler_version": build.compiler_version,
            "compiler_flags": list(build.compiler_flags),
            "test_driver_hash": driver_hash,
            "vector_executions": vector_runs,
            "stress_schedules": stress_runs,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def run_test_vectors(target: TestVectorTarget, *, services: TestVectorServices) -> object:
    """Compile once and execute every applicable test independently."""

    if services.already_executed(target):
        raise ValueError("a Test_Vector execution already exists for this target and vector set")
    clock = services.clock or SystemClock()
    requested_at = clock.now_ms()
    request = RunRequest(
        run_kind="test_vector_execution",
        tool=target.tool,
        task_id=target.task_version.task_id,
        task_version=target.task_version.version,
        participant_id=target.participant_id,
        requested_at_ms=requested_at,
        baseline_language=target.baseline_language,
        repository=services.repository,
    )
    reasons = check(
        request,
        services.config,
        services.corpus,
        probes=services.precondition_probes,
    )
    if reasons:
        return refuse(request, reasons, services.store, now_ms=requested_at)

    run_id = str(uuid7())
    image = _required_image(services.config, target)
    limit = positive_config_int(services.config, "runtime_limits", "test_vector_ms")
    driver, driver_hash = _test_driver(target, services.repository)
    prepared = services.environment.prepare(
        run_id=run_id,
        image_digest=image,
        build_files={"test_driver": driver},
        solution_files=target.source_files,
        measurement_host=True,
    )
    if not prepared.network_disabled_confirmed:
        services.environment.close(prepared)
        return refuse(
            request,
            [RefusalReason("network_isolation", "network could not be disabled")],
            services.store,
            now_ms=clock.now_ms(),
        )

    start = clock.now_ms()
    applied: dict[str, CanonicalValue] = {
        "task_id": target.task_version.task_id,
        "task_version": target.task_version.version,
        "tool": target.tool,
        "solution_version_commit": target.solution_commit or "not applicable",
        "unverified_baseline_revision": target.baseline_revision or "not applicable",
        "participant_id": target.participant_id or "not applicable",
        "study_phase": target.study_phase,
        "condition": "not applicable",
        "referenced_run_record": target.referenced_verification_run or "not applicable",
        "run_level_wall_clock_limit_ms": limit,
        "start_timestamp": start,
        "network_disabled_confirmed": True,
        "container_image_digest": image,
        "test_vector_applicability_key": target.applicability_key,
        "test_driver_hash": driver_hash,
        "corpus_commit": target.task_version.repository_commit,
        "corpus_tree_hash": services.repository.tree_hash(
            target.task_version.repository_commit, "corpus"
        ),
        "config_commit": services.config.repository_commit,
        "config_tree_hash": services.repository.tree_hash(
            services.config.repository_commit, "config"
        ),
        "harness_version": harness_version(),
    }
    services.journal.start(StartedRun(run_id, "test_vector", start, applied))
    try:
        flags = _compiler_flags(services.config, target)
        build = services.backend.compile(
            prepared=prepared,
            target=target,
            test_driver=driver,
            compiler_flags=flags,
            wall_clock_limit_ms=limit,
        )
        vector_runs: list[dict[str, object]] = []
        stress_runs: list[dict[str, object]] = []
        elapsed_limit = False
        if build.succeeded:
            per_test_limit = target.task_version.definition.test_vector_time_limit_ms
            for vector in target.test_vectors:
                if clock.now_ms() - start >= limit:
                    elapsed_limit = True
                    break
                execution = services.backend.run_vector(build, vector, time_limit_ms=per_test_limit)
                cause = execution.termination_cause
                if execution.exit_status != 0 and cause == "completed":
                    cause = "runtime_error"
                vector_runs.append(
                    {
                        "vector_id": vector.vector_id,
                        "observed_output": execution.stdout.decode("utf-8", errors="replace"),
                        "termination_cause": cause,
                    }
                )
            if target.task_version.definition.track == 7 and not elapsed_limit:
                for stress in target.stress_tests:
                    for index in range(stress.schedule_count):
                        if clock.now_ms() - start >= limit:
                            elapsed_limit = True
                            break
                        seed = services.seed_for_schedule(stress.stress_test_id, index)
                        execution = services.backend.run_stress_schedule(
                            build,
                            stress,
                            seed=seed,
                            time_limit_ms=per_test_limit,
                        )
                        cause = execution.termination_cause
                        if execution.exit_status != 0 and cause == "completed":
                            cause = "runtime_error"
                        stress_runs.append(
                            {
                                "stress_test_id": stress.stress_test_id,
                                "seed": seed,
                                "violated_invariants": list(execution.violated_invariants),
                                "termination_cause": cause,
                            }
                        )
                    if elapsed_limit:
                        break

        output = _json_artifact(vector_runs, stress_runs, build, driver_hash)
        end = clock.now_ms()
        raw_timing = json.dumps(
            {"run_start_ms": start, "run_end_ms": end},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        services.archive.store(run_id, "test_vector_output", output)
        services.archive.store(run_id, "compiler_output", build.compiler_output)
        services.archive.store(run_id, "raw_timing", raw_timing)
        stored = ("test_vector_output", "compiler_output", "raw_timing")
        missing = services.archive.missing_expected_kinds(target.tool, "test_vector", stored)
        execution_data: dict[str, object] = {
            "compile_succeeded": build.succeeded,
            "compiler_output_artifact": "compiler_output",
            "compiler_version": build.compiler_version,
            "compiler_flags": build.compiler_flags,
            "test_driver_hash": driver_hash,
            "vector_executions": vector_runs,
            "stress_schedules": stress_runs,
        }
        required_vectors = tuple(
            {
                "id": item.vector_id,
                "expected_output": item.expected_output.decode("utf-8", errors="replace"),
            }
            for item in target.test_vectors
        )
        required_stress = tuple(
            {"id": item.stress_test_id, "invariants": item.invariants}
            for item in target.stress_tests
        )
        outcomes = derive_outcomes(execution_data, required_vectors, required_stress)
        outcome_values = [_outcome_mapping(item) for item in outcomes.outcomes]
        collected: dict[str, CanonicalValue] = {
            "end_timestamp": end,
            "termination_cause": ("wall_clock_limit_exceeded" if elapsed_limit else "completed"),
            "compiler_version": build.compiler_version,
            "compiler_flags": list(build.compiler_flags),
            "compile_succeeded": build.succeeded,
            "test_vector_results": [
                item for item in outcome_values if item["kind"] == "test_vector"
            ],
            "stress_test_results": [
                item for item in outcome_values if item["kind"] == "stress_test"
            ],
            "incompleteness_markers": (
                [{"kind": "artifact-incomplete", "details": list(missing)}] if missing else []
            ),
        }
        record = assemble(
            applied,
            collected,
            run_id=run_id,
            run_kind="test_vector",
            created_at=start,
        )
        append_once(services.store, record)
        services.journal.finish(run_id)
        return record
    finally:
        services.environment.close(prepared)
