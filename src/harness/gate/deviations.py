"""Record-only Protocol_Deviation detectors for participant protocol events."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast

from harness.canonical import CanonicalValue
from harness.enrollment.enroll import AssignmentAmended
from harness.manual.participants import AmendmentStored
from harness.store.auth import AuthContext


class DeviationStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True)
class Deviation:
    kind: str
    references: Mapping[str, CanonicalValue]
    applies_to_future_records: bool

    def as_record(self) -> dict[str, object]:
        return {
            "record_type": "protocol_deviation",
            "deviation_kind": self.kind,
            "references": dict(self.references),
            "scope": {
                "applies_to_future_records_of_same_participant_task": self.applies_to_future_records
            },
        }


def unlogged_commit(
    commit: Mapping[str, object], invocations: Sequence[Mapping[str, object]]
) -> Deviation | None:
    source_hash = commit.get("source_hash")
    matched = any(
        invocation.get("participant_id") == commit.get("participant_id")
        and invocation.get("task_id") == commit.get("task_id")
        and invocation.get("tool") == commit.get("tool")
        and invocation.get("checked_source_hash") == source_hash
        for invocation in invocations
    )
    if matched:
        return None
    return Deviation(
        "unlogged_work",
        {
            "participant_id": str(commit.get("participant_id")),
            "task_id": str(commit.get("task_id")),
            "tool": str(commit.get("tool")),
            "commit": str(commit.get("commit", commit.get("solution_version_commit"))),
        },
        False,
    )


def unlogged_work_at_end(
    work_period: Mapping[str, object],
    commits: Sequence[Mapping[str, object]],
    invocations: Sequence[Mapping[str, object]],
) -> tuple[Deviation, ...]:
    return tuple(
        deviation
        for commit in commits
        if (deviation := unlogged_commit(commit, invocations)) is not None
    )


def participant_amendment(event: AmendmentStored) -> Deviation:
    return Deviation(
        "participant_record_amendment",
        {
            "participant_id": event.participant_id,
            "amendment": event.amendment_record_id,
            "researcher": event.researcher,
            "reason": event.reason,
        },
        True,
    )


def assignment_amendment(event: AssignmentAmended) -> Deviation:
    return Deviation(
        "assignment_amendment",
        {
            "participant_id": event.participant_id,
            "amendment": event.enrollment_record_id,
            "researcher": event.researcher,
            "reason": event.reason,
        },
        True,
    )


def counterbalancing_mismatch(enrollment: Mapping[str, object]) -> Deviation | None:
    scheme = enrollment.get("scheme")
    if not isinstance(scheme, Mapping):
        return None
    expected = scheme.get("task_order")
    if expected is None:
        assignment = scheme.get("task_set_assignment")
        tool_order = scheme.get("tool_order", ())
        if isinstance(assignment, Mapping) and isinstance(tool_order, Sequence):
            expected = [task for tool in tool_order for task in assignment.get(tool, ())]
    recorded = enrollment.get("task_order")
    if expected == recorded:
        return None
    return Deviation(
        "counterbalancing_mismatch",
        {
            "participant_id": str(enrollment.get("anonymized_id")),
            "recorded_task_order": list(recorded) if isinstance(recorded, Sequence) else [],
            "scheme_task_order": list(expected) if isinstance(expected, Sequence) else [],
        },
        True,
    )


def out_of_order_start(
    event: Mapping[str, object],
    enrollment: Mapping[str, object],
    ended_tasks: Sequence[str],
) -> Deviation | None:
    order = enrollment.get("task_order", ())
    if not isinstance(order, Sequence) or isinstance(order, (str, bytes)):
        return None
    task_id = event.get("task_id")
    try:
        position = list(order).index(task_id)
    except ValueError:
        return None
    missing = [str(task) for task in order[:position] if task not in ended_tasks]
    if not missing:
        return None
    return Deviation(
        "work_out_of_task_order",
        {
            "participant_id": str(event.get("participant_id")),
            "task_id": str(task_id),
            "earlier_unfinished_tasks": cast(list[CanonicalValue], missing),
        },
        True,
    )


def unequal_training(
    participant: Mapping[str, object], budget: int, tolerance: str | int
) -> Deviation | None:
    if participant.get("arm") != "Novice_Arm":
        return None
    training = participant.get("training_hours", {})
    if not isinstance(training, Mapping):
        training = {}
    try:
        fraction = float(tolerance)
    except (TypeError, ValueError):
        fraction = 0.0
    allowed = budget * fraction
    spark = training.get("spark", participant.get("spark_training_hours"))
    verus = training.get("verus", participant.get("verus_training_hours"))
    if all(isinstance(value, (int, str)) for value in (spark, verus)) and (
        abs(float(spark) - budget) <= allowed and abs(float(verus) - budget) <= allowed
    ):
        return None
    return Deviation(
        "unequal_training",
        {
            "participant_id": str(participant.get("anonymized_id")),
            "spark_training_hours": str(spark),
            "verus_training_hours": str(verus),
            "training_budget": budget,
            "tolerance": str(tolerance),
        },
        True,
    )


def invalid_invocation(
    invocation: Mapping[str, object], enrollment: Mapping[str, object] | None
) -> Deviation | None:
    cause: str | None = None
    invocation_start = invocation.get("start_timestamp")
    enrollment_start = enrollment.get("enrollment_timestamp") if enrollment is not None else None
    if enrollment is None:
        cause = "participant has no enrollment"
    elif (
        isinstance(invocation_start, int)
        and isinstance(enrollment_start, int)
        and invocation_start < enrollment_start
    ):
        cause = "invocation predates enrollment"
    elif enrollment is not None:
        assignment = enrollment.get("task_assignment", {})
        tool = invocation.get("tool")
        tasks = assignment.get(tool, ()) if isinstance(assignment, Mapping) else ()
        if invocation.get("task_id") not in tasks:
            cause = "Task is outside assignment"
    if cause is None:
        return None
    return Deviation(
        "unassigned_work",
        {
            "participant_id": str(invocation.get("participant_id")),
            "task_id": str(invocation.get("task_id")),
            "tool": str(invocation.get("tool")),
            "invocation_record": str(invocation.get("record_id")),
            "cause": cause,
        },
        True,
    )


def reopened_closed_task(
    record: Mapping[str, object], work_period_end: Mapping[str, object] | None
) -> Deviation | None:
    if work_period_end is None or record.get("is_repair") is True:
        return None
    timestamp = record.get("start_timestamp", record.get("created_at"))
    end_time = work_period_end.get("end_time")
    if not isinstance(timestamp, int) or not isinstance(end_time, int) or timestamp <= end_time:
        return None
    return Deviation(
        "reopened_closed_task",
        {
            "participant_id": str(record.get("participant_id")),
            "task_id": str(record.get("task_id")),
            "tool": str(record.get("tool")),
            "record": str(record.get("record_id", record.get("solution_version_commit"))),
        },
        False,
    )


def append_deviations(
    store: DeviationStore, auth: AuthContext, deviations: Sequence[Deviation]
) -> tuple[str, ...]:
    return tuple(store.append(auth, deviation.as_record()) for deviation in deviations)
