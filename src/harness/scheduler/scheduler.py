"""Durable, audited Scheduler over the Results Store live queue."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.scheduler.capacity import CapacityEstimate, capacity
from harness.scheduler.jobs import Job, JobKind, can_requeue
from harness.store.auth import AuthContext, default_principal
from harness.store.errors import QueueStateError
from harness.store.queue import JobQueue, SchedulerJob
from harness.store.service import QueueMismatch, ResultsStoreService


class Clock(Protocol):
    def now_ms(self) -> int: ...


class SystemClock:
    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class SchedulerError(RuntimeError):
    """Base class for Scheduler policy failures."""


class QueueBackpressureError(SchedulerError):
    """A lower-priority producer must wait for queue drain."""


class QueueRecoveryError(SchedulerError):
    def __init__(self, mismatches: tuple[QueueMismatch, ...]) -> None:
        self.mismatches = mismatches
        detail = ", ".join(
            f"{item.job_id}:{item.queue_state}!={item.event_state}" for item in mismatches
        )
        super().__init__(f"live queue differs from newest JobEvent: {detail}")


class RetryPolicyError(SchedulerError):
    """An explicit requeue violates the evidence retry policy."""


@dataclass(frozen=True, slots=True)
class BackpressureState:
    pending_jobs: int
    high_watermark: int
    low_watermark: int
    active: bool


class Scheduler:
    """Apply scheduling policy while delegating atomic persistence to JobQueue."""

    def __init__(
        self,
        service: ResultsStoreService,
        config: object,
        *,
        auth: AuthContext | None = None,
        clock: Clock | None = None,
        capacity_estimate: CapacityEstimate | None = None,
    ) -> None:
        self._service = service
        self._auth = auth or default_principal("scheduler")
        self._clock = clock or SystemClock()
        self._queue = JobQueue(service, now_ms=self._clock.now_ms)
        self.capacity = capacity_estimate or capacity(config)
        self._backpressure_active = False
        self.recover()

    def recover(self) -> None:
        """Fail closed instead of guessing when operational and audit state differ."""

        mismatches = self._service.check_job_queue_consistency()
        if mismatches:
            raise QueueRecoveryError(mismatches)

    def backpressure_state(self) -> BackpressureState:
        pending = self._queue.pending_count(self._auth)
        if self._backpressure_active and pending <= self.capacity.queue_low_watermark:
            self._backpressure_active = False
        elif pending >= self.capacity.queue_high_watermark:
            self._backpressure_active = True
        return BackpressureState(
            pending,
            self.capacity.queue_high_watermark,
            self.capacity.queue_low_watermark,
            self._backpressure_active,
        )

    def enqueue(self, job: Job) -> str:
        """Append one pending row and its immutable ``enqueued`` JobEvent."""

        state = self.backpressure_state()
        # Active Task and Repair work remains responsive. Backpressure holds
        # fan-out and derived work, which otherwise can starve commit traffic.
        if state.active and int(job.priority) > 1:
            raise QueueBackpressureError(
                f"queue depth {state.pending_jobs} reached high watermark {state.high_watermark}"
            )
        return self._queue.enqueue(
            self._auth,
            job_kind=job.kind.value,
            priority=int(job.priority),
            timed=job.timed,
            references=job.references,
            depends_on=job.depends_on,
            host_affinity=job.host_affinity,
            exclusive=job.exclusive,
            retries_allowed=job.retry_limit,
        )

    def peek_for_host(self, host: str) -> SchedulerJob | None:
        if not host:
            raise ValueError("host must be non-empty")
        return self._queue.next_for_host(self._auth, host)

    def reserve(self, job_id: str, host: str) -> SchedulerJob:
        self._queue.transition(self._auth, job_id, "reserved", host=host)
        return self._queue.get(self._auth, job_id)

    def next_for_host(self, host: str) -> SchedulerJob | None:
        """Reserve and return the next job for a host.

        Scored workers use ``peek_for_host`` first so hardware preflight and the
        guest reservation happen before this durable transition.
        """

        job = self.peek_for_host(host)
        if job is None:
            return None
        return self.reserve(job.job_id, host)

    def start(self, job_id: str) -> None:
        self._queue.transition(self._auth, job_id, "started")

    def complete(self, job_id: str, produced: Mapping[str, CanonicalValue]) -> None:
        if not produced:
            raise ValueError("finished jobs must identify the record they produced")
        self._queue.transition(self._auth, job_id, "finished", produced=produced)
        self.backpressure_state()

    def abandon(
        self,
        job_id: str,
        reason: str,
        *,
        produced: Mapping[str, CanonicalValue] | None = None,
    ) -> None:
        if not reason.strip():
            raise ValueError("abandoned jobs require a reason")
        self._queue.transition(
            self._auth,
            job_id,
            "abandoned",
            produced=produced,
            reason=reason,
        )
        self.backpressure_state()

    def refuse_pending(
        self,
        job_id: str,
        reasons: tuple[str, ...],
        *,
        details: Mapping[str, CanonicalValue] | None = None,
    ) -> str:
        if not reasons:
            raise ValueError("a refusal requires at least one reason")
        job = self.get(job_id)
        refusal_id = self._queue.append_refusal(
            self._auth,
            {
                "request": {
                    "kind": "scheduled_job",
                    "job_id": job_id,
                    "job_kind": job.job_kind,
                },
                "refusal_time": self._clock.now_ms(),
                "reasons": list(reasons),
                "details": dict(details or {}),
            },
        )
        self.abandon(
            job_id,
            "; ".join(reasons),
            produced={"refusal": refusal_id},
        )
        return refusal_id

    def requeue(self, job_id: str) -> str:
        """Explicitly create a new attempt while retaining the abandoned row."""

        previous = self.get(job_id)
        try:
            kind = JobKind(previous.job_kind)
        except ValueError as error:
            raise RetryPolicyError(f"unknown job kind {previous.job_kind!r}") from error
        if previous.state != "abandoned":
            raise RetryPolicyError("only an abandoned job can be requeued")
        if not can_requeue(kind):
            raise RetryPolicyError("scored measurement jobs cannot be requeued")
        if previous.retries_used >= previous.retries_allowed:
            raise RetryPolicyError("job retry allowance is exhausted")
        if any(event.get("produced") for event in self.events(job_id)):
            raise RetryPolicyError("a job that produced a record cannot be requeued")
        references = dict(previous.references)
        references["requeued_from"] = previous.job_id
        return self._queue.enqueue(
            self._auth,
            job_kind=previous.job_kind,
            priority=previous.priority,
            timed=previous.timed,
            references=references,
            depends_on=previous.depends_on,
            host_affinity=previous.host_affinity,
            exclusive=previous.exclusive,
            retries_allowed=previous.retries_allowed,
            retries_used=previous.retries_used + 1,
        )

    def get(self, job_id: str) -> SchedulerJob:
        return self._queue.get(self._auth, job_id)

    def events(self, job_id: str) -> tuple[Mapping[str, CanonicalValue], ...]:
        return self._queue.events(self._auth, job_id)

    def queue_depth(self) -> int:
        return self._queue.pending_count(self._auth)

    def assert_pending(self, job_id: str) -> None:
        if self.get(job_id).state != "pending":
            raise QueueStateError(f"job {job_id} is no longer pending")
