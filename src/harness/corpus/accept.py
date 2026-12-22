"""Atomic acceptance of validated Task versions."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol, cast

from harness.canonical import decimal_str, encode
from harness.config.loader import load_config
from harness.corpus.kloc import kloc
from harness.corpus.loader import CorpusRepository, load_corpus
from harness.corpus.validate import FieldError, ValidationContext, validate_task
from harness.parsers.protocols import Formatter, ParseError, SpecElementExtractor
from harness.spec.elements import SpecElement, neutral_spec_hash, specification_hash


class AcceptanceRepository(CorpusRepository, Protocol):
    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]: ...
    def tree_hash(self, commit: str, directory: str) -> str: ...
    def create_signed_tag(self, tag: str, commit: str, message: str) -> None: ...


@dataclass(frozen=True, slots=True)
class AcceptanceWarning:
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class Accepted:
    task_id: str
    version: int
    version_id: str
    repository_commit: str
    manifest: Mapping[str, Any]
    warnings: tuple[AcceptanceWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class Rejected:
    task_id: str | None
    errors: tuple[FieldError, ...]


def _candidate_ids(repo: AcceptanceRepository, commit: str) -> tuple[str, ...]:
    paths = repo.read_tree(commit, "corpus/tasks")
    return tuple(
        sorted(
            {
                path.split("/")[2]
                for path in paths
                if path.count("/") >= 3 and path.endswith("/task.toml")
            }
        )
    )


def _part_files(
    repo: AcceptanceRepository, commit: str, task_id: str, paths: Sequence[str]
) -> dict[str, bytes]:
    values: dict[str, bytes] = {}
    for path in paths:
        values[path] = repo.read_file(commit, f"corpus/tasks/{task_id}/{path}")
    return values


def _element_records(elements: Sequence[SpecElement]) -> list[dict[str, object]]:
    return [
        {
            "qualified_name": item.qualified_name,
            "kind": item.kind,
            "element_hash": item.hash,
            "file": item.span.file,
            "first_line": item.span.first_line,
            "last_line": item.span.last_line,
        }
        for item in sorted(
            elements, key=lambda value: (value.qualified_name, value.kind, value.hash)
        )
    ]


def accept_task(
    repo: AcceptanceRepository,
    candidate_commit: str,
    extractor: SpecElementExtractor,
    formatter: Formatter,
    *,
    task_id: str | None = None,
    store: object | None = None,
    reviewer_registry: Mapping[str, str] | None = None,
) -> Accepted | Rejected:
    """Validate and atomically create one signed accepted-version tag."""

    candidates = _candidate_ids(repo, candidate_commit)
    if task_id is None:
        if len(candidates) != 1:
            return Rejected(
                None,
                (
                    FieldError(
                        "task_id", "candidate commit must identify exactly one Task", candidates
                    ),
                ),
            )
        task_id = candidates[0]
    if task_id not in candidates:
        return Rejected(
            task_id,
            (FieldError("task_id", "Task definition is absent from candidate commit", task_id),),
        )
    task_path = f"corpus/tasks/{task_id}/task.toml"
    try:
        raw = tomllib.loads(repo.read_file(candidate_commit, task_path).decode("utf-8"))
        config = load_config(repo, candidate_commit)
    except Exception as error:
        return Rejected(task_id, (FieldError(task_path, str(error)),))

    existing = load_corpus(repo, candidate_commit)
    context = ValidationContext(
        repo=repo,
        commit=candidate_commit,
        config=config,
        store=store,
        reviewer_registry=reviewer_registry,
        existing_task_ids=frozenset(existing.versions),
        current_task_id=task_id if task_id in existing.versions else None,
    )
    errors = validate_task(raw, context)
    if errors:
        return Rejected(task_id, tuple(errors))

    neutral_paths = cast(list[str], raw["neutral_specification"])
    neutral_files = _part_files(repo, candidate_commit, task_id, neutral_paths)
    translation_hashes: dict[str, str] = {}
    recorded_elements: dict[str, list[dict[str, object]]] = {}
    for tool, paths in cast(Mapping[str, list[str]], raw["translations"]).items():
        translation_files = _part_files(repo, candidate_commit, task_id, paths)
        try:
            elements = tuple(
                extractor.extract(
                    tool,
                    translation_files,
                    include_frame_conditions=bool(raw.get("frame_condition_opt_in"))
                    if tool == "spark"
                    else False,
                )
            )
        except ParseError as error:
            return Rejected(
                task_id, (FieldError(f"translations.{tool}", error.message, file=error.file),)
            )
        except Exception as error:
            return Rejected(
                task_id, (FieldError(f"translations.{tool}", f"parser failed: {error}"),)
            )
        translation_hashes[tool] = specification_hash(elements)
        recorded_elements[tool] = _element_records(elements)

    warnings: list[AcceptanceWarning] = []
    kloc_values: dict[str, str] = {}
    if raw["track"] == 4:
        for tool, paths in cast(Mapping[str, list[str]], raw.get("starting_code", {})).items():
            source = _part_files(repo, candidate_commit, task_id, paths)
            try:
                formatted = formatter.format(tool, source)
                size = kloc(tool, formatted)
            except Exception as error:
                return Rejected(
                    task_id, (FieldError(f"starting_code.{tool}", f"cannot compute KLOC: {error}"),)
                )
            rendered = decimal_str(size, 3)
            kloc_values[tool] = rendered
            if size < Decimal(1) or size > Decimal(3):
                warnings.append(
                    AcceptanceWarning(
                        f"starting_code.{tool}",
                        f"Task {task_id} has {rendered} KLOC outside 1-3 KLOC",
                    )
                )

    previous = existing.versions.get(task_id, ())
    version = previous[-1].version + 1 if previous else 1
    neutral_hash = neutral_spec_hash(neutral_files)
    unchanged = False
    if previous:
        prior = previous[-1]
        unchanged = (
            prior.neutral_spec_hash == neutral_hash
            and prior.translation_hashes == translation_hashes
            and prior.definition.integer_semantics.value == raw["integer_semantics"]
            and {item.value for item in prior.definition.property_levels}
            == set(raw["property_levels"])
        )
    manifest: dict[str, Any] = {
        "manifest_version": 1,
        "task_id": task_id,
        "version": version,
        "version_id": f"task/{task_id}/v{version}",
        "repository_commit": candidate_commit,
        "corpus_tree_hash": repo.tree_hash(candidate_commit, "corpus"),
        "neutral_spec_hash": neutral_hash,
        "translation_hashes": translation_hashes,
        "specification_elements": recorded_elements,
        "integer_semantics": raw["integer_semantics"],
        "property_levels": sorted(raw["property_levels"]),
        "kloc": kloc_values,
        "needs_new_equivalence_sign_off": not unchanged,
        "equivalence_sign_off_note": "no new Equivalence_Sign_Off needed"
        if unchanged
        else "new Equivalence_Sign_Off required",
        "warnings": [{"field": item.field, "message": item.message} for item in warnings],
    }
    tag = cast(str, manifest["version_id"])
    try:
        repo.create_signed_tag(tag, candidate_commit, encode(manifest).decode("utf-8"))
    except Exception as error:
        return Rejected(
            task_id,
            (FieldError("acceptance_tag", f"could not create signed acceptance tag: {error}"),),
        )
    return Accepted(task_id, version, tag, candidate_commit, manifest, tuple(warnings))


def corpus_topic_report(
    corpus: object, targets: Mapping[int, Mapping[str, int]] | None = None
) -> dict[int, dict[str, tuple[int, int]]]:
    """Return ``topic -> (actual, target)`` counts for each Track."""

    if targets is None:
        targets = {
            1: {topic: 1 for topic in ("sorting", "searching", "heaps", "numeric routines")},
            2: {
                topic: 1
                for topic in (
                    "in-place linked-list reversal",
                    "binary search tree insertion through a mutable borrow",
                    "mutation while iterating",
                    "doubly linked list",
                )
            },
            3: {
                topic: 1
                for topic in (
                    "field-element carry and normalization",
                    "SHA-256 round",
                    "ChaCha20 quarter-round",
                    "bounded integer parsing",
                )
            },
            4: {topic: 1 for topic in ("message decoder", "ring buffer")},
            7: {topic: 1 for topic in ("bounded producer/consumer queue", "shared counter")},
        }
    current = cast(Any, corpus).current
    result: dict[int, dict[str, tuple[int, int]]] = {}
    for track, topic_targets in targets.items():
        result[track] = {}
        for topic, target in topic_targets.items():
            if target < 1:
                raise ValueError(f"topic target must be at least one: Track {track} {topic}")
            actual = sum(
                1
                for task in current.values()
                if task.definition.track == track and topic in task.definition.topics
            )
            result[track][topic] = (actual, target)
    return result
