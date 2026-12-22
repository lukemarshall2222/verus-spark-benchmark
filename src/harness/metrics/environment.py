"""Environment fields derived from archived executable probes and Git hashes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from harness.canonical import NOT_APPLICABLE, NOT_AVAILABLE
from harness.development.comparability import DevelopmentClassification, classify
from harness.development.platforms import OCIPlatformIdentity
from harness.development.provider import ControllerObservation, WorkerInspection
from harness.metrics.markers import MarkerKind, Markers
from harness.worker.comparability import ScoredClassification, classify_scored
from harness.worker.controller_probe import ControllerObservation as ScoredControllerObservation
from harness.worker.guest_probe import GuestObservation
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest


@dataclass(frozen=True, slots=True)
class ObservedEnvironment:
    tool_version: str | None
    compiler_versions: Mapping[str, str]
    container_image_digest: str | None
    hardware_id: str | None
    solver_versions: Mapping[str, str]
    repository_commit: str | None
    corpus_tree_hash_start: str | None
    config_tree_hash_start: str | None
    harness_version: str | None
    corpus_tree_hash_end: str | None = None
    config_tree_hash_end: str | None = None
    gnatprove_z3_version: str | None = None
    verus_z3_version: str | None = None
    z3_version_used: str | None = None


@dataclass(frozen=True, slots=True)
class EnvironmentRun:
    tool: str
    run_kind: str
    condition: str = "primary"
    solver_set: tuple[str, ...] = ()
    unverified_baseline: bool = False


@dataclass(frozen=True, slots=True)
class EnvironmentCapture:
    tool_version: str
    compiler_versions: Mapping[str, str]
    container_image_digest: str
    hardware_id: str
    solver_versions: Mapping[str, str] | str
    repository_commit: str
    corpus_tree_hash: str
    config_tree_hash: str
    harness_version: str
    gnatprove_z3_version: str | None = None
    verus_z3_version: str | None = None
    z3_version_used: str | None = None
    markers: Markers = field(default_factory=Markers)


_SOLVER_RUN_KINDS = {
    "verification",
    "verification_run",
    "mutated",
    "mutated_run",
    "source_mutation",
    "query_mutation",
    "solver_version_change",
    "reproduction",
    "reproduction_run",
}


def _required(value: str | None, name: str, missing: list[str]) -> str:
    if value is None or value == "":
        missing.append(name)
        return NOT_AVAILABLE
    return value


@dataclass(frozen=True, slots=True)
class DevelopmentEnvironmentCapture:
    controller: ControllerObservation
    worker: WorkerInspection
    oci_platform_identity: OCIPlatformIdentity
    observed_versions: Mapping[str, str]
    timing_comparability: str
    classification: DevelopmentClassification
    markers: Markers


def development_environment_fields(
    controller: ControllerObservation,
    worker: WorkerInspection,
    lock: OCIPlatformIdentity,
    observed_versions: Mapping[str, str],
) -> DevelopmentEnvironmentCapture:
    """Capture every Decision 235 provenance fact and mark defects fail-closed."""
    result = classify(controller, worker, lock, observed_versions=observed_versions)
    markers = Markers()
    details = [
        *(f"missing:{field}" for field in result.missing_facts),
        *(f"contradictory:{field}" for field in result.contradictions),
    ]
    if details:
        markers = markers.add(MarkerKind.ENVIRONMENT, *details)
    return DevelopmentEnvironmentCapture(
        controller=controller,
        worker=worker,
        oci_platform_identity=lock,
        observed_versions=dict(observed_versions),
        timing_comparability="development-noncomparable",
        classification=result,
        markers=markers,
    )


@dataclass(frozen=True, slots=True)
class ScoredEnvironmentCapture:
    controller: ScoredControllerObservation
    guest: GuestObservation
    hardware_manifest_id: str
    hardware_manifest_content_hash: str
    oci_platform_identity: OCIPlatformIdentity
    timing_comparability: str
    classification: ScoredClassification
    markers: Markers


def scored_environment_fields(
    controller: ScoredControllerObservation,
    guest: GuestObservation,
    manifest: ScoredHardwareIdentityManifest,
    lock: OCIPlatformIdentity,
    *,
    cpuset_role: str = "verification",
    benchmark_process_os: str = "linux",
) -> ScoredEnvironmentCapture:
    """Capture Decision 236 provenance and mark every missing or mismatched fact."""

    result = classify_scored(
        controller,
        guest,
        manifest,
        lock,
        cpuset_role=cpuset_role,
        benchmark_process_os=benchmark_process_os,
    )
    markers = Markers()
    details = [
        *(f"missing:{field}" for field in result.missing_facts),
        *(
            f"contradictory:{item.field}:declared={item.declared!r}:observed={item.observed!r}"
            for item in result.mismatches
        ),
    ]
    if details:
        markers = markers.add(MarkerKind.ENVIRONMENT, *details)
    return ScoredEnvironmentCapture(
        controller,
        guest,
        manifest.manifest_id,
        manifest.content_hash,
        lock,
        result.timing_comparability,
        result,
        markers,
    )


def environment_fields(observed: ObservedEnvironment, run: EnvironmentRun) -> EnvironmentCapture:
    """Capture required environment fields and mark missing or changed values."""

    missing: list[str] = []
    changed: list[str] = []
    tool_version: str
    if run.unverified_baseline:
        tool_version = NOT_APPLICABLE
    else:
        tool_version = _required(observed.tool_version, "tool_version", missing)

    compiler_versions = dict(observed.compiler_versions)
    if not compiler_versions:
        missing.append("compiler_versions")
    image = _required(observed.container_image_digest, "container_image_digest", missing)
    hardware = _required(observed.hardware_id, "hardware_id", missing)
    commit = _required(observed.repository_commit, "repository_commit", missing)
    corpus_hash = _required(observed.corpus_tree_hash_start, "corpus_tree_hash", missing)
    config_hash = _required(observed.config_tree_hash_start, "config_tree_hash", missing)
    harness = _required(observed.harness_version, "harness_version", missing)

    if observed.corpus_tree_hash_start != observed.corpus_tree_hash_end:
        if observed.corpus_tree_hash_end is None:
            missing.append("corpus_tree_hash_end")
        elif observed.corpus_tree_hash_start is not None:
            changed.append("corpus")
    if observed.config_tree_hash_start != observed.config_tree_hash_end:
        if observed.config_tree_hash_end is None:
            missing.append("config_tree_hash_end")
        elif observed.config_tree_hash_start is not None:
            changed.append("config")

    solver_versions: Mapping[str, str] | str
    if run.run_kind in _SOLVER_RUN_KINDS:
        versions = dict(observed.solver_versions)
        for solver in run.solver_set:
            if not versions.get(solver):
                missing.append(f"solver_versions.{solver}")
        solver_versions = versions
    else:
        solver_versions = NOT_APPLICABLE

    bundled_z3: str | None = None
    verus_z3: str | None = None
    used_z3: str | None = None
    if run.tool == "spark" and run.condition == "z3_only" and run.run_kind in _SOLVER_RUN_KINDS:
        bundled_z3 = _required(observed.gnatprove_z3_version, "gnatprove_z3_version", missing)
        verus_z3 = _required(observed.verus_z3_version, "verus_z3_version", missing)
        used_z3 = _required(observed.z3_version_used, "z3_version_used", missing)

    markers = Markers()
    details = [*(f"missing:{field}" for field in missing), *(f"changed:{item}" for item in changed)]
    if details:
        markers = markers.add(MarkerKind.ENVIRONMENT, *details)
    return EnvironmentCapture(
        tool_version=tool_version,
        compiler_versions=compiler_versions,
        container_image_digest=image,
        hardware_id=hardware,
        solver_versions=solver_versions,
        repository_commit=commit,
        corpus_tree_hash=corpus_hash,
        config_tree_hash=config_hash,
        harness_version=harness,
        gnatprove_z3_version=bundled_z3,
        verus_z3_version=verus_z3,
        z3_version_used=used_z3,
        markers=markers,
    )
