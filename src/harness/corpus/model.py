"""Frozen models for corpus Task definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Tool(StrEnum):
    SPARK = "spark"
    VERUS = "verus"


class Condition(StrEnum):
    PRIMARY = "primary"
    Z3_ONLY = "z3_only"


class PropertyLevel(StrEnum):
    ABSENCE_OF_RUNTIME_ERRORS = "absence_of_runtime_errors"
    FUNCTIONAL_CORRECTNESS = "functional_correctness"


class IntegerSemantics(StrEnum):
    MACHINE = "machine"
    MATHEMATICAL = "mathematical"


@dataclass(frozen=True, slots=True)
class Provenance:
    source_collection: str
    original_tool: str
    port: str
    source_item_identifier: str | None = None
    source_repository_url: str | None = None
    source_repository_commit: str | None = None


@dataclass(frozen=True, slots=True)
class HashedPath:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class PerformanceInput:
    path: str
    size_label: str | None
    expected_output_checksum: str
    inner_loop_count: int
    per_repetition_time_limit_ms: int


@dataclass(frozen=True, slots=True)
class StressTest:
    path: str
    invariants: tuple[str, ...]
    schedule_count: int


@dataclass(frozen=True, slots=True)
class EscapeHatchPermission:
    kind: str
    maximum: int | None = None


@dataclass(frozen=True, slots=True)
class EscapeHatchPolicy:
    forbid_all: bool
    permitted: tuple[EscapeHatchPermission, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    task_id: str
    track: int
    property_levels: tuple[PropertyLevel, ...]
    integer_semantics: IntegerSemantics
    track5_selected: bool
    track6_selected: bool
    provenance: Provenance
    topics: tuple[str, ...]
    runtime_depends_on_input_size: bool
    frame_condition_opt_in: bool | None
    test_vector_time_limit_ms: int
    matched_task_set: str
    translations: dict[str, tuple[str, ...]] = field(default_factory=dict)
    neutral_specification: tuple[str, ...] = ()
    prover_settings: dict[str, dict[str, str]] = field(default_factory=dict)
    build_files: dict[str, tuple[HashedPath, ...]] = field(default_factory=dict)
    test_drivers: dict[str, HashedPath] = field(default_factory=dict)
    test_vectors: tuple[str, ...] = ()
    performance_inputs: tuple[PerformanceInput, ...] = ()
    stress_tests: tuple[StressTest, ...] = ()
    in_source_limit_caps: dict[str, dict[str, int]] = field(default_factory=dict)
    escape_hatch_policy: dict[str, EscapeHatchPolicy] = field(default_factory=dict)
    starting_code: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unverified_baselines: dict[str, str] = field(default_factory=dict)
    change_request_series: str | None = None
    track4_source_url: str | None = None
    track4_licence: str | None = None
    track4_basis_of_realism: str | None = None


@dataclass(frozen=True, slots=True)
class ChangeRequestDefinition:
    identifier: str
    task_id: str
    position: int
    description: str
    changes_neutral_specification: bool
    tool_patches: dict[str, str]
    changed_specification_parts: tuple[str, ...]
    added_test_vectors: tuple[str, ...]
    reference_repaired_versions: dict[str, str]


@dataclass(frozen=True, slots=True)
class RecordedSpecElement:
    qualified_name: str
    kind: str
    element_hash: str
    file: str
    first_line: int
    last_line: int


@dataclass(frozen=True, slots=True)
class AcceptedTaskVersion:
    task_id: str
    version: int
    version_id: str
    repository_commit: str
    definition: TaskDefinition
    neutral_spec_hash: str
    translation_hashes: dict[str, str]
    specification_elements: dict[str, tuple[RecordedSpecElement, ...]]
    kloc: dict[str, str]
    needs_new_equivalence_sign_off: bool
    manifest: dict[str, Any]

    def neutral_specification_part(self) -> tuple[str, ...]:
        return self.definition.neutral_specification

    def translation_part(self, tool: str) -> tuple[str, ...] | None:
        return self.definition.translations.get(tool)


@dataclass(frozen=True, slots=True)
class Corpus:
    versions: dict[str, tuple[AcceptedTaskVersion, ...]]

    @property
    def current(self) -> dict[str, AcceptedTaskVersion]:
        return {task_id: versions[-1] for task_id, versions in self.versions.items() if versions}

    def task(self, task_id: str, version: int | None = None) -> AcceptedTaskVersion:
        candidates = self.versions[task_id]
        if version is None:
            return candidates[-1]
        for candidate in candidates:
            if candidate.version == version:
                return candidate
        raise KeyError((task_id, version))


TomlTable = dict[str, Any]
