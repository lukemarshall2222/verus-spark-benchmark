"""Pinned environment, settings, and approval checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.development.platforms import OCIPlatformIdentity
from harness.gate.decision import ExclusionClass, ExclusionReason
from harness.worker.comparability import compare_run_record
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest


@dataclass(frozen=True, slots=True)
class EnvironmentDeclaration:
    image_digest: str
    prover_settings: Mapping[str, CanonicalValue]
    solver_set: tuple[str, ...]
    compiler_flags: tuple[str, ...]
    hardware_class: str
    hardware_ids: frozenset[str]
    corpus_commit: str | None
    config_commit: str | None
    in_source_limit_caps: Mapping[str, int]
    development_lock: OCIPlatformIdentity | None = None
    scored_manifest: ScoredHardwareIdentityManifest | None = None
    scored_lock: OCIPlatformIdentity | None = None


@dataclass(frozen=True, slots=True)
class EnvironmentCheck:
    result: str
    declared: Mapping[str, CanonicalValue]
    reasons: tuple[ExclusionReason, ...]
    scored_hardware_exact_match: bool = False

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "result": self.result,
            "declared": dict(self.declared),
            "scored_hardware_exact_match": self.scored_hardware_exact_match,
        }


def _difference(
    declared: Mapping[str, CanonicalValue], recorded: Mapping[str, object], *, omit: set[str]
) -> list[Mapping[str, CanonicalValue]]:
    differences: list[Mapping[str, CanonicalValue]] = []
    for key in sorted((set(declared) | set(recorded)) - omit):
        expected = declared.get(key)
        actual = recorded.get(key)
        if expected != actual:
            differences.append(
                {"setting": key, "declared": expected, "recorded": actual}  # type: ignore[dict-item]
            )
    return differences


def check(run: Mapping[str, object], declared: EnvironmentDeclaration) -> EnvironmentCheck:
    """Compare the values recorded by the Runner with commit-pinned declarations."""

    reasons: list[ExclusionReason] = []
    scored_exact_match = False
    development = run.get("execution_profile") == "development_confirmation"
    expected_digest = (
        declared.development_lock.platform_manifest_digest
        if development and declared.development_lock is not None
        else (
            declared.scored_lock.platform_manifest_digest
            if declared.scored_lock is not None
            else declared.image_digest.split("@", 1)[-1]
        )
    )
    recorded_identity = run.get("oci_platform_identity")
    identity = recorded_identity if isinstance(recorded_identity, Mapping) else {}
    recorded_digest = (
        identity.get("platform_manifest_digest")
        if development or declared.scored_lock is not None
        else str(run.get("container_image_digest", "")).split("@", 1)[-1]
    )
    if recorded_digest != expected_digest:
        reasons.append(
            ExclusionReason(
                ExclusionClass.INVALID,
                "container_image_mismatch",
                {"pinned": expected_digest, "recorded": str(recorded_digest)},
            )
        )
    if development:
        lock = declared.development_lock
        required_paths = (
            "controller.operating_system",
            "controller.architecture",
            "worker.provider",
            "worker.provider_version",
            "worker.guest_kernel",
            "worker.guest_os",
            "worker.guest_architecture",
            "worker.virtualization_mode",
            "worker.emulation_mode",
            "worker.allocated_cpu_count",
            "worker.allocated_memory_bytes",
            "worker.cgroup_version",
            "oci_platform_identity.platform",
            "oci_platform_identity.platform_manifest_digest",
            "oci_platform_identity.index_digest",
            "oci_platform_identity.local_image_id_non_execution",
            "oci_platform_identity.base_platform_manifest_digest",
            "oci_platform_identity.input_closure_hash",
            "observed_versions",
        )
        missing: list[str] = []
        for path in required_paths:
            current: object = run
            for part in path.split("."):
                current = current.get(part) if isinstance(current, Mapping) else None
            if current is None or current == "":
                missing.append(path)
        contradictions: list[CanonicalValue] = []
        if run.get("timing_comparability") != "development-noncomparable":
            contradictions.append(
                {"field": "timing_comparability", "recorded": str(run.get("timing_comparability"))}
            )
        if identity.get("local_image_id_non_execution") == identity.get("platform_manifest_digest"):
            contradictions.append(
                {
                    "field": "local_image_id_non_execution",
                    "cause": "used as platform manifest digest",
                }
            )
        if lock is None:
            missing.append("applicable_development_image_lock")
        else:
            comparisons = {
                "platform": lock.platform,
                "platform_manifest_digest": lock.platform_manifest_digest,
                "index_digest": lock.index_digest or "not-applicable",
                "base_platform_manifest_digest": lock.base_platform_manifest_digest,
                "input_closure_hash": lock.input_closure_hash,
            }
            for field, expected in comparisons.items():
                actual = identity.get(field)
                if actual != expected:
                    contradictions.append(
                        {"field": field, "locked": expected, "recorded": str(actual)}
                    )
            observed = run.get("observed_versions")
            observed_map = observed if isinstance(observed, Mapping) else {}
            for field, expected in lock.observed_versions.items():
                actual = observed_map.get(field)
                if actual != expected:
                    contradictions.append(
                        {
                            "field": f"observed_versions.{field}",
                            "locked": expected,
                            "recorded": str(actual),
                        }
                    )
        if missing or contradictions:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "development_provenance",
                    cast(
                        Mapping[str, CanonicalValue],
                        {"missing": missing, "contradictions": contradictions},
                    ),
                )
            )
    else:
        manifest = declared.scored_manifest
        lock = declared.scored_lock
        if manifest is None or lock is None:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "scored_provenance_missing",
                    {
                        "missing": [
                            name
                            for name, value in (
                                ("approved_scored_hardware_manifest", manifest),
                                ("native_linux_arm64_scored_image_lock", lock),
                            )
                            if value is None
                        ]
                    },
                )
            )
        else:
            comparison = compare_run_record(run, manifest, lock)
            scored_exact_match = comparison.exact_match
            if comparison.invalid:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "scored_hardware_identity_mismatch",
                        {
                            "manifest_id": manifest.manifest_id,
                            "manifest_content_hash": manifest.content_hash,
                            "missing": list(comparison.missing_facts),
                            "mismatches": [item.as_dict() for item in comparison.mismatches],
                        },
                    )
                )

    run_kind = run.get("run_kind")
    if run_kind in {"verification", "mutated"}:
        settings = run.get("applied_prover_settings", {})
        settings_map = settings if isinstance(settings, Mapping) else {}
        mutation = run.get("mutation")
        omit = {"solver_seed"} if run_kind == "mutated" else set()
        differences = _difference(declared.prover_settings, settings_map, omit=omit)
        if differences:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "prover_settings_mismatch",
                    {"differences": cast(list[CanonicalValue], differences)},
                )
            )
        raw_solver_set = run.get("solver_set", ())
        actual_solvers = (
            tuple(str(item) for item in raw_solver_set)
            if isinstance(raw_solver_set, Sequence) and not isinstance(raw_solver_set, (str, bytes))
            else ()
        )
        expected_names = tuple(item.split("@", 1)[0] for item in declared.solver_set)
        actual_names = tuple(item.split("@", 1)[0] for item in actual_solvers)
        mutation_family = mutation.get("family") if isinstance(mutation, Mapping) else None
        if actual_solvers != declared.solver_set and not (
            mutation_family == "solver_version_change" and actual_names == expected_names
        ):
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "solver_set_mismatch",
                    {"declared": list(declared.solver_set), "recorded": list(actual_solvers)},
                )
            )
    if run_kind in {"test_vector", "performance"}:
        raw_flags = run.get("compiler_flags", ())
        actual_flags = (
            tuple(str(item) for item in raw_flags)
            if isinstance(raw_flags, Sequence) and not isinstance(raw_flags, (str, bytes))
            else ()
        )
        if actual_flags != declared.compiler_flags:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "compiler_flags_mismatch",
                    {"declared": list(declared.compiler_flags), "recorded": list(actual_flags)},
                )
            )

    raw_limits = run.get("in_source_limits", ())
    if isinstance(raw_limits, Sequence) and not isinstance(raw_limits, (str, bytes)):
        for occurrence in raw_limits:
            if not isinstance(occurrence, Mapping):
                continue
            kind = occurrence.get("kind")
            value = occurrence.get("value")
            cap = declared.in_source_limit_caps.get(str(kind))
            line = occurrence.get("line", 0)
            line_number = line if isinstance(line, int) and not isinstance(line, bool) else 0
            if isinstance(value, int) and cap is not None and value > cap:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "in_source_limit_exceeded",
                        {
                            "kind": str(kind),
                            "value": value,
                            "cap": cap,
                            "file": str(occurrence.get("file", "")),
                            "line": line_number,
                        },
                    )
                )

    hardware = run.get("hardware_id")
    if (
        not development
        and declared.scored_manifest is None
        and hardware not in declared.hardware_ids
    ):
        reasons.append(
            ExclusionReason(
                ExclusionClass.INVALID,
                "hardware_class_mismatch",
                {"hardware_id": str(hardware), "declared_hardware_class": declared.hardware_class},
            )
        )
    for field, approved in (
        ("corpus_commit", declared.corpus_commit),
        ("config_commit", declared.config_commit),
    ):
        recorded = run.get(field)
        if approved is None or recorded != approved:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "unapproved_commit",
                    {"kind": field, "recorded": str(recorded), "approved": approved},
                )
            )
    declaration: dict[str, CanonicalValue] = {
        "container_image_digest": expected_digest,
        "prover_settings": dict(declared.prover_settings),
        "solver_set": list(declared.solver_set),
        "compiler_flags": list(declared.compiler_flags),
        "hardware_class": declared.hardware_class,
        "corpus_commit": declared.corpus_commit,
        "config_commit": declared.config_commit,
    }
    if declared.scored_manifest is not None:
        declaration["scored_hardware_manifest"] = {
            "manifest_id": declared.scored_manifest.manifest_id,
            "content_hash": declared.scored_manifest.content_hash,
        }
    if declared.scored_lock is not None:
        declaration["scored_image_lock"] = {
            "platform": declared.scored_lock.platform,
            "platform_manifest_digest": declared.scored_lock.platform_manifest_digest,
            "base_platform_manifest_digest": declared.scored_lock.base_platform_manifest_digest,
            "input_closure_hash": declared.scored_lock.input_closure_hash,
        }
    return EnvironmentCheck(
        "failed" if reasons else "passed",
        declaration,
        tuple(reasons),
        scored_hardware_exact_match=scored_exact_match,
    )
