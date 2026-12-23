"""Scheduler job kinds and immutable policy derived from the design."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from harness.canonical import CanonicalValue


class JobPriority(IntEnum):
    """Exact design priority, where one is highest."""

    ACTIVE_WORK_PERIOD = 1
    Z3_ONLY = 2
    DERIVED = 3
    PERFORMANCE = 4
    CHANGE_REQUEST = 5
    REPRODUCTION = 6


class JobKind(StrEnum):
    PRIMARY_VERIFICATION = "primary_verification"
    TEST_VECTOR = "test_vector"
    PRE_REPAIR_VERIFICATION = "pre_repair_verification"
    REPAIR_VERIFICATION = "repair_verification"
    Z3_ONLY_VERIFICATION = "z3_only_verification"
    QUERY_ARCHIVING_VERIFICATION = "query_archiving_verification"
    SOURCE_MUTATION = "source_mutation"
    QUERY_MUTATION = "query_mutation"
    SOLVER_VERSION_CHANGE = "solver_version_change"
    PERFORMANCE_BATCH = "performance_batch"
    APPLY_CHANGE_REQUEST = "apply_change_request"
    REPRODUCTION = "reproduction"


_PRIORITY: dict[JobKind, JobPriority] = {
    JobKind.PRIMARY_VERIFICATION: JobPriority.ACTIVE_WORK_PERIOD,
    JobKind.TEST_VECTOR: JobPriority.ACTIVE_WORK_PERIOD,
    JobKind.PRE_REPAIR_VERIFICATION: JobPriority.ACTIVE_WORK_PERIOD,
    JobKind.REPAIR_VERIFICATION: JobPriority.ACTIVE_WORK_PERIOD,
    JobKind.Z3_ONLY_VERIFICATION: JobPriority.Z3_ONLY,
    JobKind.QUERY_ARCHIVING_VERIFICATION: JobPriority.DERIVED,
    JobKind.SOURCE_MUTATION: JobPriority.DERIVED,
    JobKind.QUERY_MUTATION: JobPriority.DERIVED,
    JobKind.SOLVER_VERSION_CHANGE: JobPriority.DERIVED,
    JobKind.PERFORMANCE_BATCH: JobPriority.PERFORMANCE,
    JobKind.APPLY_CHANGE_REQUEST: JobPriority.CHANGE_REQUEST,
    JobKind.REPRODUCTION: JobPriority.REPRODUCTION,
}

# A scored run is never automatically retried. The two operational kinds below
# may be explicitly requeued only after an abandoned attempt produced no record.
_REQUEUEABLE = frozenset({JobKind.APPLY_CHANGE_REQUEST, JobKind.REPRODUCTION})
_UNTIMED = frozenset(_REQUEUEABLE)

# SQL uses this ordering within priority 3. It is public so another storage
# engine can preserve the same deterministic order.
DERIVED_ORDER: dict[JobKind, int] = {
    JobKind.QUERY_ARCHIVING_VERIFICATION: 0,
    JobKind.SOURCE_MUTATION: 1,
    JobKind.QUERY_MUTATION: 1,
    JobKind.SOLVER_VERSION_CHANGE: 2,
}


def priority_for(kind: JobKind) -> JobPriority:
    return _PRIORITY[kind]


def is_timed_measurement(kind: JobKind) -> bool:
    return kind not in _UNTIMED


def requires_scored_vm(kind: JobKind) -> bool:
    return kind not in _UNTIMED


def can_requeue(kind: JobKind) -> bool:
    return kind in _REQUEUEABLE


def run_purpose(kind: JobKind) -> str:
    if kind is JobKind.PERFORMANCE_BATCH:
        return "performance"
    if kind in {
        JobKind.SOURCE_MUTATION,
        JobKind.QUERY_MUTATION,
        JobKind.SOLVER_VERSION_CHANGE,
    }:
        return "mutation"
    if kind in {JobKind.PRE_REPAIR_VERIFICATION, JobKind.REPAIR_VERIFICATION}:
        return "maintenance"
    if kind is JobKind.REPRODUCTION:
        return "reproduction"
    return "verification"


@dataclass(frozen=True, slots=True, kw_only=True)
class Job:
    """A request to create one live queue row.

    Priority, timing, exclusivity, and retry eligibility are policy, rather
    than caller-controlled fields. This prevents a producer from promoting a
    derived run or enabling retries for scored evidence.
    """

    kind: JobKind
    references: Mapping[str, CanonicalValue] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    host_affinity: str | None = None
    retries_allowed: int | None = None

    def __post_init__(self) -> None:
        if self.host_affinity is not None and not self.host_affinity:
            raise ValueError("host_affinity must be non-empty when present")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on cannot contain duplicate job identifiers")
        allowed = (
            self.default_retries_allowed if self.retries_allowed is None else self.retries_allowed
        )
        if isinstance(allowed, bool) or not isinstance(allowed, int) or allowed < 0:
            raise ValueError("retries_allowed must be a non-negative integer")
        if not can_requeue(self.kind) and allowed != 0:
            raise ValueError("scored measurement jobs cannot allow retries")

    @property
    def priority(self) -> JobPriority:
        return priority_for(self.kind)

    @property
    def timed(self) -> bool:
        return is_timed_measurement(self.kind)

    @property
    def exclusive(self) -> bool:
        return self.kind is JobKind.PERFORMANCE_BATCH

    @property
    def default_retries_allowed(self) -> int:
        return 1 if can_requeue(self.kind) else 0

    @property
    def retry_limit(self) -> int:
        return (
            self.default_retries_allowed if self.retries_allowed is None else self.retries_allowed
        )
