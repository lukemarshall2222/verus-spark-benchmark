"""Fail-closed exact-match classification for scored hardware observations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from harness.canonical import CanonicalValue
from harness.development.platforms import OCIPlatformIdentity
from harness.worker.controller_probe import ControllerObservation
from harness.worker.guest_probe import GuestObservation
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest


@dataclass(frozen=True, slots=True)
class IdentityMismatch:
    field: str
    declared: object
    observed: object

    def as_dict(self) -> dict[str, CanonicalValue]:
        return {
            "field": self.field,
            "declared": _canonical(self.declared),
            "observed": _canonical(self.observed),
        }


@dataclass(frozen=True, slots=True)
class ScoredClassification:
    timing_comparability: str
    eligible: bool
    invalid: bool
    missing_facts: tuple[str, ...]
    mismatches: tuple[IdentityMismatch, ...]

    @property
    def exact_match(self) -> bool:
        return not self.invalid and self.timing_comparability == "benchmark-comparable"


def _canonical(value: object) -> CanonicalValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_canonical(item) for item in value]
    return repr(value)


def _compare_mapping(
    prefix: str,
    declared: Mapping[str, object],
    observed: Mapping[str, object],
    missing: list[str],
    mismatches: list[IdentityMismatch],
) -> None:
    for field, expected in declared.items():
        path = f"{prefix}.{field}"
        if field not in observed or observed[field] is None or observed[field] == "":
            missing.append(path)
        elif observed[field] != expected:
            mismatches.append(IdentityMismatch(path, expected, observed[field]))


def classify_scored(
    controller: ControllerObservation,
    guest: GuestObservation,
    manifest: ScoredHardwareIdentityManifest,
    lock: OCIPlatformIdentity,
    *,
    cpuset_role: str = "verification",
    benchmark_process_os: str = "linux",
    run_purpose: str = "verification",
) -> ScoredClassification:
    missing: list[str] = []
    mismatches: list[IdentityMismatch] = []
    if not manifest.approved:
        missing.append("hardware_manifest.approval")
    _compare_mapping(
        "controller",
        manifest.controller,
        controller.identity_fields(),
        missing,
        mismatches,
    )
    _compare_mapping("podman", manifest.podman, guest.podman_fields(), missing, mismatches)
    _compare_mapping("guest", manifest.guest, guest.guest_fields(), missing, mismatches)
    _compare_mapping(
        "allocation",
        manifest.allocation,
        {"cpu_count": guest.allocated_cpu_count, "memory_bytes": guest.allocated_memory_bytes},
        missing,
        mismatches,
    )
    _compare_mapping(
        "cgroup",
        manifest.cgroup,
        {
            "version": guest.cgroup_version,
            "mode": guest.cgroup_mode,
            "delegated_enforcement_confirmed": guest.delegated_cgroup_confirmed,
        },
        missing,
        mismatches,
    )
    expected_cpuset = manifest.cpusets.get(cpuset_role)
    if expected_cpuset is None:
        missing.append(f"hardware_manifest.cpusets.{cpuset_role}")
    elif guest.effective_cpuset != expected_cpuset:
        mismatches.append(
            IdentityMismatch("worker.fixed_cpuset", expected_cpuset, guest.effective_cpuset)
        )
    policy = manifest.power_thermal_load_policy
    try:
        _load_policy_id, load_policy = manifest.load_policy(run_purpose)
    except ValueError:
        load_policy = {}
        missing.append(f"hardware_manifest.load_policy_selection.{run_purpose}")
    if bool(policy.get("ac_power_required")) and not controller.ac_power:
        mismatches.append(IdentityMismatch("controller.ac_power", True, controller.ac_power))
    for field, expected, actual in (
        ("controller.power_mode", policy.get("power_mode"), controller.power_mode),
        ("oci_platform_identity.platform", manifest.oci_platform, lock.platform),
        ("image_lock.execution_profile", "ordinary", lock.execution_profile),
        ("guest.architecture", "arm64", guest.guest_architecture),
        ("guest.emulation_mode", "none", guest.emulation_mode),
        ("benchmark_process_os", "linux", benchmark_process_os),
        ("worker.measurement_job_exclusive", True, guest.measurement_job_exclusive),
    ):
        if actual is None or actual == "":
            missing.append(field)
        elif actual != expected:
            mismatches.append(IdentityMismatch(field, expected, actual))
    thermal = policy.get("allowed_thermal_states")
    if not isinstance(thermal, list) or not thermal:
        missing.append("hardware_manifest.power_thermal_load_policy.allowed_thermal_states")
    elif controller.thermal_state not in thermal:
        mismatches.append(
            IdentityMismatch("controller.thermal_state", thermal, controller.thermal_state)
        )
    for field, observed, limit in (
        (
            "controller.load_observation.one_minute",
            controller.load_1m,
            load_policy.get("maximum_load_1m"),
        ),
        (
            "controller.load_observation.five_minutes",
            controller.load_5m,
            load_policy.get("maximum_load_5m"),
        ),
    ):
        try:
            overloaded = float(observed) > float(str(limit))
        except (TypeError, ValueError):
            missing.append(field)
        else:
            if overloaded:
                mismatches.append(IdentityMismatch(field, limit, observed))
    for field, expected, lock_actual in (
        ("image_lock.hardware_manifest_id", manifest.manifest_id, lock.hardware_manifest_id),
        (
            "image_lock.hardware_manifest_content_hash",
            manifest.content_hash,
            lock.hardware_manifest_content_hash,
        ),
    ):
        if lock_actual is None or lock_actual == "":
            missing.append(field)
        elif lock_actual != expected:
            mismatches.append(IdentityMismatch(field, expected, lock_actual))
    if guest.cgroup_mode == "delegated" and not guest.delegated_cgroup_confirmed:
        mismatches.append(IdentityMismatch("worker.delegated_cgroup_confirmed", True, False))
    invalid = bool(missing or mismatches)
    return ScoredClassification(
        timing_comparability=(
            "benchmark-comparable" if not invalid else "development-noncomparable"
        ),
        eligible=not invalid,
        invalid=invalid,
        missing_facts=tuple(sorted(set(missing))),
        mismatches=tuple(sorted(mismatches, key=lambda item: item.field)),
    )


def compare_run_record(
    run: Mapping[str, object],
    manifest: ScoredHardwareIdentityManifest,
    lock: OCIPlatformIdentity,
) -> ScoredClassification:
    """Apply the same exact-match rule to immutable Run_Record provenance."""

    missing: list[str] = []
    mismatches: list[IdentityMismatch] = []

    manifest_ref = run.get("hardware_manifest")
    reference = manifest_ref if isinstance(manifest_ref, Mapping) else {}
    for field, expected in (
        ("manifest_id", manifest.manifest_id),
        ("content_hash", manifest.content_hash),
    ):
        actual = reference.get(field)
        path = f"hardware_manifest.{field}"
        if actual is None or actual == "":
            missing.append(path)
        elif actual != expected:
            mismatches.append(IdentityMismatch(path, expected, actual))

    controller_value = run.get("controller")
    controller = controller_value if isinstance(controller_value, Mapping) else {}
    worker_value = run.get("worker")
    worker = worker_value if isinstance(worker_value, Mapping) else {}
    identity_value = run.get("oci_platform_identity")
    identity = identity_value if isinstance(identity_value, Mapping) else {}
    if not controller:
        missing.append("controller")
    if not worker:
        missing.append("worker")
    if not identity:
        missing.append("oci_platform_identity")
    _compare_mapping("controller", manifest.controller, controller, missing, mismatches)
    _compare_mapping("worker", manifest.podman, worker, missing, mismatches)
    _compare_mapping("worker", manifest.guest, worker, missing, mismatches)
    _compare_mapping(
        "worker",
        {
            "allocated_cpu_count": manifest.allocation.get("cpu_count"),
            "allocated_memory_bytes": manifest.allocation.get("memory_bytes"),
            "cgroup_version": manifest.cgroup.get("version"),
            "cgroup_mode": manifest.cgroup.get("mode"),
        },
        worker,
        missing,
        mismatches,
    )
    cpuset_role = str(run.get("cpuset_role", "verification"))
    expected_cpuset = manifest.cpusets.get(cpuset_role)
    if expected_cpuset is None:
        missing.append(f"hardware_manifest.cpusets.{cpuset_role}")
    else:
        _compare_mapping("worker", {"fixed_cpuset": expected_cpuset}, worker, missing, mismatches)
    expected_identity: dict[str, object] = {
        "platform": "linux/arm64",
        "platform_manifest_digest": lock.platform_manifest_digest,
        "index_digest": lock.index_digest or "not-applicable",
        "base_platform_manifest_digest": lock.base_platform_manifest_digest,
        "input_closure_hash": lock.input_closure_hash,
    }
    _compare_mapping("oci_platform_identity", expected_identity, identity, missing, mismatches)
    policy = manifest.power_thermal_load_policy
    run_purpose = str(run.get("run_purpose", "verification"))
    try:
        selected_load_policy, load_policy = manifest.load_policy(run_purpose)
    except ValueError:
        selected_load_policy = ""
        load_policy = {}
        missing.append(f"hardware_manifest.load_policy_selection.{run_purpose}")
    recorded_policy = run.get("controller_load_policy")
    if recorded_policy is not None and recorded_policy != selected_load_policy:
        mismatches.append(
            IdentityMismatch("controller_load_policy", selected_load_policy, recorded_policy)
        )
    checks = (
        ("execution_profile", "ordinary", run.get("execution_profile")),
        ("timing_comparability", "benchmark-comparable", run.get("timing_comparability")),
        ("benchmark_process_os", "linux", run.get("benchmark_process_os")),
        ("controller.ac_power", True, controller.get("ac_power")),
        ("controller.power_mode", policy.get("power_mode"), controller.get("power_mode")),
        ("worker.measurement_job_exclusive", True, worker.get("measurement_job_exclusive")),
        ("worker.emulation_mode", "none", worker.get("emulation_mode")),
        ("worker.guest_architecture", "arm64", worker.get("architecture")),
        ("worker.cgroup_version", "v2", worker.get("cgroup_version")),
    )
    for check_field, check_expected, check_actual in checks:
        if check_actual is None or check_actual == "":
            missing.append(check_field)
        elif check_actual != check_expected:
            mismatches.append(IdentityMismatch(check_field, check_expected, check_actual))
    allowed = policy.get("allowed_thermal_states")
    thermal = controller.get("thermal_state")
    if not isinstance(allowed, list) or not allowed:
        missing.append("hardware_manifest.power_thermal_load_policy.allowed_thermal_states")
    elif thermal is None:
        missing.append("controller.thermal_state")
    elif thermal not in allowed:
        mismatches.append(IdentityMismatch("controller.thermal_state", allowed, thermal))
    load = controller.get("load_observation")
    load_map = load if isinstance(load, Mapping) else {}
    for key, limit in (
        ("one_minute", load_policy.get("maximum_load_1m")),
        ("five_minutes", load_policy.get("maximum_load_5m")),
    ):
        actual = load_map.get(key)
        field = f"controller.load_observation.{key}"
        try:
            exceeds = float(str(actual)) > float(str(limit))
        except (TypeError, ValueError):
            missing.append(field)
        else:
            if exceeds:
                mismatches.append(IdentityMismatch(field, limit, actual))
    observed_versions = identity.get("observed_versions")
    version_map = observed_versions if isinstance(observed_versions, Mapping) else {}
    _compare_mapping(
        "oci_platform_identity.observed_versions",
        lock.observed_versions,
        version_map,
        missing,
        mismatches,
    )
    if worker.get("cgroup_mode") == "delegated" and not worker.get("delegated_cgroup_confirmed"):
        mismatches.append(IdentityMismatch("worker.delegated_cgroup_confirmed", True, False))
    invalid = bool(missing or mismatches)
    return ScoredClassification(
        "benchmark-comparable" if not invalid else "development-noncomparable",
        not invalid,
        invalid,
        tuple(sorted(set(missing))),
        tuple(sorted(mismatches, key=lambda item: item.field)),
    )
