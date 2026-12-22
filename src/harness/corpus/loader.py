"""Load immutable accepted Corpus versions from signed Task tags."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from typing import Any, Protocol, cast

from harness.corpus.model import (
    AcceptedTaskVersion,
    Corpus,
    EscapeHatchPermission,
    EscapeHatchPolicy,
    HashedPath,
    IntegerSemantics,
    PerformanceInput,
    PropertyLevel,
    Provenance,
    RecordedSpecElement,
    StressTest,
    TaskDefinition,
)


class CorpusRepository(Protocol):
    def read_file(self, commit: str, path: str) -> bytes: ...
    def list_tags(self, pattern: str = "*") -> tuple[str, ...]: ...
    def tag_message(self, tag: str) -> str: ...
    def resolve(self, revision: str) -> str: ...


class CorpusLoadError(ValueError):
    pass


def _definition(raw: Mapping[str, Any]) -> TaskDefinition:
    provenance = cast(Mapping[str, Any], raw["provenance"])
    policies: dict[str, EscapeHatchPolicy] = {}
    for tool, value in cast(Mapping[str, Mapping[str, Any]], raw["escape_hatch_policy"]).items():
        policies[tool] = EscapeHatchPolicy(
            forbid_all=cast(bool, value["forbid_all"]),
            permitted=tuple(
                EscapeHatchPermission(
                    cast(str, item["kind"]), cast(int | None, item.get("maximum"))
                )
                for item in cast(list[Mapping[str, Any]], value.get("permitted", []))
            ),
        )
    return TaskDefinition(
        task_id=cast(str, raw["task_id"]),
        track=cast(int, raw["track"]),
        property_levels=tuple(
            PropertyLevel(item) for item in cast(list[str], raw["property_levels"])
        ),
        integer_semantics=IntegerSemantics(cast(str, raw["integer_semantics"])),
        track5_selected=cast(bool, raw["track5_selected"]),
        track6_selected=cast(bool, raw["track6_selected"]),
        provenance=Provenance(
            source_collection=cast(str, provenance["source_collection"]),
            original_tool=cast(str, provenance["original_tool"]),
            port=cast(str, provenance["port"]),
            source_item_identifier=cast(str | None, provenance.get("source_item_identifier")),
            source_repository_url=cast(str | None, provenance.get("source_repository_url")),
            source_repository_commit=cast(str | None, provenance.get("source_repository_commit")),
        ),
        topics=tuple(cast(list[str], raw["topics"])),
        runtime_depends_on_input_size=cast(bool, raw["runtime_depends_on_input_size"]),
        frame_condition_opt_in=cast(bool | None, raw.get("frame_condition_opt_in")),
        test_vector_time_limit_ms=cast(int, raw["test_vector_time_limit_ms"]),
        matched_task_set=cast(str, raw["matched_task_set"]),
        translations={
            key: tuple(value)
            for key, value in cast(Mapping[str, list[str]], raw["translations"]).items()
        },
        neutral_specification=tuple(cast(list[str], raw["neutral_specification"])),
        prover_settings={
            key: dict(value)
            for key, value in cast(Mapping[str, Mapping[str, str]], raw["prover_settings"]).items()
        },
        build_files={
            key: tuple(
                HashedPath(cast(str, item["path"]), cast(str, item["sha256"])) for item in value
            )
            for key, value in cast(
                Mapping[str, list[Mapping[str, Any]]], raw["build_files"]
            ).items()
        },
        test_drivers={
            key: HashedPath(cast(str, value["path"]), cast(str, value["sha256"]))
            for key, value in cast(Mapping[str, Mapping[str, Any]], raw["test_drivers"]).items()
        },
        test_vectors=tuple(
            cast(str, item["path"]) for item in cast(list[Mapping[str, Any]], raw["test_vectors"])
        ),
        performance_inputs=tuple(
            PerformanceInput(
                path=cast(str, item["path"]),
                size_label=cast(str | None, item.get("size_label")),
                expected_output_checksum=cast(str, item["expected_output_checksum"]),
                inner_loop_count=cast(int, item["inner_loop_count"]),
                per_repetition_time_limit_ms=cast(int, item["per_repetition_time_limit_ms"]),
            )
            for item in cast(list[Mapping[str, Any]], raw["performance_inputs"])
        ),
        stress_tests=tuple(
            StressTest(
                cast(str, item["path"]),
                tuple(cast(list[str], item["invariants"])),
                cast(int, item["schedule_count"]),
            )
            for item in cast(list[Mapping[str, Any]], raw.get("stress_tests", []))
        ),
        in_source_limit_caps={
            key: dict(value)
            for key, value in cast(
                Mapping[str, Mapping[str, int]], raw["in_source_limit_caps"]
            ).items()
        },
        escape_hatch_policy=policies,
        starting_code={
            key: tuple(value)
            for key, value in cast(Mapping[str, list[str]], raw.get("starting_code", {})).items()
        },
        unverified_baselines=dict(cast(Mapping[str, str], raw["unverified_baselines"])),
        change_request_series=cast(str | None, raw.get("change_request_series")),
        track4_source_url=cast(str | None, raw.get("track4_source_url")),
        track4_licence=cast(str | None, raw.get("track4_licence")),
        track4_basis_of_realism=cast(str | None, raw.get("track4_basis_of_realism")),
    )


def load_task_definition(
    repo: CorpusRepository, commit: str, task_id: str
) -> tuple[TaskDefinition, dict[str, Any]]:
    path = f"corpus/tasks/{task_id}/task.toml"
    try:
        raw = tomllib.loads(repo.read_file(commit, path).decode("utf-8"))
    except Exception as error:
        raise CorpusLoadError(f"cannot load {path}: {error}") from error
    return _definition(raw), raw


def load_corpus(repo: CorpusRepository, commit: str | None = None) -> Corpus:
    """Load every accepted Task version; *commit* limits tags to its ancestry."""

    versions: dict[str, list[AcceptedTaskVersion]] = {}
    for tag in repo.list_tags("task/*/v*"):
        parts = tag.split("/")
        if len(parts) != 3 or not parts[2].startswith("v") or not parts[2][1:].isdigit():
            continue
        task_id = parts[1]
        version = int(parts[2][1:])
        tagged_commit = repo.resolve(tag)
        if commit is not None:
            # Commit-pinned readers used in tests may not expose ancestry. A manifest
            # whose commit differs is still valid only when explicitly loading all tags.
            is_ancestor = getattr(repo, "is_ancestor", None)
            if callable(is_ancestor) and not is_ancestor(tagged_commit, commit):
                continue
        try:
            manifest = cast(dict[str, Any], json.loads(repo.tag_message(tag)))
        except (ValueError, json.JSONDecodeError) as error:
            raise CorpusLoadError(f"invalid acceptance manifest in {tag}: {error}") from error
        if (
            manifest.get("task_id") != task_id
            or manifest.get("version") != version
            or manifest.get("repository_commit") != tagged_commit
        ):
            raise CorpusLoadError(f"acceptance manifest does not match tag {tag}")
        definition, _ = load_task_definition(repo, tagged_commit, task_id)
        recorded: dict[str, tuple[RecordedSpecElement, ...]] = {}
        for key, items in cast(
            Mapping[str, list[Mapping[str, Any]]], manifest.get("specification_elements", {})
        ).items():
            recorded[key] = tuple(
                RecordedSpecElement(
                    qualified_name=cast(str, item["qualified_name"]),
                    kind=cast(str, item["kind"]),
                    element_hash=cast(str, item["element_hash"]),
                    file=cast(str, item["file"]),
                    first_line=cast(int, item["first_line"]),
                    last_line=cast(int, item["last_line"]),
                )
                for item in items
            )
        accepted = AcceptedTaskVersion(
            task_id=task_id,
            version=version,
            version_id=tag,
            repository_commit=tagged_commit,
            definition=definition,
            neutral_spec_hash=cast(str, manifest["neutral_spec_hash"]),
            translation_hashes=dict(cast(Mapping[str, str], manifest["translation_hashes"])),
            specification_elements=recorded,
            kloc=dict(cast(Mapping[str, str], manifest.get("kloc", {}))),
            needs_new_equivalence_sign_off=cast(
                bool, manifest.get("needs_new_equivalence_sign_off", True)
            ),
            manifest=manifest,
        )
        versions.setdefault(task_id, []).append(accepted)
    ordered = {
        task_id: tuple(sorted(items, key=lambda item: item.version))
        for task_id, items in versions.items()
    }
    return Corpus(ordered)
