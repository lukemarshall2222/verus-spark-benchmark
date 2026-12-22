"""Verification_Run execution and one-shot record assembly."""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast

from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.corpus.model import AcceptedTaskVersion, Corpus
from harness.ids import uuid7
from harness.metrics.collect import SolutionInputs
from harness.records import RunRecord
from harness.runner.assemble import (
    TerminationFacts,
    append_once,
    assemble,
    goal_results_state,
    termination_cause,
)
from harness.runner.execution import (
    ArtifactSink,
    Clock,
    EnvironmentPreparer,
    MetricCollector,
    RecordStore,
    SystemClock,
    VerificationBackend,
    artifact_bytes,
    canonical_mapping,
    config_mapping,
    flatten_artifacts,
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
from harness.version import harness_version


class CommitRepository(Protocol):
    def read_file(self, commit: str, path: str) -> bytes: ...

    def tree_hash(self, commit: str, directory: str) -> str: ...

    def uncommitted_changes(self, directory: str) -> tuple[str, ...]: ...


@dataclass(frozen=True, slots=True)
class VerificationRunServices:
    config: Config
    corpus: Corpus
    repository: CommitRepository
    store: RecordStore
    archive: ArtifactSink
    journal: StartedRunJournal
    environment: EnvironmentPreparer
    backend: VerificationBackend
    metric_collector: MetricCollector
    solution_files: Mapping[str, bytes]
    solution_inputs: SolutionInputs
    participant_id: str | None = None
    property_level: str | None = None
    precondition_probes: PreconditionProbes | None = None
    clock: Clock | None = None
    archive_queries: bool | None = None
    work_period_kind: str = "task"
    single_tool: bool = False
    paired_condition_callback: Callable[[RunRecord], None] | None = None


def _task_path(task: AcceptedTaskVersion, relative: str) -> str:
    return f"corpus/tasks/{task.task_id}/{relative.lstrip('/')}"


def _settings(
    task: AcceptedTaskVersion,
    tool: str,
    condition: str,
    repository: CommitRepository,
    corpus_commit: str,
) -> Mapping[str, object]:
    try:
        relative = task.definition.prover_settings[tool][condition]
    except KeyError as error:
        raise ValueError(
            f"Task {task.task_id} version {task.version}, Tool {tool}, "
            f"Condition {condition} lacks declared Prover_Settings"
        ) from error
    value = tomllib.loads(repository.read_file(corpus_commit, _task_path(task, relative)).decode())
    return cast(Mapping[str, object], value)


def _build_files(
    task: AcceptedTaskVersion,
    tool: str,
    repository: CommitRepository,
    corpus_commit: str,
) -> tuple[dict[str, bytes], dict[str, str]]:
    contents: dict[str, bytes] = {}
    hashes: dict[str, str] = {}
    for item in task.definition.build_files.get(tool, ()):
        path = _task_path(task, item.path)
        content = repository.read_file(corpus_commit, path)
        digest = hashlib.sha256(content).hexdigest()
        if digest != item.sha256:
            raise ValueError(f"Build_File hash mismatch for {item.path}")
        contents[item.path] = content
        hashes[item.path] = digest
    return contents, hashes


def _solver_set(config: Config, tool: str, condition: str) -> tuple[str, ...]:
    root = config_mapping(config, "solver_sets")
    values = root.get(tool, {})
    if not isinstance(values, Mapping):
        return ()
    selected = values.get(condition, ())
    if not isinstance(selected, Sequence) or isinstance(selected, (str, bytes)):
        return ()
    return tuple(str(item) for item in selected)


def _image(config: Config, tool: str) -> str:
    value = config_mapping(config, "images").get(tool)
    if not isinstance(value, str) or not value:
        raise ValueError(f"no pinned image for {tool}")
    return value


def _archive_queries(config: Config, explicit: bool | None) -> bool:
    if explicit is not None:
        return explicit
    return config_mapping(config, "query_archiving").get("scope") == "all_scored_commits"


def _task_outcome(metrics: Mapping[str, CanonicalValue]) -> CanonicalValue:
    value = metrics.get("task_outcome")
    if isinstance(value, dict):
        outcome = value.get("outcome")
        return "unset" if outcome is None else outcome
    return value if value is not None else "not available"


def _marker_payload(
    metrics: dict[str, CanonicalValue], missing_artifacts: tuple[str, ...]
) -> tuple[list[CanonicalValue], dict[str, CanonicalValue]]:
    raw = metrics.get("markers", {})
    markers = dict(raw) if isinstance(raw, dict) else {}
    if missing_artifacts:
        markers["artifact"] = list(missing_artifacts)
    present: list[CanonicalValue] = []
    names = {
        "outcome": "outcome-incomplete",
        "timing": "timing-incomplete",
        "line_count": "line-count-incomplete",
        "escape_hatch": "escape-hatch-incomplete",
        "environment": "environment-incomplete",
        "artifact": "artifact-incomplete",
    }
    for key, name in names.items():
        details = markers.get(key)
        if isinstance(details, list) and details:
            present.append({"kind": name, "details": details})
    return present, markers


def run_verification(
    task_v: AcceptedTaskVersion,
    tool: str,
    condition: str,
    solution_commit: str,
    corpus_commit: str,
    cfg_commit: str,
    study_phase: str,
    *,
    services: VerificationRunServices,
) -> object:
    """Execute one Verification_Run and append exactly one Run_Record."""

    clock = services.clock or SystemClock()
    requested_at = clock.now_ms()
    request = RunRequest(
        run_kind="verification_run",
        tool=tool,
        task_id=task_v.task_id,
        task_version=task_v.version,
        condition=condition,
        participant_id=services.participant_id,
        requested_at_ms=requested_at,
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

    settings = _settings(task_v, tool, condition, services.repository, corpus_commit)
    build_files, build_hashes = _build_files(task_v, tool, services.repository, corpus_commit)
    solver_set = _solver_set(services.config, tool, condition)
    image = _image(services.config, tool)
    limit = positive_config_int(services.config, "runtime_limits", "verification_run_ms")
    run_id = str(uuid7())
    prepared = services.environment.prepare(
        run_id=run_id,
        image_digest=image,
        build_files=build_files,
        solution_files=services.solution_files,
        measurement_host=True,
    )
    if not prepared.network_disabled_confirmed:
        services.environment.close(prepared)
        reason = RefusalReason("network_isolation", "network could not be disabled")
        return refuse(request, [reason], services.store, now_ms=clock.now_ms())
    if not prepared.object_directory_empty:
        services.environment.close(prepared)
        reason = RefusalReason(
            "object_directory_not_empty",
            "Verification_Run object directory is not empty",
        )
        return refuse(request, [reason], services.store, now_ms=clock.now_ms())

    start = clock.now_ms()
    applied: dict[str, CanonicalValue] = {
        "task_id": task_v.task_id,
        "task_version": task_v.version,
        "tool": tool,
        "solution_version_commit": solution_commit,
        "unverified_baseline_revision": "not applicable",
        "participant_id": services.participant_id or "not applicable",
        "property_level": services.property_level or "not applicable",
        "study_phase": study_phase,
        "single_tool": services.single_tool,
        "condition": condition,
        "referenced_run_record": "not applicable",
        "run_level_wall_clock_limit_ms": limit,
        "network_disabled_confirmed": True,
        "core_count": services.config.verification_core_count,
        "start_timestamp": start,
        "applied_prover_settings": cast(CanonicalValue, dict(settings)),
        "solver_set": list(solver_set),
        "build_file_hashes": cast(CanonicalValue, build_hashes),
        "container_image_digest": image,
        "corpus_commit": corpus_commit,
        "corpus_tree_hash": services.repository.tree_hash(corpus_commit, "corpus"),
        "config_commit": cfg_commit,
        "config_tree_hash": services.repository.tree_hash(cfg_commit, "config"),
        "harness_version": harness_version(),
    }
    services.journal.start(StartedRun(run_id, "verification", start, applied))

    try:
        execution = services.backend.execute(
            prepared=prepared,
            settings=settings,
            solver_set=solver_set,
            cores=services.config.verification_core_count,
            condition=condition,
            archive_queries=_archive_queries(services.config, services.archive_queries),
            wall_clock_limit_ms=limit,
        )
        cause = termination_cause(
            TerminationFacts(
                execution.runner_interrupted,
                execution.wall_clock_exceeded,
                execution.signaled,
                execution.result.exit_status,
                execution.result.exit_class,
            )
        )
        goal_state = goal_results_state(execution.reported_goal_count, cause)
        effective = services.backend.effective_settings(prepared.workdir)
        versions = services.backend.versions(image)
        query_artifacts = services.backend.captured_queries(execution.result)
        artifacts = artifact_bytes(
            execution.result,
            raw_timing=execution.raw_timing,
            extra=query_artifacts,
        )
        stored_kinds: list[str] = []
        for kind, data in flatten_artifacts(artifacts):
            services.archive.store(run_id, kind, data)
            stored_kinds.append(kind)

        metrics_value = services.metric_collector(
            artifacts,
            services.solution_inputs,
            services.config,
            tool,
            cause,
            solver_set,
        )
        metrics = canonical_mapping(metrics_value)
        missing = services.archive.missing_expected_kinds(tool, "verification", tuple(stored_kinds))
        marker_list, markers = _marker_payload(metrics, missing)
        metrics["markers"] = markers
        end = clock.now_ms()
        collected: dict[str, CanonicalValue] = {
            "end_timestamp": end,
            "termination_cause": cause,
            "abnormal_detail": (
                execution.signaled
                if execution.signaled is not None
                else (
                    execution.result.exit_status
                    if cause == "abnormal_termination"
                    else "not applicable"
                )
            ),
            "tool_exit_status": execution.result.exit_status,
            "exit_status_class": execution.result.exit_class,
            "goal_results_state": goal_state,
            "effective_prover_settings": cast(CanonicalValue, dict(effective)),
            "tool_version": versions.tool_version,
            "compiler_versions": cast(CanonicalValue, dict(versions.compiler_versions)),
            "solver_versions": cast(CanonicalValue, dict(versions.solver_versions)),
            "task_outcome": _task_outcome(metrics),
            "metrics": metrics,
            "incompleteness_markers": marker_list,
            "metric_collector_version": str(metrics.get("metric_collector_version", "unknown")),
            "corpus_tree_hash_at_end": services.repository.tree_hash(corpus_commit, "corpus"),
            "config_tree_hash_at_end": services.repository.tree_hash(cfg_commit, "config"),
        }
        if condition == "z3_only":
            from harness.runner.conditions import z3_versions

            collected.update(z3_versions(services.config, versions.solver_versions))
        record = assemble(
            applied,
            collected,
            run_id=run_id,
            run_kind="verification",
            created_at=start,
        )
        append_once(services.store, record)
        services.journal.finish(run_id)
        if (
            services.paired_condition_callback is not None
            and tool == "spark"
            and condition == "primary"
            and services.work_period_kind == "task"
        ):
            services.paired_condition_callback(record)
        return record
    finally:
        services.environment.close(prepared)
