"""Unit tests for durable scheduling, capacity, and scored-worker dispatch."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from harness.canonical import CanonicalValue
from harness.development.platforms import OCIPlatformIdentity
from harness.scheduler.capacity import CapacityEstimate, capacity
from harness.scheduler.jobs import Job, JobKind, JobPriority
from harness.scheduler.scheduler import (
    QueueBackpressureError,
    RetryPolicyError,
    Scheduler,
)
from harness.scheduler.worker import ScoredVM, WorkerStatus, run_worker
from harness.store.queue import SchedulerJob
from harness.store.service import ResultsStoreService
from harness.worker.comparability import IdentityMismatch, ScoredClassification
from harness.worker.controller_probe import ControllerObservation
from harness.worker.guest_probe import GuestObservation
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest
from harness.worker.provider import ScoredProviderError


class FakeClock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def now_ms(self) -> int:
        self.value += 1
        return self.value


def _capacity_config() -> dict[str, object]:
    return {
        "participant_targets": {"novices": 16},
        "mutation": {
            "source_per_kind": 5,
            "query_per_kind_per_query": 10,
            "default_seed_reruns": 1,
        },
        "performance": {"repetitions": 30, "warm_up_launches": 5},
        "alternate_solvers": {
            "cvc5": ["previous", "next"],
            "z3": ["previous", "next"],
            "altergo": ["previous", "next"],
        },
        "solver_sets": {
            "spark": {"primary": ["cvc5", "z3", "altergo"]},
            "verus": {"primary": ["z3"]},
        },
        "capacity_model": {
            "commits_per_solution": 20,
            "expert_participants_per_tool": 2,
            "novice_tasks_per_participant": 8,
            "expert_tasks_per_participant": 12,
            "spark_solution_fraction": "0.5",
            "reference_solution_fraction": "0.5",
            "distinct_tasks": 45,
            "track5_tasks": 38,
            "high_configuration_tasks": 38,
            "maintenance_tasks": 8,
            "change_requests_per_task": 3,
            "repair_commits_per_request": 5,
            "performance_inputs_per_task": 3,
            "high_performance_configurations": 4,
            "low_performance_configurations": 3,
            "verification_minutes": "5",
            "z3_only_minutes": "5",
            "test_vector_minutes": "1",
            "performance_launch_minutes": "0.008333333333333333333333333333",
            "performance_build_minutes": "1",
            "source_discard_rate": "0",
            "query_discard_rate": "0",
            "thermal_load_pause_fraction": "0",
            "reservable_hosts": 1,
            "calendar_weeks": 12,
            "calendar_days_per_week": 7,
            "calendar_hours_per_day": "20",
            "queue_buffer_hours": "4",
            "queue_resume_fraction": "0.5",
            "reference_solutions": 88,
            "terms_source": "provisional",
            "provisional": True,
        },
    }


def _estimate(
    *,
    queue_high_watermark: int | None = None,
    queue_low_watermark: int | None = None,
) -> CapacityEstimate:
    estimate = capacity(_capacity_config())
    return replace(
        estimate,
        queue_high_watermark=(
            estimate.queue_high_watermark if queue_high_watermark is None else queue_high_watermark
        ),
        queue_low_watermark=(
            estimate.queue_low_watermark if queue_low_watermark is None else queue_low_watermark
        ),
    )


def _scheduler(
    tmp_path: Path, estimate: CapacityEstimate | None = None
) -> tuple[ResultsStoreService, Scheduler]:
    service = ResultsStoreService(tmp_path / "results.sqlite3")
    scheduler = Scheduler(
        service,
        {},
        clock=FakeClock(),
        capacity_estimate=estimate or _estimate(),
    )
    return service, scheduler


def _finish(scheduler: Scheduler, job: SchedulerJob) -> None:
    scheduler.start(job.job_id)
    scheduler.complete(job.job_id, {"run_record": f"run-{job.job_id}"})


def test_job_priorities_are_exact() -> None:
    assert Job(kind=JobKind.PRIMARY_VERIFICATION).priority is JobPriority.ACTIVE_WORK_PERIOD
    assert Job(kind=JobKind.PRE_REPAIR_VERIFICATION).priority == 1
    assert Job(kind=JobKind.Z3_ONLY_VERIFICATION).priority == 2
    assert Job(kind=JobKind.QUERY_ARCHIVING_VERIFICATION).priority == 3
    assert Job(kind=JobKind.PERFORMANCE_BATCH).priority == 4
    assert Job(kind=JobKind.APPLY_CHANGE_REQUEST).priority == 5
    assert Job(kind=JobKind.REPRODUCTION).priority == 6


def test_priority_dependency_and_derived_order(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    reproduction = scheduler.enqueue(Job(kind=JobKind.REPRODUCTION))
    solver_change = scheduler.enqueue(Job(kind=JobKind.SOLVER_VERSION_CHANGE))
    mutation = scheduler.enqueue(Job(kind=JobKind.QUERY_MUTATION))
    archive = scheduler.enqueue(Job(kind=JobKind.QUERY_ARCHIVING_VERIFICATION))
    prerequisite = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    pre_repair = scheduler.enqueue(
        Job(kind=JobKind.PRE_REPAIR_VERIFICATION, depends_on=(prerequisite,))
    )

    selected = scheduler.next_for_host("scored")
    assert selected is not None and selected.job_id == prerequisite
    _finish(scheduler, selected)
    selected = scheduler.next_for_host("scored")
    assert selected is not None and selected.job_id == pre_repair
    _finish(scheduler, selected)
    observed: list[str] = []
    for _ in range(4):
        selected = scheduler.next_for_host("scored")
        assert selected is not None
        observed.append(selected.job_id)
        _finish(scheduler, selected)
    assert observed == [archive, mutation, solver_change, reproduction]
    service.close()


def test_one_timed_job_and_performance_batch_exclusivity(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    batch_id = scheduler.enqueue(Job(kind=JobKind.PERFORMANCE_BATCH))
    batch = scheduler.next_for_host("scored")
    assert batch is not None and batch.job_id == batch_id and batch.exclusive

    primary_id = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    assert scheduler.next_for_host("scored") is None
    _finish(scheduler, batch)
    primary = scheduler.next_for_host("scored")
    assert primary is not None and primary.job_id == primary_id
    service.close()


def test_backpressure_preserves_active_commit_traffic(tmp_path: Path) -> None:
    estimate = _estimate(queue_high_watermark=1, queue_low_watermark=0)
    service, scheduler = _scheduler(tmp_path, estimate)
    scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))

    with pytest.raises(QueueBackpressureError):
        scheduler.enqueue(Job(kind=JobKind.PERFORMANCE_BATCH))
    # Active Task and Repair runs remain admissible under fan-out pressure.
    scheduler.enqueue(Job(kind=JobKind.REPAIR_VERIFICATION))
    service.close()


def test_retry_policy_never_requeues_scored_measurements(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    scored = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    scheduler.abandon(scored, "Runner interrupted; reconstruction required")
    with pytest.raises(RetryPolicyError, match="scored measurement"):
        scheduler.requeue(scored)

    maintenance = scheduler.enqueue(Job(kind=JobKind.APPLY_CHANGE_REQUEST))
    scheduler.abandon(maintenance, "controller process stopped before producing a record")
    replacement = scheduler.requeue(maintenance)
    assert replacement != maintenance
    assert scheduler.get(maintenance).state == "abandoned"
    assert scheduler.get(replacement).retries_used == 1
    assert [event["event"] for event in scheduler.events(maintenance)] == [
        "enqueued",
        "abandoned",
    ]
    service.close()


def test_capacity_matches_design_worked_example() -> None:
    estimate = capacity(_capacity_config())
    assert estimate.run_counts["primary_verification"] == 3_520
    assert estimate.run_counts["z3_only_verification"] == 1_760
    assert estimate.run_counts["mutated"] == 3_330
    assert estimate.performance_launches == 35_490
    assert estimate.performance_builds == 338
    assert estimate.run_counts["pre_repair_verification"] == 48
    assert estimate.run_counts["repair_verification"] == 240
    assert estimate.base_vm_hours.quantize(Decimal("1")) == 823
    assert estimate.queue_low_watermark < estimate.queue_high_watermark
    assert estimate.provisional and estimate.terms_source == "provisional"


class FakeProvider:
    def __init__(self, *, reservation_error: bool = False) -> None:
        self.reservation_error = reservation_error
        self.reserved: list[str] = []
        self.released: list[str] = []

    def inspect_controller(self) -> ControllerObservation:
        raise AssertionError("injected preflight should be used")

    def inspect_guest(self) -> GuestObservation:
        raise AssertionError("injected preflight should be used")

    def reserve_measurement_job(self, job_id: str) -> None:
        if self.reservation_error:
            raise ScoredProviderError("busy")
        self.reserved.append(job_id)

    def release_measurement_job(self, job_id: str) -> None:
        self.released.append(job_id)


class FakeRunner:
    def __init__(self, *, fail: bool = False, recover: bool = True) -> None:
        self.fail = fail
        self.recover = recover
        self.cpusets: list[str | None] = []

    def run(self, job: SchedulerJob, *, cpuset: str | None) -> Mapping[str, CanonicalValue]:
        self.cpusets.append(cpuset)
        if self.fail:
            raise RuntimeError("simulated Runner crash")
        return {"run_record": f"run-{job.job_id}"}

    def recover_interrupted(
        self, job: SchedulerJob, error: BaseException
    ) -> Mapping[str, CanonicalValue]:
        assert "simulated Runner crash" in str(error)
        if not self.recover:
            raise RuntimeError("journal unavailable")
        return {"run_record": f"reconstructed-{job.job_id}"}


def _manifest() -> ScoredHardwareIdentityManifest:
    return ScoredHardwareIdentityManifest(
        schema_version=1,
        manifest_id="test-manifest",
        controller={"model": "test"},
        podman={"version": "test"},
        guest={"architecture": "arm64"},
        allocation={"cpu_count": 6},
        cgroup={"version": "v2"},
        cpusets={"verification": "0-5", "performance": "0", "track7": "0-5"},
        power_thermal_load_policy={"ac_power_required": True},
        oci_platform="linux/arm64",
        image={"digest": "test"},
        reviewed_by=("reviewer",),
        content_hash="0" * 64,
    )


def _lock(_job: SchedulerJob) -> OCIPlatformIdentity:
    return cast(OCIPlatformIdentity, object())


def _exact(_job: SchedulerJob) -> ScoredClassification:
    return ScoredClassification("benchmark-comparable", True, False, (), ())


def test_worker_reserves_dispatches_and_reconstructs_runner_crash(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    job_id = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    provider = FakeProvider()
    runner = FakeRunner(fail=True)
    result = run_worker(
        ScoredVM(
            "scored",
            scheduler,
            provider,
            runner,
            _manifest(),
            _lock,
            FakeClock(),
            _exact,
        )
    )

    assert result.status is WorkerStatus.COMPLETED
    assert result.reason == "Runner interruption reconstructed without requeue"
    assert scheduler.get(job_id).state == "done"
    assert provider.reserved == provider.released == [job_id]
    assert runner.cpusets == ["0-5"]
    assert [event["event"] for event in scheduler.events(job_id)] == [
        "enqueued",
        "reserved",
        "started",
        "finished",
    ]
    service.close()


def test_worker_pauses_on_thermal_policy_without_queue_transition(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    job_id = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    thermal = ScoredClassification(
        "development-noncomparable",
        False,
        True,
        (),
        (IdentityMismatch("controller.thermal_state", ["normal"], "throttled"),),
    )
    result = run_worker(
        ScoredVM(
            "scored",
            scheduler,
            FakeProvider(),
            FakeRunner(),
            _manifest(),
            _lock,
            FakeClock(),
            lambda _job: thermal,
        )
    )

    assert result.status is WorkerStatus.PAUSED
    assert scheduler.get(job_id).state == "pending"
    assert [event["event"] for event in scheduler.events(job_id)] == ["enqueued"]
    service.close()


def test_worker_refuses_manifest_mismatch_and_never_runs(tmp_path: Path) -> None:
    service, scheduler = _scheduler(tmp_path)
    job_id = scheduler.enqueue(Job(kind=JobKind.PRIMARY_VERIFICATION))
    mismatch = ScoredClassification(
        "development-noncomparable",
        False,
        True,
        (),
        (IdentityMismatch("guest.architecture", "arm64", "amd64"),),
    )
    runner = FakeRunner()
    result = run_worker(
        ScoredVM(
            "scored",
            scheduler,
            FakeProvider(),
            runner,
            _manifest(),
            _lock,
            FakeClock(),
            lambda _job: mismatch,
        )
    )

    assert result.status is WorkerStatus.REFUSED
    assert scheduler.get(job_id).state == "abandoned"
    assert runner.cpusets == []
    assert len(service.query(record_type="refusal_entry")) == 1
    assert scheduler.events(job_id)[-1]["produced"] == {
        "refusal": service.query(record_type="refusal_entry")[0]["record_id"]
    }
    service.close()
