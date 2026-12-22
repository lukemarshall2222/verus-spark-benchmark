"""Participant Tool invocation execution and bounded evidence recording."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, cast

from harness.canonical import NOT_AVAILABLE, CanonicalValue
from harness.config.model import Config
from harness.corpus.model import AcceptedTaskVersion, Corpus
from harness.ids import uuid7
from harness.records import InvocationRecord, record_to_dict
from harness.runner.assemble import TerminationFacts, termination_cause
from harness.runner.execution import (
    Clock,
    RecordStore,
    SystemClock,
    VerificationExecution,
    config_mapping,
    positive_config_int,
    source_content_hash,
)
from harness.runner.preconditions import PreconditionProbes, RunRequest, check, refuse
from harness.runner.verification import CommitRepository, _image, _settings, _solver_set


class InvocationBackend(Protocol):
    def execute_invocation(
        self,
        *,
        tool: str,
        workdir: str,
        source_files: Mapping[str, bytes],
        settings: Mapping[str, object],
        solver_set: tuple[str, ...],
        limit_ms: int,
    ) -> VerificationExecution: ...


@dataclass(frozen=True, slots=True)
class ParticipantInvocationServices:
    config: Config
    corpus: Corpus
    repository: CommitRepository
    store: RecordStore
    backend: InvocationBackend
    source_files: Mapping[str, bytes]
    precondition_probes: PreconditionProbes | None = None
    clock: Clock | None = None


def _summary_limit(config: Config) -> int:
    value = config_mapping(config, "participant_invocations").get("output_summary_max_chars", 4096)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("participant_invocations.output_summary_max_chars must be positive")
    return value


def _bounded_summary(stdout: bytes, stderr: bytes, limit: int) -> str:
    text = (stdout + (b"\n" if stdout and stderr else b"") + stderr).decode(
        "utf-8", errors="replace"
    )
    return text[:limit]


def _participant_phase(config: Config, participant: str) -> str:
    phases = config_mapping(config, "study_phases")
    participants = phases.get("participants", {})
    if not isinstance(participants, Mapping):
        raise ValueError(f"Participant {participant} has no Study_Phase")
    value = participants.get(participant)
    values = tuple(value) if isinstance(value, (list, tuple)) else (value,)
    matches = tuple(str(item) for item in values if item in {"pilot", "main"})
    if len(matches) != 1:
        raise ValueError(f"Participant {participant} does not have exactly one Study_Phase")
    return matches[0]


def run_participant_invocation(
    participant: str,
    task_v: AcceptedTaskVersion,
    tool: str,
    workdir: str,
    *,
    services: ParticipantInvocationServices,
) -> object:
    """Run one interactive invocation without hardware checks or artifact storage."""

    clock = services.clock or SystemClock()
    requested_at = clock.now_ms()
    request = RunRequest(
        run_kind="participant_invocation",
        tool=tool,
        task_id=task_v.task_id,
        task_version=task_v.version,
        condition="primary",
        participant_id=participant,
        requested_at_ms=requested_at,
        participant_invocation=True,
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

    settings = _settings(task_v, tool, "primary", services.repository, task_v.repository_commit)
    solver_set = _solver_set(services.config, tool, "primary")
    limit = positive_config_int(services.config, "runtime_limits", "participant_invocation_ms")
    _image(services.config, tool)  # Preconditions verified the exact pinned digest.
    study_phase = _participant_phase(services.config, participant)
    start = clock.now_ms()
    execution = services.backend.execute_invocation(
        tool=tool,
        workdir=workdir,
        source_files=services.source_files,
        settings=settings,
        solver_set=solver_set,
        limit_ms=limit,
    )
    base_cause = termination_cause(
        TerminationFacts(
            execution.runner_interrupted,
            execution.wall_clock_exceeded,
            execution.signaled,
            execution.result.exit_status,
            execution.result.exit_class,
        )
    )
    cause = "invocation_limit_exceeded" if execution.wall_clock_exceeded else base_cause
    end = clock.now_ms()
    outcome: CanonicalValue = NOT_AVAILABLE
    if execution.reported_goal_count is not None:
        outcome = (
            "fully_verified"
            if execution.result.exit_class == "success" and cause == "completed"
            else "partially_verified"
        )
    payload: dict[str, CanonicalValue] = {
        "participant_id": participant,
        "task_id": task_v.task_id,
        "task_version": task_v.version,
        "tool": tool,
        "condition": "primary",
        "study_phase": study_phase,
        "start_timestamp": start,
        "end_timestamp": end,
        "termination_cause": cause,
        "checked_source_hash": source_content_hash(services.source_files),
        "task_outcome": outcome,
        "tool_exit_status": execution.result.exit_status,
        "exit_status_class": execution.result.exit_class,
        "wall_clock_ms": max(0, end - start),
        "output_summary": _bounded_summary(
            execution.result.stdout,
            execution.result.stderr,
            _summary_limit(services.config),
        ),
    }
    record = InvocationRecord(
        record_id=str(uuid7()),
        created_at=start,
        payload=payload,
    )
    services.store.append(cast(Mapping[str, object], record_to_dict(record)))
    return record
