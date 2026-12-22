"""Effort_Proxy derivation from immutable Results Store records only."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from itertools import pairwise

from harness.canonical import NOT_AVAILABLE, CanonicalValue
from harness.metrics.outcome import TaskOutcome
from harness.records import BaseRecord, EffortProxyRecord


class EffortNotReached(StrEnum):
    """A target that the Work_Period ended without reaching."""

    VALUE = "not reached"


NOT_REACHED = EffortNotReached.VALUE

# Test seam proving that derivation never consults a Tool adapter. Production
# derivation intentionally ignores this value and reads only the record snapshot.
TOOL_ADAPTER: object | None = None


@dataclass(frozen=True, slots=True)
class EffortRecordHistory:
    """Record snapshot plus the versioned settings needed for derivation."""

    records: tuple[BaseRecord | Mapping[str, object], ...]
    idle_gap_threshold_ms: int
    metric_collector_version: str
    track: int | None = None

    def __post_init__(self) -> None:
        if self.idle_gap_threshold_ms < 0:
            raise ValueError("idle-gap threshold must be non-negative")


def _flat_record(record: BaseRecord | Mapping[str, object]) -> dict[str, object]:
    if isinstance(record, BaseRecord):
        result: dict[str, object] = {
            "record_type": record.RECORD_TYPE,
            "record_id": record.record_id,
            "created_at": record.created_at,
        }
        if record.payload is not None:
            result.update(record.payload)
        for name in getattr(record, "__dataclass_fields__", {}):
            if name in {"payload", "RECORD_TYPE"}:
                continue
            value = getattr(record, name, None)
            if value is not None:
                result[name] = value
        return result
    result = dict(record)
    payload = result.pop("payload", None)
    if isinstance(payload, Mapping):
        result.update(payload)
    return result


def _record_type(record: Mapping[str, object]) -> str:
    return str(record.get("record_type", record.get("type", "")))


def _same_scope(record: Mapping[str, object], participant: str, task: str, tool: str) -> bool:
    participant_value = record.get("participant_id", record.get("participant"))
    task_value = record.get("task_id", record.get("task"))
    tool_value = record.get("tool")
    return (
        participant_value == participant
        and task_value == task
        and str(tool_value).lower() == tool.lower()
    )


def _property_matches(record: Mapping[str, object], property_level: str | None) -> bool:
    if property_level is None:
        return True
    value = record.get("property_level")
    return value is None or str(value).lower() == property_level.lower()


def _int_field(record: Mapping[str, object], *names: str) -> int | None:
    for name in names:
        value = record.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _str_field(record: Mapping[str, object], *names: str) -> str | None:
    for name in names:
        value = record.get(name)
        if isinstance(value, str):
            return value
    return None


def _record_id(record: Mapping[str, object]) -> str:
    return _str_field(record, "record_id", "id") or "not available"


def _task_outcome_is_fully_verified(record: Mapping[str, object]) -> bool:
    value = record.get("task_outcome")
    if isinstance(value, TaskOutcome):
        return value is TaskOutcome.FULLY_VERIFIED
    return str(value).lower() in {
        TaskOutcome.FULLY_VERIFIED.value,
        "fully verified",
    }


def _newest_gate_eligibility(gates: Iterable[Mapping[str, object]], run_id: str) -> bool:
    matching = [
        gate
        for gate in gates
        if _str_field(gate, "run_record", "run_record_id", "references_run") == run_id
    ]
    if not matching:
        return False
    newest = max(
        matching,
        key=lambda gate: (_int_field(gate, "created_at", "timestamp") or -1, _record_id(gate)),
    )
    return newest.get("eligible") is True


def _active_time(
    start: int,
    end: int,
    activity_timestamps: Iterable[int],
    idle_gap_threshold_ms: int,
) -> int:
    calendar = end - start
    if calendar < 0:
        raise ValueError("first fully verified commit precedes the first attempt")
    times = sorted(set(time for time in activity_timestamps if start <= time <= end))
    removed = sum(
        current - previous
        for previous, current in pairwise(times)
        if current - previous > idle_gap_threshold_ms
    )
    return max(0, calendar - removed)


def _canonical_commit_times(
    commits: Iterable[Mapping[str, object]],
) -> tuple[Mapping[str, CanonicalValue], ...]:
    result: list[Mapping[str, CanonicalValue]] = []
    for commit in sorted(
        commits,
        key=lambda item: (
            _int_field(item, "commit_time", "received_at", "timestamp", "created_at") or -1,
            _str_field(item, "commit_hash", "solution_version_commit", "commit") or "",
        ),
    ):
        commit_hash = _str_field(commit, "commit_hash", "solution_version_commit", "commit")
        received = _int_field(commit, "commit_time", "received_at", "timestamp", "created_at")
        vcs = _int_field(commit, "vcs_timestamp", "version_control_timestamp")
        if commit_hash is None or received is None:
            continue
        value: dict[str, CanonicalValue] = {
            "commit": commit_hash,
            "commit_time": received,
            "vcs_timestamp": vcs if vcs is not None else NOT_AVAILABLE,
        }
        result.append(value)
    return tuple(result)


def _deterministic_id(
    participant: str, task: str, tool: str, property_level: str | None, created_at: int
) -> str:
    identity = "\x00".join(
        (participant, task, tool, property_level or "", str(created_at))
    ).encode()
    return f"effort-{sha256(identity).hexdigest()}"


def derive_effort(
    participant: str,
    task: str,
    tool: str,
    property_level: str | None,
    records: EffortRecordHistory | Iterable[BaseRecord | Mapping[str, object]],
) -> EffortProxyRecord:
    """Derive an Effort_Proxy without consulting a Tool adapter or working tree.

    ``records`` is a snapshot of Task_Start_Events, Invocation_Records, commit
    receipts, Verification_Run Run_Records, Gate_Decisions, and Work_Period-end
    records. Supplying :class:`EffortRecordHistory` also pins the idle-gap
    threshold and Metric_Collector version used by the derived record.
    """

    if isinstance(records, EffortRecordHistory):
        source_records = records.records
        idle_gap_threshold_ms = records.idle_gap_threshold_ms
        metric_version = records.metric_collector_version
        track = records.track
    else:
        source_records = tuple(records)
        idle_gap_threshold_ms = 15 * 60 * 1000
        metric_version = "unknown"
        track = None

    all_records = tuple(_flat_record(record) for record in source_records)
    scoped = tuple(record for record in all_records if _same_scope(record, participant, task, tool))
    starts = tuple(record for record in scoped if _record_type(record) == "task_start_event")
    if not starts:
        raise ValueError("Effort_Proxy requires a Task_Start_Event")
    task_start = min(
        starts,
        key=lambda record: (
            _int_field(record, "timestamp", "start_timestamp", "created_at") or -1,
            _record_id(record),
        ),
    )
    start_time = _int_field(task_start, "timestamp", "start_timestamp", "created_at")
    if start_time is None:  # pragma: no cover - ordering key already establishes this
        raise ValueError("Task_Start_Event lacks a timestamp")

    invocations = tuple(
        record
        for record in scoped
        if _record_type(record) == "invocation_record" and _property_matches(record, property_level)
    )
    invocations = tuple(
        sorted(
            invocations,
            key=lambda record: (
                _int_field(record, "start_timestamp", "timestamp", "created_at") or -1,
                _record_id(record),
            ),
        )
    )
    commits = tuple(
        record
        for record in scoped
        if _record_type(record) == "commit_receipt" and _property_matches(record, property_level)
    )
    runs = tuple(
        record
        for record in scoped
        if _record_type(record) == "run_record"
        and str(record.get("run_kind", "")).lower() in {"verification", "verification_run"}
        and str(record.get("condition", "")).lower() in {"primary", "primary_condition"}
        and _property_matches(record, property_level)
    )
    gates = tuple(record for record in all_records if _record_type(record) == "gate_decision")
    work_ends = tuple(
        record
        for record in scoped
        if _record_type(record) == "work_period_end"
        and _property_matches(record, property_level)
        and record.get("is_repair", False) is not True
    )
    work_end = (
        min(
            work_ends,
            key=lambda record: (
                _int_field(record, "end_time", "timestamp", "created_at") or -1,
                _record_id(record),
            ),
        )
        if work_ends
        else None
    )

    commits_by_hash: dict[str, Mapping[str, object]] = {
        commit_hash: commit
        for commit in commits
        if (commit_hash := _str_field(commit, "commit_hash", "solution_version_commit", "commit"))
        is not None
    }
    qualifying: list[tuple[int, str, Mapping[str, object], Mapping[str, object]]] = []
    for verification_run in runs:
        commit_hash = _str_field(
            verification_run, "solution_version_commit", "commit_hash", "commit"
        )
        candidate_run_id = _record_id(verification_run)
        if commit_hash is None or commit_hash not in commits_by_hash:
            continue
        candidate_commit = commits_by_hash[commit_hash]
        commit_time = _int_field(
            candidate_commit, "commit_time", "received_at", "timestamp", "created_at"
        )
        if (
            commit_time is not None
            and _task_outcome_is_fully_verified(verification_run)
            and _newest_gate_eligibility(gates, candidate_run_id)
        ):
            qualifying.append((commit_time, commit_hash, candidate_commit, verification_run))
    first_verified = min(qualifying, key=lambda item: (item[0], item[1])) if qualifying else None

    # Track 3 Functional_Correctness starts at the AoRTE first verified commit.
    if (
        track == 3
        and property_level is not None
        and property_level.lower() in {"functional_correctness", "functional correctness"}
    ):
        aorte_runs = tuple(
            record
            for record in scoped
            if _record_type(record) == "run_record"
            and str(record.get("run_kind", "")).lower() in {"verification", "verification_run"}
            and str(record.get("condition", "")).lower() in {"primary", "primary_condition"}
            and str(record.get("property_level", "")).lower()
            in {"absence_of_runtime_errors", "absence of runtime errors", "aorte"}
        )
        aorte_candidates: list[int] = []
        for aorte_run in aorte_runs:
            commit_hash = _str_field(aorte_run, "solution_version_commit", "commit_hash", "commit")
            aorte_commit: Mapping[str, object] | None = commits_by_hash.get(commit_hash or "")
            if aorte_commit is None:
                # Track-specific commit records may carry a property level and have
                # been excluded above; inspect all scoped commit receipts as well.
                aorte_commit = next(
                    (
                        item
                        for item in scoped
                        if _record_type(item) == "commit_receipt"
                        and _str_field(item, "commit_hash", "solution_version_commit", "commit")
                        == commit_hash
                    ),
                    None,
                )
            commit_time = (
                _int_field(aorte_commit, "commit_time", "received_at", "timestamp", "created_at")
                if aorte_commit is not None
                else None
            )
            if (
                commit_time is not None
                and _task_outcome_is_fully_verified(aorte_run)
                and _newest_gate_eligibility(gates, _record_id(aorte_run))
            ):
                aorte_candidates.append(commit_time)
        if aorte_candidates:
            start_time = min(aorte_candidates)

    invocation_times = {
        _record_id(invocation): _int_field(invocation, "start_timestamp", "timestamp", "created_at")
        for invocation in invocations
    }
    if any(value is None for value in invocation_times.values()):
        raise ValueError("Invocation_Record lacks a timestamp")
    typed_invocation_times = {
        key: int(value) for key, value in invocation_times.items() if value is not None
    }

    if first_verified is not None:
        commit_time, commit_hash, selected_commit, selected_run = first_verified
        counted = tuple(
            invocation
            for invocation in invocations
            if typed_invocation_times[_record_id(invocation)] <= commit_time
        )
        post = tuple(
            invocation
            for invocation in invocations
            if typed_invocation_times[_record_id(invocation)] > commit_time
        )
        previous_hash: str | None = None
        iterations = 0
        for invocation in counted:
            source_hash = _str_field(
                invocation, "checked_source_hash", "source_hash", "content_hash"
            )
            if source_hash is None:
                raise ValueError("Invocation_Record lacks checked_source_hash")
            if previous_hash is None or source_hash != previous_hash:
                iterations += 1
            previous_hash = source_hash
        commit_activity = [
            time
            for item in commits
            if (time := _int_field(item, "commit_time", "received_at", "timestamp", "created_at"))
            is not None
            and time <= commit_time
        ]
        active_time = _active_time(
            start_time,
            commit_time,
            [*(typed_invocation_times[_record_id(item)] for item in counted), *commit_activity],
            idle_gap_threshold_ms,
        )
        first_commit: str = commit_hash
        selected_run_id: str | None = _record_id(selected_run)
        commit_time_value: int | str = commit_time
        vcs_value = _int_field(selected_commit, "vcs_timestamp", "version_control_timestamp")
        vcs_timestamp: int | str = vcs_value if vcs_value is not None else NOT_AVAILABLE
        counted_timestamps = tuple(typed_invocation_times[_record_id(item)] for item in counted)
        calendar_time: int | str = commit_time - start_time
        active_time_value: int | str = active_time
        iterations_value: int | str = iterations
        elapsed_to_last: int | str = NOT_AVAILABLE
        post_ids = tuple(_record_id(item) for item in post)
    else:
        counted = invocations
        first_commit = NOT_REACHED
        selected_run_id = None
        commit_time_value = NOT_REACHED
        vcs_timestamp = NOT_REACHED
        counted_timestamps = tuple(typed_invocation_times[_record_id(item)] for item in counted)
        calendar_time = NOT_REACHED
        active_time_value = NOT_REACHED
        iterations_value = NOT_REACHED
        elapsed_to_last = (
            max(0, counted_timestamps[-1] - start_time) if counted_timestamps else NOT_AVAILABLE
        )
        post_ids = ()

    created_at_candidates = [
        value
        for record in all_records
        if (value := _int_field(record, "created_at", "timestamp", "end_time")) is not None
    ]
    created_at = max(created_at_candidates, default=start_time)
    if work_end is not None:
        end_value = _int_field(work_end, "end_time", "timestamp", "created_at")
        work_end_time: int | str = end_value if end_value is not None else NOT_AVAILABLE
    else:
        work_end_time = NOT_AVAILABLE
    work_end_cause = (
        _str_field(work_end, "cause", "end_cause") if work_end is not None else None
    ) or NOT_AVAILABLE

    return EffortProxyRecord(
        record_id=_deterministic_id(participant, task, tool, property_level, created_at),
        created_at=created_at,
        participant_id=participant,
        task_id=task,
        tool=tool,
        property_level=property_level,
        first_fully_verified_commit=first_commit,
        verification_run_id=selected_run_id,
        task_start_event_id=_record_id(task_start),
        first_attempt_timestamp=start_time,
        commit_time=commit_time_value,
        commit_vcs_timestamp=vcs_timestamp,
        invocations_counted=len(counted),
        counted_invocation_timestamps=counted_timestamps,
        iterations=iterations_value,
        calendar_time_ms=calendar_time,
        active_time_ms=active_time_value,
        elapsed_to_last_invocation_ms=elapsed_to_last,
        post_verification_invocations=post_ids,
        work_period_end_time=work_end_time,
        work_period_end_cause=work_end_cause,
        commit_timestamps=_canonical_commit_times(commits),
        metric_collector_version=metric_version,
    )
