"""Participant enrollment and immutable assignment amendments."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.corpus.validate import FieldError
from harness.enrollment.scheme import CounterbalancingScheme, SchemeEntry
from harness.store.auth import AuthContext, Role


class EnrollmentStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...

    def query(
        self, *, record_type: str | None = None, references: str | None = None
    ) -> Sequence[Mapping[str, CanonicalValue]]: ...


@dataclass(frozen=True, slots=True)
class EnrollmentValidationError(ValueError):
    errors: tuple[FieldError, ...]

    def __str__(self) -> str:
        return "invalid enrollment: " + "; ".join(str(error) for error in self.errors)


@dataclass(frozen=True, slots=True)
class AssignmentAmended:
    enrollment_record_id: str
    participant_id: str
    researcher: str
    reason: str


EventSink = Callable[[AssignmentAmended], None]


def _participant_id(participant: Mapping[str, object]) -> object:
    return participant.get("anonymized_id", participant.get("participant_id"))


def _existing_enrollments(
    store: EnrollmentStore, participant_id: object
) -> tuple[Mapping[str, CanonicalValue], ...]:
    return tuple(
        record
        for record in store.query(record_type="enrollment_record")
        if record.get("anonymized_id") == participant_id
    )


def _has_invocation(store: EnrollmentStore, participant_id: object) -> bool:
    return any(
        record.get("participant_id", record.get("anonymized_id")) == participant_id
        for record in store.query(record_type="invocation_record")
    )


def _entry_record(entry: SchemeEntry, version: str) -> dict[str, object]:
    return {
        "version": version,
        "entry_index": entry.entry_index,
        "cell": entry.cell,
        "order_index": entry.order_index,
        "tool_order": list(entry.tool_order),
        "task_set_pair_id": entry.task_set_pair_id,
        "task_set_assignment": dict(entry.task_set_assignment),
    }


def _validate_assignment(
    arm: str,
    tool_assignment: Sequence[str],
    task_assignment: Mapping[str, Sequence[str]],
    task_order: Sequence[str],
    scheme_entry: SchemeEntry | None,
) -> list[FieldError]:
    errors: list[FieldError] = []
    tools = tuple(tool_assignment)
    if not tools:
        errors.append(FieldError("tool_assignment", "Tool assignment is required"))
    if not task_assignment or any(not tasks for tasks in task_assignment.values()):
        errors.append(FieldError("task_assignment", "Task assignment is required for every Tool"))
    assigned = [task for tool in tools for task in task_assignment.get(tool, ())]
    if not task_order:
        errors.append(FieldError("task_order", "Task_Order is required"))
    elif (
        len(task_order) != len(assigned)
        or set(task_order) != set(assigned)
        or len(set(task_order)) != len(task_order)
    ):
        errors.append(
            FieldError(
                "task_order",
                "Task_Order must list every assigned Task exactly once",
                list(task_order),
            )
        )
    if arm == "Expert_Arm" and len(tools) != 1:
        errors.append(
            FieldError("tool_assignment", "Expert_Arm requires exactly one Tool", list(tools))
        )
    if arm == "Novice_Arm":
        if set(tools) != {"spark", "verus"} or len(tools) != 2:
            errors.append(
                FieldError("tool_assignment", "Novice_Arm requires both Tools", list(tools))
            )
        spark_tasks = set(task_assignment.get("spark", ()))
        verus_tasks = set(task_assignment.get("verus", ()))
        overlap = sorted(spark_tasks & verus_tasks)
        if overlap:
            errors.append(
                FieldError("task_assignment", "Novice Task sets must be disjoint", overlap)
            )
        if scheme_entry is None:
            errors.append(FieldError("scheme", "Novice_Arm requires a counterbalancing scheme"))
        else:
            expected = {tool: tuple(tasks) for tool, tasks in scheme_entry.task_assignment}
            actual = {tool: tuple(task_assignment.get(tool, ())) for tool in ("spark", "verus")}
            if actual != expected:
                errors.append(
                    FieldError(
                        "task_assignment",
                        "Novice Task sets must equal the matched pair in the scheme entry",
                        actual,
                    )
                )
            if tuple(task_order) != scheme_entry.task_order:
                errors.append(
                    FieldError(
                        "task_order",
                        "Novice Task_Order must equal the scheme entry",
                        list(task_order),
                    )
                )
    return errors


def enroll(
    participant: Mapping[str, object],
    arm: str,
    store: EnrollmentStore,
    auth: AuthContext,
    *,
    scheme: CounterbalancingScheme | None = None,
    task_assignment: Mapping[str, Sequence[str]] | None = None,
    tool_assignment: Sequence[str] | None = None,
    random_seed: int | None = None,
    training_budget: object | None = None,
    training_hour_tolerance: object | None = None,
    enrollment_timestamp: int | None = None,
    amendment_reason: str | None = None,
    event_sink: EventSink | None = None,
) -> str:
    """Enroll one participant, deriving novice or expert Task_Order as required."""

    errors: list[FieldError] = []
    participant_id = _participant_id(participant)
    if not isinstance(participant_id, str) or not participant_id:
        errors.append(FieldError("anonymized_id", "Participant anonymized ID is required"))
    participant_arm = participant.get("arm")
    if arm not in {"Expert_Arm", "Novice_Arm"} or participant_arm != arm:
        errors.append(FieldError("arm", "Arm must equal the Participant_Record Arm", arm))

    scheme_entry: SchemeEntry | None = None
    expert_seed: int | None = None
    assignments: dict[str, tuple[str, ...]]
    tools: tuple[str, ...]
    task_order: tuple[str, ...]
    if arm == "Novice_Arm":
        if scheme is None:
            errors.append(FieldError("scheme", "Novice_Arm requires a counterbalancing scheme"))
            assignments = {}
            tools = ()
            task_order = ()
        else:
            novice_count = sum(
                1
                for record in store.query(record_type="enrollment_record")
                if record.get("arm") == "Novice_Arm"
            )
            scheme_entry = scheme.entries[novice_count % len(scheme.entries)]
            assignments = {tool: tasks for tool, tasks in scheme_entry.task_assignment}
            tools = scheme_entry.tool_order
            task_order = scheme_entry.task_order
        if training_budget is None:
            errors.append(FieldError("training_budget", "Novice_Arm requires a training budget"))
        if training_hour_tolerance is None:
            errors.append(
                FieldError(
                    "training_hour_tolerance", "Novice_Arm requires a training-hour tolerance"
                )
            )
        if task_assignment is not None:
            assignments = {tool: tuple(tasks) for tool, tasks in task_assignment.items()}
        if tool_assignment is not None:
            tools = tuple(tool_assignment)
    else:
        assignments = (
            {tool: tuple(tasks) for tool, tasks in task_assignment.items()}
            if task_assignment is not None
            else {}
        )
        tools = tuple(tool_assignment) if tool_assignment is not None else tuple(assignments)
        all_tasks = tuple(task for tool in tools for task in assignments.get(tool, ()))
        expert_seed = (
            random_seed if random_seed is not None else random.SystemRandom().randrange(2**63)
        )
        shuffled = list(all_tasks)
        random.Random(expert_seed).shuffle(shuffled)
        task_order = tuple(shuffled)

    errors.extend(_validate_assignment(arm, tools, assignments, task_order, scheme_entry))
    existing = _existing_enrollments(store, participant_id)
    locked = _has_invocation(store, participant_id)
    if existing and locked:
        if not isinstance(amendment_reason, str) or not amendment_reason.strip():
            errors.append(
                FieldError("amendment_reason", "assignment is locked; amendment requires a reason")
            )
        if not auth.has_role(Role.RESEARCHER):
            errors.append(
                FieldError("amendment", "researcher role is required for a locked assignment")
            )
    if errors:
        raise EnrollmentValidationError(tuple(errors))

    timestamp = (
        time.time_ns() // 1_000_000 if enrollment_timestamp is None else enrollment_timestamp
    )
    record: dict[str, object] = {
        "record_type": "enrollment_record",
        "anonymized_id": participant_id,
        "arm": arm,
        "tool_assignment": list(tools),
        "task_assignment": {tool: list(assignments[tool]) for tool in tools},
        "task_order": list(task_order),
        "enrollment_timestamp": timestamp,
    }
    if scheme_entry is not None and scheme is not None:
        record["scheme"] = _entry_record(scheme_entry, scheme.version)
    if expert_seed is not None:
        record["expert_random_seed"] = expert_seed
    if existing:
        record["supersedes"] = existing[-1]["record_id"]
    if locked:
        record["amendment_reason"] = amendment_reason
        record["researcher"] = auth.name
    record_id = store.append(auth, record)
    if locked and event_sink is not None:
        assert isinstance(participant_id, str)
        assert isinstance(amendment_reason, str)
        event_sink(AssignmentAmended(record_id, participant_id, auth.name, amendment_reason))
    return record_id
