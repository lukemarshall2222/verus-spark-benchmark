"""One-iteration scored VM worker with fail-closed preflight."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.development.platforms import OCIPlatformIdentity
from harness.scheduler.jobs import JobKind, requires_scored_vm, run_purpose
from harness.scheduler.scheduler import Clock, Scheduler, SystemClock
from harness.store.queue import SchedulerJob
from harness.worker.comparability import ScoredClassification, classify_scored
from harness.worker.controller_probe import ControllerObservation
from harness.worker.guest_probe import GuestObservation
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest
from harness.worker.provider import ScoredProviderError


class MeasurementProvider(Protocol):
    def inspect_controller(self) -> ControllerObservation: ...

    def inspect_guest(self) -> GuestObservation: ...

    def reserve_measurement_job(self, job_id: str) -> None: ...

    def release_measurement_job(self, job_id: str) -> None: ...


class JobRunner(Protocol):
    def run(
        self,
        job: SchedulerJob,
        *,
        cpuset: str | None,
    ) -> Mapping[str, CanonicalValue]: ...

    def recover_interrupted(
        self,
        job: SchedulerJob,
        error: BaseException,
    ) -> Mapping[str, CanonicalValue]: ...


class WorkerStatus(StrEnum):
    IDLE = "idle"
    PAUSED = "paused"
    REFUSED = "refused"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


@dataclass(frozen=True, slots=True)
class WorkerResult:
    status: WorkerStatus
    time_ms: int
    job_id: str | None = None
    reason: str | None = None
    produced: Mapping[str, CanonicalValue] | None = None


Preflight = Callable[[SchedulerJob], ScoredClassification]
LockSelector = Callable[[SchedulerJob], OCIPlatformIdentity]


@dataclass(frozen=True, slots=True)
class ScoredVM:
    host: str
    scheduler: Scheduler
    provider: MeasurementProvider
    runner: JobRunner
    manifest: ScoredHardwareIdentityManifest
    lock_for_job: LockSelector
    clock: Clock = field(default_factory=SystemClock)
    preflight: Preflight | None = None


def _kind(job: SchedulerJob) -> JobKind:
    try:
        return JobKind(job.job_kind)
    except ValueError as error:
        raise ValueError(f"unsupported Scheduler job kind: {job.job_kind}") from error


def _cpuset_role(job: SchedulerJob) -> str:
    kind = _kind(job)
    if kind is not JobKind.PERFORMANCE_BATCH:
        return "verification"
    track = job.references.get("track")
    return "track7" if track == 7 else "performance"


def _cpuset(job: SchedulerJob, manifest: ScoredHardwareIdentityManifest) -> str:
    role = _cpuset_role(job)
    value = manifest.cpusets.get(role)
    if not isinstance(value, str) or not value:
        raise ValueError(f"approved hardware manifest has no {role!r} cpuset")
    return value


def _default_preflight(vm: ScoredVM, job: SchedulerJob) -> ScoredClassification:
    controller = vm.provider.inspect_controller()
    guest = vm.provider.inspect_guest()
    kind = _kind(job)
    return classify_scored(
        controller,
        guest,
        vm.manifest,
        vm.lock_for_job(job),
        # The probe observes the guest allocation cpuset. The narrower
        # performance cpuset is enforced for the dispatched batch below.
        cpuset_role="verification",
        benchmark_process_os="linux",
        run_purpose=run_purpose(kind),
    )


def _transient_comparability_failure(classification: ScoredClassification) -> bool:
    fields = set(classification.missing_facts)
    fields.update(item.field for item in classification.mismatches)
    transient_prefixes = (
        "controller.ac_power",
        "controller.power_mode",
        "controller.thermal_state",
        "controller.load_observation",
        "worker.measurement_job_exclusive",
    )
    return bool(fields) and all(
        any(field.startswith(prefix) for prefix in transient_prefixes) for field in fields
    )


def _classification_details(
    classification: ScoredClassification,
) -> dict[str, CanonicalValue]:
    return {
        "missing_facts": list(classification.missing_facts),
        "mismatches": [item.as_dict() for item in classification.mismatches],
    }


def _recover_or_abandon(
    vm: ScoredVM,
    job: SchedulerJob,
    error: BaseException,
) -> WorkerResult:
    try:
        produced = vm.runner.recover_interrupted(job, error)
        if not produced:
            raise RuntimeError("reconstruction produced no immutable record")
        vm.scheduler.complete(job.job_id, produced)
    except BaseException as recovery_error:
        reason = (
            "Runner interruption requires Run_Record reconstruction; "
            f"reconstruction failed: {recovery_error}"
        )
        vm.scheduler.abandon(job.job_id, reason)
        return WorkerResult(
            WorkerStatus.ABANDONED,
            vm.clock.now_ms(),
            job.job_id,
            reason,
        )
    return WorkerResult(
        WorkerStatus.COMPLETED,
        vm.clock.now_ms(),
        job.job_id,
        "Runner interruption reconstructed without requeue",
        produced,
    )


def run_worker(vm: ScoredVM) -> WorkerResult:
    """Dispatch at most one job without ever automatically retrying it."""

    candidate = vm.scheduler.peek_for_host(vm.host)
    if candidate is None:
        return WorkerResult(WorkerStatus.IDLE, vm.clock.now_ms())

    kind = _kind(candidate)
    scored = requires_scored_vm(kind)
    acquired = False
    cpuset: str | None = None

    if scored:
        try:
            classification = (
                vm.preflight(candidate)
                if vm.preflight is not None
                else _default_preflight(vm, candidate)
            )
        except (OSError, RuntimeError, ValueError) as error:
            reason = f"scored hardware preflight could not be completed: {error}"
            vm.scheduler.refuse_pending(candidate.job_id, (reason,))
            return WorkerResult(
                WorkerStatus.REFUSED,
                vm.clock.now_ms(),
                candidate.job_id,
                reason,
            )
        if not classification.exact_match:
            details = _classification_details(classification)
            if _transient_comparability_failure(classification):
                return WorkerResult(
                    WorkerStatus.PAUSED,
                    vm.clock.now_ms(),
                    candidate.job_id,
                    "controller power, thermal, load, or guest reservation policy did not pass",
                )
            reason = "approved scored hardware manifest did not exactly match"
            vm.scheduler.refuse_pending(candidate.job_id, (reason,), details=details)
            return WorkerResult(
                WorkerStatus.REFUSED,
                vm.clock.now_ms(),
                candidate.job_id,
                reason,
            )
        try:
            cpuset = _cpuset(candidate, vm.manifest)
            vm.provider.reserve_measurement_job(candidate.job_id)
            acquired = True
        except (ScoredProviderError, OSError, RuntimeError) as error:
            return WorkerResult(
                WorkerStatus.PAUSED,
                vm.clock.now_ms(),
                candidate.job_id,
                f"scored VM reservation unavailable: {error}",
            )

    try:
        job = vm.scheduler.reserve(candidate.job_id, vm.host)
        vm.scheduler.start(job.job_id)
        try:
            produced = vm.runner.run(job, cpuset=cpuset)
            if not produced:
                raise RuntimeError("Runner returned no produced record")
            vm.scheduler.complete(job.job_id, produced)
            return WorkerResult(
                WorkerStatus.COMPLETED,
                vm.clock.now_ms(),
                job.job_id,
                produced=produced,
            )
        except BaseException as error:
            return _recover_or_abandon(vm, job, error)
    finally:
        if acquired:
            vm.provider.release_measurement_job(candidate.job_id)
