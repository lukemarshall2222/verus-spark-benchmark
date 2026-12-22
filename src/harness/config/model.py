"""Typed, immutable views of the versioned Harness configuration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from harness.development.platforms import ImageLockSet
from harness.worker.hardware_manifest import ScoredHardwareIdentityManifest


class UnconfirmedError(RuntimeError):
    """Raised when code requests an unconfirmed tool behavior."""


@dataclass(frozen=True, slots=True)
class Confirmation:
    item: str
    status: str
    tool_version: str
    image_digest: str
    evidence_artifact_hashes: tuple[str, ...]
    values: Mapping[str, Any]

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"


@dataclass(frozen=True, slots=True)
class AnalysisMetric:
    name: str
    primary_model: str
    sample_allows_primary: bool
    secondary_paired_test: str
    mcnemar_binary: str | None
    wilcoxon_aggregation: str
    effect_size: str
    bootstrap_confidence_level: str
    bootstrap_resamples: int
    holm_family: str


@dataclass(frozen=True, slots=True)
class Config:
    """Validated configuration loaded entirely from one Git commit."""

    repository_commit: str
    schema_version: int
    verification_core_count: int
    performance_core: int
    track7_cores: tuple[int, ...]
    decimal_precision: int
    raw: Mapping[str, Any]
    confirmations: Mapping[str, Confirmation]
    analysis_plan: Mapping[str, AnalysisMetric]
    manual_record_fields: Mapping[str, Any]
    image_locks: ImageLockSet
    scored_manifest_status: str = "pending-approval"
    scored_hardware_manifest: ScoredHardwareIdentityManifest | None = None

    def confirmation(self, item: str, *, required: bool = True) -> Confirmation:
        """Return a behavior confirmation, rejecting required unconfirmed items."""
        try:
            value = self.confirmations[item]
        except KeyError as error:
            raise UnconfirmedError(f"required confirmation {item!r} is missing") from error
        if required and not value.confirmed:
            raise UnconfirmedError(f"confirmation {item!r} has status {value.status!r}")
        return value
