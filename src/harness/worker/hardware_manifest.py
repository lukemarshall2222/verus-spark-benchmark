"""Canonical scored controller/guest hardware identity manifests."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import cast

from harness.canonical import CanonicalValue, encode
from harness.development.platforms import OCIPlatformIdentity
from harness.hashing import sha256_hex
from harness.worker.controller_probe import ControllerObservation
from harness.worker.guest_probe import GuestObservation

ORDINARY_LOAD_POLICY = "ordinary-scored"
CONFIRMATION_LOAD_POLICY = "functional-adapter-confirmation"
FUNCTIONAL_ADAPTER_CONFIRMATION = "functional_adapter_confirmation"
ORDINARY_RUN_PURPOSES = frozenset(
    {
        "verification",
        "participant",
        "mutation",
        "performance",
        "maintenance",
        "reproduction",
        "Headline_Result",
    }
)

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class HardwareManifestError(ValueError):
    """Raised when a scored manifest is incomplete, unreviewed, or tampered."""


@dataclass(frozen=True, slots=True)
class PowerThermalLoadPolicy:
    ac_power_required: bool
    power_mode: str
    allowed_thermal_states: tuple[str, ...]
    maximum_load_1m: str
    maximum_load_5m: str

    def __post_init__(self) -> None:
        if not self.ac_power_required:
            raise HardwareManifestError("scored policy must require AC power")
        if not self.power_mode or not self.allowed_thermal_states:
            raise HardwareManifestError("power mode and thermal states must be declared")
        for name, value in (
            ("maximum_load_1m", self.maximum_load_1m),
            ("maximum_load_5m", self.maximum_load_5m),
        ):
            try:
                parsed = float(value)
            except ValueError as error:
                raise HardwareManifestError(f"{name} must be a decimal string") from error
            if parsed < 0:
                raise HardwareManifestError(f"{name} must be non-negative")

    def as_dict(self) -> dict[str, CanonicalValue]:
        return {
            "ac_power_required": self.ac_power_required,
            "power_mode": self.power_mode,
            "allowed_thermal_states": list(self.allowed_thermal_states),
            "maximum_load_1m": self.maximum_load_1m,
            "maximum_load_5m": self.maximum_load_5m,
        }


@dataclass(frozen=True, slots=True)
class ScoredHardwareIdentityManifest:
    schema_version: int
    manifest_id: str
    controller: Mapping[str, CanonicalValue]
    podman: Mapping[str, CanonicalValue]
    guest: Mapping[str, CanonicalValue]
    allocation: Mapping[str, CanonicalValue]
    cgroup: Mapping[str, CanonicalValue]
    cpusets: Mapping[str, CanonicalValue]
    power_thermal_load_policy: Mapping[str, CanonicalValue]
    oci_platform: str
    image: Mapping[str, CanonicalValue]
    reviewed_by: tuple[str, ...]
    content_hash: str
    controller_load_policies: Mapping[str, CanonicalValue] | None = None
    load_policy_selection: Mapping[str, CanonicalValue] | None = None
    policy_amendment: Mapping[str, CanonicalValue] | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {1, 2}:
            raise HardwareManifestError("hardware manifest schema_version must be 1 or 2")
        if not self.manifest_id:
            raise HardwareManifestError("hardware manifest identifier must not be empty")
        if self.oci_platform != "linux/arm64":
            raise HardwareManifestError("scored hardware manifest requires linux/arm64")
        if self.content_hash and not _DIGEST.fullmatch(self.content_hash):
            raise HardwareManifestError("hardware manifest content_hash must be lowercase SHA-256")
        for name, value in (
            ("controller", self.controller),
            ("podman", self.podman),
            ("guest", self.guest),
            ("allocation", self.allocation),
            ("cgroup", self.cgroup),
            ("cpusets", self.cpusets),
            ("power_thermal_load_policy", self.power_thermal_load_policy),
            ("image", self.image),
        ):
            if not value or any(item is None or item == "" for item in value.values()):
                raise HardwareManifestError(f"hardware manifest {name} facts are incomplete")
        if self.schema_version == 2:
            self._validate_load_policy_amendment()

    def _validate_load_policy_amendment(self) -> None:
        policies = self.controller_load_policies
        selection = self.load_policy_selection
        amendment = self.policy_amendment
        if not isinstance(policies, Mapping) or not isinstance(selection, Mapping):
            raise HardwareManifestError("schema 2 requires controller load policies and selection")
        if not isinstance(amendment, Mapping):
            raise HardwareManifestError("schema 2 requires an auditable policy amendment")
        if set(policies) != {ORDINARY_LOAD_POLICY, CONFIRMATION_LOAD_POLICY}:
            raise HardwareManifestError(
                "schema 2 requires exactly the ordinary and confirmation load policies"
            )
        expected_selection = {
            **{purpose: ORDINARY_LOAD_POLICY for purpose in ORDINARY_RUN_PURPOSES},
            FUNCTIONAL_ADAPTER_CONFIRMATION: CONFIRMATION_LOAD_POLICY,
        }
        if dict(selection) != expected_selection:
            raise HardwareManifestError(
                "load-policy selection must isolate functional confirmations"
            )
        for policy_id, raw in policies.items():
            if not isinstance(raw, Mapping):
                raise HardwareManifestError(f"load policy {policy_id!r} must be an object")
            for field in ("maximum_load_1m", "maximum_load_5m"):
                value = raw.get(field)
                try:
                    parsed = float(str(value))
                except (TypeError, ValueError) as error:
                    raise HardwareManifestError(
                        f"load policy {policy_id!r} {field} must be a decimal string"
                    ) from error
                if parsed < 0:
                    raise HardwareManifestError(
                        f"load policy {policy_id!r} {field} must be non-negative"
                    )
        ordinary = policies[ORDINARY_LOAD_POLICY]
        confirmation = policies[CONFIRMATION_LOAD_POLICY]
        assert isinstance(ordinary, Mapping) and isinstance(confirmation, Mapping)
        if ordinary.get("maximum_load_1m") != "8.00" or ordinary.get("maximum_load_5m") != "8.00":
            raise HardwareManifestError("ordinary scored load limits must remain 8.00")
        if (
            confirmation.get("maximum_load_1m") != "32.00"
            or confirmation.get("maximum_load_5m") != "32.00"
        ):
            raise HardwareManifestError("confirmation-only load limits must be 32.00")
        for field in ("reason", "reviewer", "timestamp", "prior_content_hash"):
            value = amendment.get(field)
            if not isinstance(value, str) or not value:
                raise HardwareManifestError(f"policy amendment must record {field}")
        prior = str(amendment["prior_content_hash"])
        if not _DIGEST.fullmatch(prior):
            raise HardwareManifestError("policy amendment prior_content_hash must be SHA-256")

    def load_policy(self, run_purpose: str) -> tuple[str, Mapping[str, CanonicalValue]]:
        """Return the declared controller-load policy for one exact run purpose."""

        if self.schema_version == 1:
            return ORDINARY_LOAD_POLICY, self.power_thermal_load_policy
        selection = self.load_policy_selection
        policies = self.controller_load_policies
        assert isinstance(selection, Mapping) and isinstance(policies, Mapping)
        policy_id = selection.get(run_purpose)
        if not isinstance(policy_id, str):
            raise HardwareManifestError(
                f"no controller-load policy for run purpose {run_purpose!r}"
            )
        raw = policies.get(policy_id)
        if not isinstance(raw, Mapping):
            raise HardwareManifestError(f"selected controller-load policy {policy_id!r} is missing")
        return policy_id, cast(Mapping[str, CanonicalValue], raw)

    @property
    def approved(self) -> bool:
        return bool(self.reviewed_by) and bool(self.content_hash) and verify_manifest_hash(self)

    def hash_payload(self) -> dict[str, CanonicalValue]:
        payload: dict[str, CanonicalValue] = {
            "schema_version": self.schema_version,
            "manifest_id": self.manifest_id,
            "controller": dict(self.controller),
            "podman": dict(self.podman),
            "guest": dict(self.guest),
            "allocation": dict(self.allocation),
            "cgroup": dict(self.cgroup),
            "cpusets": dict(self.cpusets),
            "power_thermal_load_policy": dict(self.power_thermal_load_policy),
            "oci_platform": self.oci_platform,
            "image": dict(self.image),
            "reviewed_by": list(self.reviewed_by),
        }
        if self.schema_version == 2:
            assert self.controller_load_policies is not None
            assert self.load_policy_selection is not None
            assert self.policy_amendment is not None
            payload["controller_load_policies"] = dict(self.controller_load_policies)
            payload["load_policy_selection"] = dict(self.load_policy_selection)
            payload["policy_amendment"] = dict(self.policy_amendment)
        return payload

    def as_dict(self) -> dict[str, CanonicalValue]:
        return {**self.hash_payload(), "content_hash": self.content_hash}


@dataclass(frozen=True, slots=True)
class ApprovedManifestRef:
    manifest_id: str
    content_hash: str
    reviewers: tuple[str, ...]


def _cpuset(values: Sequence[int]) -> str:
    cpus = tuple(values)
    if not cpus or any(isinstance(value, bool) or value < 0 for value in cpus):
        raise HardwareManifestError("cpusets require non-negative CPU identifiers")
    if len(set(cpus)) != len(cpus):
        raise HardwareManifestError("cpusets cannot contain duplicate CPU identifiers")
    ordered = tuple(sorted(cpus))
    ranges: list[str] = []
    start = previous = ordered[0]
    for value in ordered[1:]:
        if value == previous + 1:
            previous = value
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = value
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(ranges)


def manifest_hash(manifest: ScoredHardwareIdentityManifest) -> str:
    return sha256_hex(encode(manifest.hash_payload()))


def verify_manifest_hash(manifest: ScoredHardwareIdentityManifest) -> bool:
    return bool(manifest.content_hash) and manifest.content_hash == manifest_hash(manifest)


def build_hardware_manifest(
    manifest_id: str,
    controller: ControllerObservation,
    guest: GuestObservation,
    policy: PowerThermalLoadPolicy,
    image_lock: OCIPlatformIdentity,
    *,
    verification_cpuset: Sequence[int],
    performance_cpuset: Sequence[int],
    track7_cpuset: Sequence[int],
) -> ScoredHardwareIdentityManifest:
    """Build an unapproved canonical manifest from strict observations."""

    if image_lock.execution_profile != "ordinary" or image_lock.platform != "linux/arm64":
        raise HardwareManifestError("manifest image lock must be ordinary native linux/arm64")
    if guest.guest_architecture != "arm64" or guest.emulation_mode != "none":
        raise HardwareManifestError("manifest guest must be native ARM64 without emulation")
    if guest.cgroup_version != "v2":
        raise HardwareManifestError("manifest guest must use cgroup v2")
    if guest.cgroup_mode == "delegated" and not guest.delegated_cgroup_confirmed:
        raise HardwareManifestError("delegated cgroups require scored enforcement confirmation")
    manifest = ScoredHardwareIdentityManifest(
        schema_version=1,
        manifest_id=manifest_id,
        controller=controller.identity_fields(),
        podman=guest.podman_fields(),
        guest=guest.guest_fields(),
        allocation={
            "cpu_count": guest.allocated_cpu_count,
            "memory_bytes": guest.allocated_memory_bytes,
        },
        cgroup={
            "version": guest.cgroup_version,
            "mode": guest.cgroup_mode,
            "delegated_enforcement_confirmed": guest.delegated_cgroup_confirmed,
        },
        cpusets={
            "verification": _cpuset(verification_cpuset),
            "performance": _cpuset(performance_cpuset),
            "track7": _cpuset(track7_cpuset),
        },
        power_thermal_load_policy=policy.as_dict(),
        oci_platform="linux/arm64",
        image={
            "platform_manifest_digest": image_lock.platform_manifest_digest,
            "index_digest": image_lock.index_digest or "not-applicable",
            "base_platform_manifest_digest": image_lock.base_platform_manifest_digest,
            "input_closure_hash": image_lock.input_closure_hash,
            "observed_versions": dict(image_lock.observed_versions),
        },
        reviewed_by=(),
        content_hash="",
    )
    return replace(manifest, content_hash=manifest_hash(manifest))


def approve_hardware_manifest(
    manifest: ScoredHardwareIdentityManifest, reviewers: Sequence[str]
) -> tuple[ScoredHardwareIdentityManifest, ApprovedManifestRef]:
    """Attach explicit review identities and hash the approved canonical content."""

    names = tuple(sorted(set(reviewers)))
    if not names or any(not name.strip() for name in names):
        raise HardwareManifestError("hardware manifest approval requires named reviewers")
    if manifest.content_hash and not verify_manifest_hash(manifest):
        raise HardwareManifestError("cannot approve a manifest whose content hash is invalid")
    approved = replace(manifest, reviewed_by=names, content_hash="")
    approved = replace(approved, content_hash=manifest_hash(approved))
    reference = ApprovedManifestRef(approved.manifest_id, approved.content_hash, names)
    return approved, reference


def load_hardware_manifest(data: bytes) -> ScoredHardwareIdentityManifest:
    try:
        raw = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HardwareManifestError("hardware manifest is not valid JSON") from error
    if not isinstance(raw, Mapping):
        raise HardwareManifestError("hardware manifest JSON must be an object")
    required_maps = (
        "controller",
        "podman",
        "guest",
        "allocation",
        "cgroup",
        "cpusets",
        "power_thermal_load_policy",
        "image",
    )
    mappings: dict[str, Mapping[str, CanonicalValue]] = {}
    for name in required_maps:
        value = raw.get(name)
        if not isinstance(value, Mapping):
            raise HardwareManifestError(f"hardware manifest {name} must be an object")
        mappings[name] = cast(Mapping[str, CanonicalValue], value)
    optional_maps = (
        "controller_load_policies",
        "load_policy_selection",
        "policy_amendment",
    )
    optional_mappings: dict[str, Mapping[str, CanonicalValue] | None] = {}
    for name in optional_maps:
        value = raw.get(name)
        if value is not None and not isinstance(value, Mapping):
            raise HardwareManifestError(f"hardware manifest {name} must be an object")
        optional_mappings[name] = cast(Mapping[str, CanonicalValue] | None, value)
    reviewed = raw.get("reviewed_by")
    if not isinstance(reviewed, list) or not all(isinstance(item, str) for item in reviewed):
        raise HardwareManifestError("hardware manifest reviewed_by must be a string array")
    manifest = ScoredHardwareIdentityManifest(
        schema_version=int(raw.get("schema_version", 0)),
        manifest_id=str(raw.get("manifest_id", "")),
        controller=mappings["controller"],
        podman=mappings["podman"],
        guest=mappings["guest"],
        allocation=mappings["allocation"],
        cgroup=mappings["cgroup"],
        cpusets=mappings["cpusets"],
        power_thermal_load_policy=mappings["power_thermal_load_policy"],
        oci_platform=str(raw.get("oci_platform", "")),
        image=mappings["image"],
        reviewed_by=tuple(reviewed),
        content_hash=str(raw.get("content_hash", "")),
        controller_load_policies=optional_mappings["controller_load_policies"],
        load_policy_selection=optional_mappings["load_policy_selection"],
        policy_amendment=optional_mappings["policy_amendment"],
    )
    if not manifest.approved:
        raise HardwareManifestError(
            "hardware manifest is unreviewed or its content hash is invalid"
        )
    return manifest
