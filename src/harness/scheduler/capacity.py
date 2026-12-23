"""Deterministic Scheduler capacity and backpressure estimates."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any


class CapacityConfigurationError(ValueError):
    """Raised when a capacity term is absent or invalid."""


@dataclass(frozen=True, slots=True)
class CapacityEstimate:
    run_counts: Mapping[str, int]
    performance_launches: int
    performance_builds: int
    base_vm_hours: Decimal
    pause_vm_hours: Decimal
    scored_vm_hours: Decimal
    available_vm_hours: Decimal
    utilization: Decimal
    commit_service_minutes: Decimal
    commit_throughput_per_hour: Decimal
    queue_high_watermark: int
    queue_low_watermark: int
    reservable_hosts: int
    provisional: bool
    terms_source: str

    def as_dict(self) -> dict[str, object]:
        return {
            "run_counts": dict(self.run_counts),
            "performance_launches": self.performance_launches,
            "performance_builds": self.performance_builds,
            "base_vm_hours": str(self.base_vm_hours),
            "pause_vm_hours": str(self.pause_vm_hours),
            "scored_vm_hours": str(self.scored_vm_hours),
            "available_vm_hours": str(self.available_vm_hours),
            "utilization": str(self.utilization),
            "commit_service_minutes": str(self.commit_service_minutes),
            "commit_throughput_per_hour": str(self.commit_throughput_per_hour),
            "queue_high_watermark": self.queue_high_watermark,
            "queue_low_watermark": self.queue_low_watermark,
            "reservable_hosts": self.reservable_hosts,
            "provisional": self.provisional,
            "terms_source": self.terms_source,
        }


def _raw(config: object) -> Mapping[str, Any]:
    value = getattr(config, "raw", config)
    if not isinstance(value, Mapping):
        raise CapacityConfigurationError("capacity config must be a mapping or Config")
    return value


def _section(root: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = root.get(name, {})
    if not isinstance(value, Mapping):
        raise CapacityConfigurationError(f"{name} must be a mapping")
    return value


def _integer(values: Mapping[str, Any], key: str, *, minimum: int = 0) -> int:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise CapacityConfigurationError(f"capacity_model.{key} must be an integer >= {minimum}")
    return value


def _decimal(values: Mapping[str, Any], key: str, *, minimum: Decimal = Decimal(0)) -> Decimal:
    value = values.get(key)
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise CapacityConfigurationError(f"capacity_model.{key} must be a decimal string")
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise CapacityConfigurationError(
            f"capacity_model.{key} must be a decimal string"
        ) from error
    if not result.is_finite() or result < minimum:
        raise CapacityConfigurationError(f"capacity_model.{key} must be >= {minimum}")
    return result


def _ceil(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _round(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _attempts(target: int, discard_rate: Decimal) -> int:
    if discard_rate >= 1:
        raise CapacityConfigurationError("discard rates must be less than one")
    if target == 0:
        return 0
    return _ceil(Decimal(target) / (Decimal(1) - discard_rate))


def capacity(config: object) -> CapacityEstimate:
    """Recompute run counts, VM-hours, and queue thresholds from config.

    Every arithmetic operation uses ``Decimal``. A pilot replaces the values in
    ``capacity_model`` and sets ``provisional = false``; no estimator code or
    hidden measured constant changes between the provisional and pilot models.
    """

    root = _raw(config)
    terms = _section(root, "capacity_model")
    participants = _section(root, "participant_targets")
    mutation = _section(root, "mutation")
    performance = _section(root, "performance")
    alternate_solvers = _section(root, "alternate_solvers")
    solver_sets = _section(root, "solver_sets")

    novices = _integer(participants, "novices", minimum=1)
    experts_per_tool = _integer(terms, "expert_participants_per_tool", minimum=1)
    novice_tasks = _integer(terms, "novice_tasks_per_participant", minimum=1)
    expert_tasks = _integer(terms, "expert_tasks_per_participant", minimum=1)
    commits_per_solution = _integer(terms, "commits_per_solution")
    distinct_tasks = _integer(terms, "distinct_tasks", minimum=1)
    track5_tasks = _integer(terms, "track5_tasks")
    high_configuration_tasks = _integer(terms, "high_configuration_tasks")
    maintenance_tasks = _integer(terms, "maintenance_tasks")
    change_requests = _integer(terms, "change_requests_per_task")
    repair_commits = _integer(terms, "repair_commits_per_request")
    inputs = _integer(terms, "performance_inputs_per_task", minimum=1)
    reservable_hosts = _integer(terms, "reservable_hosts", minimum=1)

    if max(track5_tasks, high_configuration_tasks, maintenance_tasks) > distinct_tasks:
        raise CapacityConfigurationError("capacity task subsets cannot exceed distinct_tasks")

    spark_share = _decimal(terms, "spark_solution_fraction")
    reference_fraction = _decimal(terms, "reference_solution_fraction")
    pause_fraction = _decimal(terms, "thermal_load_pause_fraction")
    resume_fraction = _decimal(terms, "queue_resume_fraction")
    if any(value > 1 for value in (spark_share, reference_fraction, resume_fraction)):
        raise CapacityConfigurationError("capacity fractions must not exceed one")
    if pause_fraction >= 1:
        raise CapacityConfigurationError("thermal_load_pause_fraction must be less than one")

    solutions = novices * novice_tasks + (2 * experts_per_tool * expert_tasks)
    spark_solutions = _round(Decimal(solutions) * spark_share)
    commits = solutions * commits_per_solution
    spark_commits = spark_solutions * commits_per_solution
    configured_references = _integer(terms, "reference_solutions")
    references = (
        configured_references
        if configured_references > 0
        else _round(Decimal(solutions) * reference_fraction)
    )

    track5_references = _round(
        Decimal(references) * Decimal(track5_tasks) / Decimal(distinct_tasks)
    )
    track5_spark = _round(Decimal(track5_references) * spark_share)
    track5_verus = track5_references - track5_spark

    source_per_kind = _integer(mutation, "source_per_kind")
    query_per_kind = _integer(mutation, "query_per_kind_per_query")
    default_seed_reruns = _integer(mutation, "default_seed_reruns")
    source_discard = _decimal(terms, "source_discard_rate")
    query_discard = _decimal(terms, "query_discard_rate")
    source_runs_per_reference = _attempts(2 * source_per_kind, source_discard)
    query_runs_per_reference = _attempts(3 * query_per_kind, query_discard) + default_seed_reruns

    spark_sets = _section(solver_sets, "spark")
    verus_sets = _section(solver_sets, "verus")
    spark_primary = spark_sets.get("primary", ())
    verus_primary = verus_sets.get("primary", ())
    if not isinstance(spark_primary, (list, tuple)) or not isinstance(verus_primary, (list, tuple)):
        raise CapacityConfigurationError("primary solver sets must be arrays")

    def alternate_count(solvers: object) -> int:
        total = 0
        assert isinstance(solvers, (list, tuple))
        for solver in solvers:
            versions = alternate_solvers.get(str(solver), ())
            if not isinstance(versions, (list, tuple)):
                raise CapacityConfigurationError("alternate solver versions must be arrays")
            total += len(versions)
        return total

    spark_mutations = track5_spark * (
        source_runs_per_reference + query_runs_per_reference + alternate_count(spark_primary)
    )
    verus_mutations = track5_verus * (
        source_runs_per_reference + query_runs_per_reference + alternate_count(verus_primary)
    )
    mutated_runs = spark_mutations + verus_mutations

    high_references = _round(
        Decimal(references) * Decimal(high_configuration_tasks) / Decimal(distinct_tasks)
    )
    low_references = references - high_references
    repetitions = _integer(performance, "repetitions", minimum=1)
    warmups = _integer(performance, "warm_up_launches")
    high_configs = _integer(terms, "high_performance_configurations", minimum=1)
    low_configs = _integer(terms, "low_performance_configurations", minimum=1)
    launches_per_run = repetitions + warmups
    performance_launches = (
        high_references * high_configs * inputs * launches_per_run
        + low_references * low_configs * inputs * launches_per_run
    )
    performance_builds = high_references * high_configs + low_references * low_configs

    maintenance_solutions = _round(
        Decimal(references) * Decimal(maintenance_tasks) / Decimal(distinct_tasks)
    )
    pre_repair_runs = maintenance_solutions * change_requests
    repair_commit_runs = pre_repair_runs * repair_commits
    maintenance_test_vectors = pre_repair_runs + repair_commit_runs

    verification_runs = commits + references + mutated_runs + pre_repair_runs + repair_commit_runs
    z3_only_runs = spark_commits
    test_vector_runs = commits + maintenance_test_vectors
    run_counts = {
        "primary_verification": commits,
        "z3_only_verification": z3_only_runs,
        "test_vector": commits,
        "query_archiving_verification": references,
        "mutated": mutated_runs,
        "pre_repair_verification": pre_repair_runs,
        "repair_verification": repair_commit_runs,
        "maintenance_test_vector": maintenance_test_vectors,
        "total_non_performance": verification_runs + z3_only_runs + test_vector_runs,
    }

    verification_minutes = _decimal(terms, "verification_minutes")
    z3_minutes = _decimal(terms, "z3_only_minutes")
    test_vector_minutes = _decimal(terms, "test_vector_minutes")
    launch_minutes = _decimal(terms, "performance_launch_minutes")
    build_minutes = _decimal(terms, "performance_build_minutes")
    total_minutes = (
        Decimal(verification_runs) * verification_minutes
        + Decimal(z3_only_runs) * z3_minutes
        + Decimal(test_vector_runs) * test_vector_minutes
        + Decimal(performance_launches) * launch_minutes
        + Decimal(performance_builds) * build_minutes
    )
    base_hours = total_minutes / Decimal(60)
    scored_hours = base_hours / (Decimal(1) - pause_fraction)
    pause_hours = scored_hours - base_hours

    weeks = _integer(terms, "calendar_weeks", minimum=1)
    days = _integer(terms, "calendar_days_per_week", minimum=1)
    hours = _decimal(terms, "calendar_hours_per_day", minimum=Decimal("0.01"))
    available_hours = Decimal(reservable_hosts * weeks * days) * hours
    utilization = scored_hours / available_hours

    commit_service_minutes = verification_minutes + spark_share * z3_minutes + test_vector_minutes
    throughput = Decimal(reservable_hosts * 60) / commit_service_minutes
    buffer_hours = _decimal(terms, "queue_buffer_hours", minimum=Decimal("0.01"))
    high_watermark = max(1, _ceil(throughput * buffer_hours))
    low_watermark = int(
        (Decimal(high_watermark) * resume_fraction).to_integral_value(rounding=ROUND_FLOOR)
    )
    low_watermark = min(high_watermark - 1, max(0, low_watermark))

    provisional_value = terms.get("provisional")
    if not isinstance(provisional_value, bool):
        raise CapacityConfigurationError("capacity_model.provisional must be a boolean")
    terms_source = terms.get("terms_source", "provisional" if provisional_value else "pilot")
    if terms_source not in {"provisional", "pilot"}:
        raise CapacityConfigurationError("capacity_model.terms_source must be provisional or pilot")
    if provisional_value == (terms_source == "pilot"):
        raise CapacityConfigurationError("capacity provisional flag contradicts terms_source")

    return CapacityEstimate(
        run_counts=run_counts,
        performance_launches=performance_launches,
        performance_builds=performance_builds,
        base_vm_hours=base_hours,
        pause_vm_hours=pause_hours,
        scored_vm_hours=scored_hours,
        available_vm_hours=available_hours,
        utilization=utilization,
        commit_service_minutes=commit_service_minutes,
        commit_throughput_per_hour=throughput,
        queue_high_watermark=high_watermark,
        queue_low_watermark=low_watermark,
        reservable_hosts=reservable_hosts,
        provisional=provisional_value,
        terms_source=str(terms_source),
    )
