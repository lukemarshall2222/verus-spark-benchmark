"""Timing-comparability handling for on-class and off-class reproductions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from harness.development.platforms import OCIPlatformIdentity
from harness.worker.comparability import compare_run_record
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest


@dataclass(frozen=True, slots=True)
class ReproductionTimingComparison:
    recorded_ms: int | None
    reproduced_ms: int | None
    delta_ms: int | None
    within_tolerance: bool | None
    comparable: bool
    classification: str
    recorded_manifest_id: str | None
    reproduced_manifest_id: str | None
    mismatch_fields: tuple[str, ...]


def compare_reproduction_timing(
    original: Mapping[str, object],
    reproduction: Mapping[str, object],
    *,
    field: str,
    tolerance_percent: int,
    manifest: ScoredHardwareIdentityManifest,
    lock: OCIPlatformIdentity,
) -> ReproductionTimingComparison:
    """Keep functional reproduction valid while marking off-class timing noncomparable."""

    if tolerance_percent < 0:
        raise ValueError("timing tolerance must be non-negative")
    recorded = original.get(field)
    reproduced = reproduction.get(field)
    recorded_ms = recorded if isinstance(recorded, int) and not isinstance(recorded, bool) else None
    reproduced_ms = (
        reproduced if isinstance(reproduced, int) and not isinstance(reproduced, bool) else None
    )
    delta = (
        reproduced_ms - recorded_ms
        if recorded_ms is not None and reproduced_ms is not None
        else None
    )
    classification = compare_run_record(reproduction, manifest, lock)
    original_ref = original.get("hardware_manifest")
    original_manifest = original_ref if isinstance(original_ref, Mapping) else {}
    reproduced_ref = reproduction.get("hardware_manifest")
    reproduced_manifest = reproduced_ref if isinstance(reproduced_ref, Mapping) else {}
    same_recorded_manifest = (
        original_manifest.get("manifest_id") == manifest.manifest_id
        and original_manifest.get("content_hash") == manifest.content_hash
    )
    comparable = classification.exact_match and same_recorded_manifest
    within: bool | None = None
    if comparable and recorded_ms is not None and reproduced_ms is not None:
        allowance = recorded_ms * tolerance_percent // 100
        within = abs(reproduced_ms - recorded_ms) <= allowance
    mismatch_fields = tuple(
        sorted(
            {
                *classification.missing_facts,
                *(item.field for item in classification.mismatches),
                *(() if same_recorded_manifest else ("original.hardware_manifest",)),
            }
        )
    )
    return ReproductionTimingComparison(
        recorded_ms,
        reproduced_ms,
        delta,
        within,
        comparable,
        "benchmark-comparable" if comparable else "outside-hardware-class-noncomparable",
        str(original_manifest.get("manifest_id")) if original_manifest else None,
        str(reproduced_manifest.get("manifest_id")) if reproduced_manifest else None,
        mismatch_fields,
    )
