"""Frozen dataclasses for every Results Store record and nested value type."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import ClassVar

from harness.canonical import CanonicalValue


@dataclass(frozen=True, slots=True, kw_only=True)
class BaseRecord:
    """Common immutable envelope for a hash-chained record."""

    RECORD_TYPE: ClassVar[str] = "base_record"

    record_id: str
    created_at: int
    schema_version: int = 1
    record_hash: str | None = None
    prev_hash: str | None = None
    payload: Mapping[str, CanonicalValue] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProofGoalRecord:
    tool: str
    file: str
    line: int | str
    enclosing_unit: str
    check_kind: str
    position_ordinal: int | str
    goal_category: str
    goal_outcome: str | None = None
    unmapped_status: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Occurrence:
    kind: str
    file: str
    line: int
    enclosing_unit: str
    span_first_line: int | None = None
    span_last_line: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "run_record"
    run_kind: str
    run_record_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class InvocationRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "invocation_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class EnrollmentRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "enrollment_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskStartEvent(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "task_start_event"


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkPeriodEnd(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "work_period_end"


@dataclass(frozen=True, slots=True, kw_only=True)
class RefusalEntry(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "refusal_entry"


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangeRequestApplication(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "change_request_application"


@dataclass(frozen=True, slots=True, kw_only=True)
class CommitReceipt(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "commit_receipt"


@dataclass(frozen=True, slots=True, kw_only=True)
class JobEvent(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "job_event"


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpressibilityJudgment(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "expressibility_judgment"


@dataclass(frozen=True, slots=True, kw_only=True)
class EquivalenceSignOff(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "equivalence_sign_off"


@dataclass(frozen=True, slots=True, kw_only=True)
class ParticipantRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "participant_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class GateDecision(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "gate_decision"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProtocolDeviation(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "protocol_deviation"


@dataclass(frozen=True, slots=True, kw_only=True)
class DerivedMetricRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "derived_metric_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class StabilityDerivedRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "stability_derived_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairMetricRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "repair_metric_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class EffortProxyRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "effort_proxy_record"

    participant_id: str
    task_id: str
    tool: str
    property_level: str | None
    first_fully_verified_commit: str
    verification_run_id: str | None
    task_start_event_id: str
    first_attempt_timestamp: int
    commit_time: int | str
    commit_vcs_timestamp: int | str
    invocations_counted: int
    counted_invocation_timestamps: tuple[int, ...]
    iterations: int | str
    calendar_time_ms: int | str
    active_time_ms: int | str
    elapsed_to_last_invocation_ms: int | str
    post_verification_invocations: tuple[str, ...]
    work_period_end_time: int | str
    work_period_end_cause: str
    commit_timestamps: tuple[Mapping[str, CanonicalValue], ...]
    metric_collector_version: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CorrectionRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "correction_record"
    supersedes: str
    content: Mapping[str, CanonicalValue]
    reason: str
    steward_name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SupersessionRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "supersession_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReEvaluationRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "re_evaluation_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class ComparisonRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "comparison_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "audit_record"
    requester_name: str
    target_id: str
    operation: str
    time: int
    detail: Mapping[str, CanonicalValue] | str


@dataclass(frozen=True, slots=True, kw_only=True)
class MutationNotRunRecord(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "mutation_not_run_record"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovedConfigurationLogEntry(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "approved_configuration_log_entry"


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedChainHead(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "signed_chain_head"
    head_record_id: str
    head_record_hash: str
    signature: str
    signer_key_id: str
    time: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceSolutionVersion(BaseRecord):
    RECORD_TYPE: ClassVar[str] = "reference_solution_version"


RECORD_CLASSES: dict[str, type[BaseRecord]] = {
    record_class.RECORD_TYPE: record_class
    for record_class in (
        RunRecord,
        InvocationRecord,
        EnrollmentRecord,
        TaskStartEvent,
        WorkPeriodEnd,
        RefusalEntry,
        ChangeRequestApplication,
        CommitReceipt,
        JobEvent,
        ExpressibilityJudgment,
        EquivalenceSignOff,
        ParticipantRecord,
        GateDecision,
        ProtocolDeviation,
        DerivedMetricRecord,
        StabilityDerivedRecord,
        RepairMetricRecord,
        EffortProxyRecord,
        CorrectionRecord,
        SupersessionRecord,
        ReEvaluationRecord,
        ComparisonRecord,
        AuditRecord,
        MutationNotRunRecord,
        ApprovedConfigurationLogEntry,
        SignedChainHead,
        ReferenceSolutionVersion,
    )
}


def record_to_dict(record: BaseRecord) -> dict[str, CanonicalValue]:
    """Convert a record dataclass into its canonical mapping representation."""

    result: dict[str, CanonicalValue] = {}
    if record.payload is not None:
        result.update(record.payload)
    result["record_type"] = record.RECORD_TYPE
    for item in fields(record):
        if item.name == "payload":
            continue
        value = getattr(record, item.name)
        if value is not None:
            result[item.name] = value
    return result
