"""Fail-closed development-profile provenance classification."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from harness.development.platforms import OCIPlatformIdentity
from harness.development.provider import ControllerObservation, WorkerInspection


@dataclass(frozen=True, slots=True)
class DevelopmentClassification:
    timing_comparability: str
    unscored: bool
    eligible: bool
    invalid: bool
    missing_facts: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()


_REQUIRED_CONTROLLER = ("operating_system", "architecture")
_REQUIRED_WORKER = (
    "provider",
    "provider_version",
    "guest_kernel",
    "guest_os",
    "guest_architecture",
    "virtualization_mode",
    "emulation_mode",
    "allocated_cpu_count",
    "allocated_memory_bytes",
    "cgroup_version",
)


def classify(
    controller: ControllerObservation,
    worker: WorkerInspection,
    lock: OCIPlatformIdentity,
    *,
    observed_versions: Mapping[str, str],
) -> DevelopmentClassification:
    missing: list[str] = []
    contradictions: list[str] = []
    for name in _REQUIRED_CONTROLLER:
        if not getattr(controller, name):
            missing.append(f"controller.{name}")
    for name in _REQUIRED_WORKER:
        value = getattr(worker, name)
        if value is None or value == "" or value == 0:
            missing.append(f"worker.{name}")
    if lock.platform not in worker.supported_oci_platforms:
        contradictions.append("worker.supported_oci_platforms")
    if lock.execution_profile != "development_confirmation":
        contradictions.append("image_lock.execution_profile")
    if lock.platform_manifest_digest == lock.local_image_id_non_execution:
        contradictions.append("oci_platform_identity.local_image_id_non_execution")
    for name, expected in lock.observed_versions.items():
        actual = observed_versions.get(name)
        if actual is None or actual == "":
            missing.append(f"observed_versions.{name}")
        elif actual != expected:
            contradictions.append(
                f"observed_versions.{name}: locked={expected!r}, observed={actual!r}"
            )
    invalid = bool(missing or contradictions)
    return DevelopmentClassification(
        timing_comparability="development-noncomparable",
        unscored=True,
        eligible=False,
        invalid=invalid,
        missing_facts=tuple(sorted(set(missing))),
        contradictions=tuple(sorted(set(contradictions))),
    )
