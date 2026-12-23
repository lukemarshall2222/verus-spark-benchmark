"""Restricted Task 23 development confirmation harness."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from harness.development.comparability import DevelopmentClassification, classify
from harness.development.platforms import ExternalPrerequisite, ImageLockSet, OCIPlatformIdentity
from harness.development.provider import (
    ControllerObservation,
    DevelopmentWorkerProvider,
    RawRun,
    controller_observation,
)

DEVELOPMENT_PROFILE = "development_confirmation"
DEVELOPMENT_ALLOWLIST = frozenset(
    {
        "fixture_acceptance",
        "parser_suite",
        "image_construction_probe",
        "confirmation_harness_development",
        "functional_integration",
    }
)
PROHIBITED_ACTIVITIES = frozenset(
    {
        "participant_work",
        "scored_verification",
        "mutation",
        "performance",
        "maintenance",
        "benchmark_reproduction",
    }
)


class DevelopmentRefusal(RuntimeError):
    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("; ".join(self.reasons))


@dataclass(frozen=True, slots=True)
class DevelopmentRequest:
    item: str
    activity: str
    tool: str
    image_role: str
    platform: str
    argv: tuple[str, ...]
    profile: str = DEVELOPMENT_PROFILE


@dataclass(frozen=True, slots=True)
class DevelopmentEvidence:
    item: str
    activity: str
    execution_profile: str
    timing_comparability: str
    eligible: bool
    confirmation_status: str
    controller: Mapping[str, object]
    worker: Mapping[str, object]
    oci_platform_identity: Mapping[str, object]
    observed_versions: Mapping[str, str]
    returncode: int
    stdout_sha256: str
    stderr_sha256: str
    wall_clock_ms: int
    classification: DevelopmentClassification

    def as_record(self) -> dict[str, object]:
        return {
            "item": self.item,
            "activity": self.activity,
            "execution_profile": self.execution_profile,
            "timing_comparability": self.timing_comparability,
            "eligible": self.eligible,
            "confirmation_status": self.confirmation_status,
            "controller": dict(self.controller),
            "worker": dict(self.worker),
            "oci_platform_identity": dict(self.oci_platform_identity),
            "observed_versions": dict(self.observed_versions),
            "returncode": self.returncode,
            "stdout_sha256": self.stdout_sha256,
            "stderr_sha256": self.stderr_sha256,
            "wall_clock_ms": self.wall_clock_ms,
            "gate_reasons": [
                {"class": "unscored", "code": "development-noncomparable"},
                *(
                    [
                        {
                            "class": "invalid",
                            "code": "development-provenance",
                            "missing": list(self.classification.missing_facts),
                            "contradictions": list(self.classification.contradictions),
                        }
                    ]
                    if self.classification.invalid
                    else []
                ),
            ],
        }


@dataclass(frozen=True, slots=True)
class DevelopmentExperimentResult:
    evidence: DevelopmentEvidence | None = None
    external_prerequisite: ExternalPrerequisite | None = None


class DevelopmentConfirmationRunner:
    def __init__(
        self,
        provider: DevelopmentWorkerProvider,
        locks: ImageLockSet,
        *,
        controller: ControllerObservation | None = None,
    ) -> None:
        self._provider = provider
        self._locks = locks
        self._controller = controller or controller_observation()

    def _prepare(self, request: DevelopmentRequest) -> OCIPlatformIdentity:
        reasons: list[str] = []
        if request.profile != DEVELOPMENT_PROFILE:
            reasons.append("Task 23 harness accepts only the Development_Confirmation_Profile")
        if request.activity not in DEVELOPMENT_ALLOWLIST:
            reasons.append(
                f"activity {request.activity!r} is prohibited by the development profile"
            )
        if request.activity in PROHIBITED_ACTIVITIES:
            reasons.append(
                f"activity {request.activity!r} is prohibited by the development profile"
            )
        if not request.platform.startswith("linux/"):
            reasons.append("development execution requires a Linux OCI platform")
        if not request.argv:
            reasons.append("development execution requires a non-empty container argv")
        if reasons:
            raise DevelopmentRefusal(reasons)
        try:
            return self._locks.exact(
                request.profile, request.tool, request.image_role, request.platform
            )
        except ValueError as error:
            raise DevelopmentRefusal((str(error),)) from error

    def run_experiment(
        self,
        request: DevelopmentRequest,
        *,
        observed_versions: Mapping[str, str],
    ) -> DevelopmentExperimentResult:
        lock = self._prepare(request)
        worker = self._provider.inspect()
        classification = classify(
            self._controller, worker, lock, observed_versions=observed_versions
        )
        if classification.invalid:
            raise DevelopmentRefusal(
                (*classification.missing_facts, *classification.contradictions)
            )
        started = time.monotonic_ns()
        raw: RawRun = self._provider.execute_in_image(lock, request.argv)
        wall_ms = (time.monotonic_ns() - started) // 1_000_000
        evidence = DevelopmentEvidence(
            item=request.item,
            activity=request.activity,
            execution_profile=DEVELOPMENT_PROFILE,
            timing_comparability="development-noncomparable",
            eligible=False,
            confirmation_status="unconfirmed",
            controller={
                "operating_system": self._controller.operating_system,
                "architecture": self._controller.architecture,
            },
            worker={
                "provider": worker.provider,
                "provider_version": worker.provider_version,
                "guest_kernel": worker.guest_kernel,
                "guest_os": worker.guest_os,
                "guest_architecture": worker.guest_architecture,
                "virtualization_mode": worker.virtualization_mode,
                "emulation_mode": worker.emulation_mode,
                "allocated_cpu_count": worker.allocated_cpu_count,
                "allocated_memory_bytes": worker.allocated_memory_bytes,
                "cgroup_version": worker.cgroup_version,
            },
            oci_platform_identity={
                "platform": lock.platform,
                "platform_manifest_digest": lock.platform_manifest_digest,
                "index_digest": lock.index_digest or "not-applicable",
                "local_image_id_non_execution": lock.local_image_id_non_execution,
                "base_platform_manifest_digest": lock.base_platform_manifest_digest,
                "input_closure_hash": lock.input_closure_hash,
            },
            observed_versions=dict(observed_versions),
            returncode=raw.returncode,
            stdout_sha256=hashlib.sha256(raw.stdout).hexdigest(),
            stderr_sha256=hashlib.sha256(raw.stderr).hexdigest(),
            wall_clock_ms=wall_ms,
            classification=classification,
        )
        return DevelopmentExperimentResult(evidence=evidence)


def require_final_confirmation_evidence(evidence: Mapping[str, object]) -> None:
    if evidence.get("execution_profile") == DEVELOPMENT_PROFILE:
        raise ValueError("development-profile evidence cannot confirm a Tool Adapter")
    if evidence.get("execution_profile") != "ordinary":
        raise ValueError("Tool Adapter confirmation requires the ordinary Execution_Profile")
    if evidence.get("platform") != "linux/arm64":
        raise ValueError("Tool Adapter confirmation requires native scored linux/arm64 evidence")
    if evidence.get("emulation_mode") not in {"none", None}:
        raise ValueError("Tool Adapter confirmation cannot use emulated evidence")
    if not evidence.get("approved_hardware_class"):
        raise ValueError("Tool Adapter confirmation requires approved Hardware_Class evidence")
    if not evidence.get("platform_manifest_digest"):
        raise ValueError("Tool Adapter confirmation requires a selected platform-manifest digest")
