"""Commit-pinned Harness configuration loading and validation."""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Mapping
from importlib.resources import files
from types import MappingProxyType
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, FormatChecker

from harness.config.model import AnalysisMetric, Config, Confirmation
from harness.development.platforms import ImageLockError, load_image_locks
from harness.worker.hardware_manifest import (
    HardwareManifestError,
    ScoredHardwareIdentityManifest,
    load_hardware_manifest,
)


class ConfigError(ValueError):
    """Raised when versioned configuration does not satisfy its schema."""


class CommitReader(Protocol):
    def read_file(self, commit: str, path: str) -> bytes: ...

    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]: ...


def _schema(name: str) -> dict[str, Any]:
    resource = files("harness.schemas").joinpath(name)
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))


def _validate(instance: object, schema_name: str, source: str) -> None:
    validator = Draft202012Validator(_schema(schema_name), format_checker=FormatChecker())
    errors = sorted(
        validator.iter_errors(instance), key=lambda error: tuple(str(p) for p in error.path)
    )
    if errors:
        details = []
        for error in errors:
            path = ".".join(str(part) for part in error.absolute_path) or "<root>"
            details.append(f"{source}:{path}: {error.message}")
        raise ConfigError("\n".join(details))


def _toml(data: bytes, source: str) -> dict[str, Any]:
    try:
        return tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"invalid TOML in {source}: {error}") from error


def load_config(repo: CommitReader, commit: str) -> Config:
    """Load and validate configuration solely from *commit*.

    Working-tree edits are intentionally invisible because all bytes come from
    ``repo.read_file`` or ``repo.read_tree`` with the requested commit.
    """
    main_path = "config/harness.toml"
    raw = _toml(repo.read_file(commit, main_path), main_path)
    _validate(raw, "harness_configuration.schema.json", main_path)

    lock_path_value = raw.get("image_lock_file")
    lock_hash_value = raw.get("image_lock_sha256")
    if not isinstance(lock_path_value, str) or not lock_path_value.startswith("config/"):
        raise ConfigError("config/harness.toml:image_lock_file must name a config/ path")
    lock_bytes = repo.read_file(commit, lock_path_value)
    actual_lock_hash = hashlib.sha256(lock_bytes).hexdigest()
    if lock_hash_value != actual_lock_hash:
        raise ConfigError(
            f"{lock_path_value}: SHA-256 mismatch: expected {lock_hash_value}, "
            f"observed {actual_lock_hash}"
        )
    try:
        image_locks = load_image_locks(lock_bytes)
    except ImageLockError as error:
        raise ConfigError(f"{lock_path_value}: {error}") from error

    manifest_declaration = raw.get("scored_hardware_manifest")
    if not isinstance(manifest_declaration, Mapping):
        raise ConfigError("config/harness.toml:scored_hardware_manifest must be a table")
    manifest_status = manifest_declaration.get("status")
    scored_manifest: ScoredHardwareIdentityManifest | None = None
    if manifest_status == "approved":
        manifest_path = manifest_declaration.get("file")
        expected_content_hash = manifest_declaration.get("content_hash")
        if not isinstance(manifest_path, str) or not manifest_path.startswith("config/"):
            raise ConfigError("approved scored hardware manifest must name a config/ file")
        try:
            scored_manifest = load_hardware_manifest(repo.read_file(commit, manifest_path))
        except (KeyError, HardwareManifestError) as error:
            raise ConfigError(f"{manifest_path}: {error}") from error
        _validate(
            scored_manifest.as_dict(),
            "scored_hardware_identity_manifest.schema.json",
            manifest_path,
        )
        if scored_manifest.content_hash != expected_content_hash:
            raise ConfigError(
                f"{manifest_path}: content hash mismatch: expected {expected_content_hash}, "
                f"observed {scored_manifest.content_hash}"
            )
    elif manifest_status != "pending-approval":
        raise ConfigError("scored hardware manifest status must be approved or pending-approval")

    analysis_path = "config/analysis_plan.toml"
    analysis_raw = _toml(repo.read_file(commit, analysis_path), analysis_path)
    _validate(analysis_raw, "analysis_plan.schema.json", analysis_path)

    manual_fields_path = "config/manual_record_fields.toml"
    manual_fields = _toml(repo.read_file(commit, manual_fields_path), manual_fields_path)
    _validate(manual_fields, "manual_record_fields.schema.json", manual_fields_path)

    confirmation_files = repo.read_tree(commit, "config/confirmations")
    confirmations: dict[str, Confirmation] = {}
    for path, content in sorted(confirmation_files.items()):
        if not path.endswith(".toml"):
            continue
        value = _toml(content, path)
        _validate(value, "confirmations.schema.json", path)
        item = cast(str, value["item"])
        expected_item = path.rsplit("/", 1)[-1].removesuffix(".toml")
        if item != expected_item:
            raise ConfigError(f"{path}: item must match filename {expected_item!r}")
        if item in confirmations:
            raise ConfigError(f"duplicate confirmation item {item!r}")
        confirmations[item] = Confirmation(
            item=item,
            status=cast(str, value["status"]),
            tool_version=cast(str, value["tool_version"]),
            image_digest=cast(str, value["image_digest"]),
            evidence_artifact_hashes=tuple(cast(list[str], value["evidence_artifact_hashes"])),
            values=MappingProxyType(cast(dict[str, Any], value["values"])),
        )

    required_confirmations = {"gnatprove_invocation", "verus_invocation"} | {
        chr(code) for code in range(ord("A"), ord("P") + 1)
    }
    missing = sorted(required_confirmations - confirmations.keys())
    if missing:
        raise ConfigError(f"missing confirmation files: {', '.join(missing)}")

    metrics: dict[str, AnalysisMetric] = {}
    for value in cast(list[dict[str, Any]], analysis_raw["metrics"]):
        metric = AnalysisMetric(
            name=cast(str, value["name"]),
            primary_model=cast(str, value["primary_model"]),
            sample_allows_primary=cast(bool, value["sample_allows_primary"]),
            secondary_paired_test=cast(str, value["secondary_paired_test"]),
            mcnemar_binary=cast(str | None, value.get("mcnemar_binary")),
            wilcoxon_aggregation=cast(str, value["wilcoxon_aggregation"]),
            effect_size=cast(str, value["effect_size"]),
            bootstrap_confidence_level=cast(str, value["bootstrap_confidence_level"]),
            bootstrap_resamples=cast(int, value["bootstrap_resamples"]),
            holm_family=cast(str, value["holm_family"]),
        )
        metrics[metric.name] = metric

    cores = cast(dict[str, Any], raw["cores"])
    return Config(
        repository_commit=commit,
        schema_version=cast(int, raw["schema_version"]),
        verification_core_count=cast(int, cores["verification_runs"]),
        performance_core=cast(int, cores["performance"]),
        track7_cores=tuple(cast(list[int], cores["track7_performance"])),
        decimal_precision=cast(int, raw["decimal_precision"]),
        raw=MappingProxyType(raw),
        confirmations=MappingProxyType(confirmations),
        analysis_plan=MappingProxyType(metrics),
        manual_record_fields=MappingProxyType(manual_fields),
        image_locks=image_locks,
        scored_manifest_status=cast(str, manifest_status),
        scored_hardware_manifest=scored_manifest,
    )


def validate_prover_settings(tool: str, settings: Mapping[str, object], source: str) -> None:
    """Validate one per-Task Prover_Settings document."""
    if tool not in {"spark", "verus"}:
        raise ConfigError(f"unknown prover settings tool {tool!r}")
    _validate(settings, f"prover_settings/{tool}.schema.json", source)
