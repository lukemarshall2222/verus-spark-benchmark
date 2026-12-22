"""Pinned environment, settings, and approval checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.gate.decision import ExclusionClass, ExclusionReason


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


@dataclass(frozen=True, slots=True)
class EnvironmentCheck:
    result: str
    declared: Mapping[str, CanonicalValue]
    reasons: tuple[ExclusionReason, ...]

    def as_record(self) -> dict[str, CanonicalValue]:
        return {"result": self.result, "declared": dict(self.declared)}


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
    recorded_digest = run.get("container_image_digest")
    if recorded_digest != declared.image_digest:
        reasons.append(
            ExclusionReason(
                ExclusionClass.INVALID,
                "container_image_mismatch",
                {"pinned": declared.image_digest, "recorded": str(recorded_digest)},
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
    if hardware not in declared.hardware_ids:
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
        "container_image_digest": declared.image_digest,
        "prover_settings": dict(declared.prover_settings),
        "solver_set": list(declared.solver_set),
        "compiler_flags": list(declared.compiler_flags),
        "hardware_class": declared.hardware_class,
        "corpus_commit": declared.corpus_commit,
        "config_commit": declared.config_commit,
    }
    return EnvironmentCheck("failed" if reasons else "passed", declaration, tuple(reasons))
