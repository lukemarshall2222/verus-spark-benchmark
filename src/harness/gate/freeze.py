"""Frozen specification recording and per-element gate checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.corpus.model import AcceptedTaskVersion, RecordedSpecElement
from harness.gate.decision import ExclusionClass, ExclusionReason
from harness.parsers.protocols import ParseError, SpecElementExtractor
from harness.spec.elements import SpecElement


@dataclass(frozen=True, slots=True)
class FrozenElement:
    qualified_name: str
    kind: str
    element_hash: str
    file: str
    first_line: int


@dataclass(frozen=True, slots=True)
class FrozenSpecification:
    task_id: str
    neutral_spec_hash: str
    translation_hashes: Mapping[str, str]
    elements: Mapping[str, tuple[FrozenElement, ...]]
    integer_semantics: str
    property_levels: tuple[str, ...]
    signoff_id: str
    accepted_at: int


@dataclass(frozen=True, slots=True)
class FreezeCheckResult:
    result: str
    compared_elements: tuple[Mapping[str, CanonicalValue], ...]
    reasons: tuple[ExclusionReason, ...]
    specification_hash: str | None
    signoff_id: str | None

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "result": self.result,
            "compared_elements": [dict(item) for item in self.compared_elements],
            "specification_hash": self.specification_hash,
            "signoff_id": self.signoff_id,
        }


def record_frozen_specification(
    task: AcceptedTaskVersion,
    signoff_id: str,
    *,
    accepted_at: int,
) -> FrozenSpecification:
    """Snapshot exactly the Corpus elements accepted by a sign-off."""

    elements = {
        tool: tuple(
            FrozenElement(
                item.qualified_name,
                item.kind,
                item.element_hash,
                item.file,
                item.first_line,
            )
            for item in values
        )
        for tool, values in task.specification_elements.items()
    }
    return FrozenSpecification(
        task.task_id,
        task.neutral_spec_hash,
        dict(task.translation_hashes),
        elements,
        task.definition.integer_semantics.value,
        tuple(level.value for level in task.definition.property_levels),
        signoff_id,
        accepted_at,
    )


def frozen_specification_record(frozen: FrozenSpecification) -> dict[str, object]:
    return {
        "task_id": frozen.task_id,
        "neutral_spec_hash": frozen.neutral_spec_hash,
        "translation_hashes": dict(frozen.translation_hashes),
        "specification_elements": {
            tool: [
                {
                    "qualified_name": item.qualified_name,
                    "kind": item.kind,
                    "element_hash": item.element_hash,
                    "file": item.file,
                    "first_line": item.first_line,
                }
                for item in values
            ]
            for tool, values in frozen.elements.items()
        },
        "integer_semantics": frozen.integer_semantics,
        "property_levels": list(frozen.property_levels),
        "signoff_id": frozen.signoff_id,
        "accepted_at": frozen.accepted_at,
    }


def _run_files(run: Mapping[str, object]) -> Mapping[str, bytes]:
    raw = run.get("solution_files", {})
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, bytes] = {}
    for path, content in raw.items():
        if isinstance(path, str) and isinstance(content, bytes):
            result[path] = content
        elif isinstance(path, str) and isinstance(content, str):
            result[path] = content.encode()
    return result


def _expected_elements(
    run: Mapping[str, object], frozen: FrozenSpecification, tool: str
) -> tuple[FrozenElement, ...]:
    raw_mutation = run.get("mutation")
    if not isinstance(raw_mutation, Mapping) or raw_mutation.get("family") != "source":
        return frozen.elements.get(tool, ())
    raw_expected = raw_mutation.get("expected_specification_elements")
    if isinstance(raw_expected, Sequence) and not isinstance(raw_expected, (str, bytes)):
        result: list[FrozenElement] = []
        for item in raw_expected:
            if isinstance(item, Mapping):
                name = item.get("qualified_name")
                kind = item.get("kind")
                digest = item.get("element_hash")
                if isinstance(name, str) and isinstance(kind, str) and isinstance(digest, str):
                    result.append(
                        FrozenElement(
                            name,
                            kind,
                            digest,
                            cast(str, item.get("file", "")),
                            cast(int, item.get("first_line", 1)),
                        )
                    )
        return tuple(result)
    # Declaration reordering leaves each element unchanged. Identifier renaming
    # needs the mutation engine's expected hashes; without those, the check is
    # deliberately uncompletable rather than guessed.
    if raw_mutation.get("kind") == "declaration_reordering":
        return frozen.elements.get(tool, ())
    return ()


def freeze_check(
    run: Mapping[str, object],
    frozen: FrozenSpecification | None,
    extractor: SpecElementExtractor,
    *,
    changed_elements: Sequence[RecordedSpecElement] | None = None,
    changed_translation_hash: str | None = None,
) -> FreezeCheckResult:
    """Compare only frozen/changed elements; participant-added specs are ignored."""

    if frozen is None:
        return FreezeCheckResult("not_performed", (), (), None, None)
    tool = run.get("tool")
    if not isinstance(tool, str):
        return FreezeCheckResult(
            "not_completed",
            (),
            (
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "specification_check_not_completed",
                    {"cause": "run has no Tool"},
                ),
            ),
            None,
            frozen.signoff_id,
        )
    expected: tuple[FrozenElement, ...]
    compared_hash = frozen.translation_hashes.get(tool)
    if changed_elements is not None:
        expected = tuple(
            FrozenElement(
                item.qualified_name,
                item.kind,
                item.element_hash,
                item.file,
                item.first_line,
            )
            for item in changed_elements
        )
        compared_hash = changed_translation_hash
    else:
        expected = _expected_elements(run, frozen, tool)
        mutation = run.get("mutation")
        if (
            isinstance(mutation, Mapping)
            and mutation.get("family") == "source"
            and not expected
            and frozen.elements.get(tool)
        ):
            reason = ExclusionReason(
                ExclusionClass.INVALID,
                "mutated_specification_not_computable",
                {"cause": "recorded Mutation lacks expected specification elements"},
            )
            return FreezeCheckResult(
                "not_completed", (), (reason,), compared_hash, frozen.signoff_id
            )
    try:
        actual = extractor.extract(
            tool,
            _run_files(run),
            include_frame_conditions=bool(run.get("frame_condition_opt_in", False)),
        )
    except ParseError as error:
        reason = ExclusionReason(
            ExclusionClass.INVALID,
            "specification_check_not_completed",
            {"files": [error.file], "cause": error.message},
        )
        return FreezeCheckResult("not_completed", (), (reason,), compared_hash, frozen.signoff_id)
    except Exception as error:
        reason = ExclusionReason(
            ExclusionClass.INVALID,
            "specification_check_not_completed",
            {
                "files": cast(list[CanonicalValue], sorted(_run_files(run))),
                "cause": str(error),
            },
        )
        return FreezeCheckResult("not_completed", (), (reason,), compared_hash, frozen.signoff_id)

    by_key: dict[tuple[str, str], SpecElement] = {
        (item.qualified_name, item.kind): item for item in actual
    }
    compared: list[Mapping[str, CanonicalValue]] = []
    mismatches: list[Mapping[str, CanonicalValue]] = []
    mutation = run.get("mutation")
    mutation_code = (
        "mutated_specification_mismatch"
        if isinstance(mutation, Mapping) and mutation.get("family") == "source"
        else "specification_changed"
    )
    for item in expected:
        found = by_key.get((item.qualified_name, item.kind))
        detail: dict[str, CanonicalValue] = {
            "qualified_name": item.qualified_name,
            "kind": item.kind,
            "expected_hash": item.element_hash,
            "computed_hash": None if found is None else found.hash,
            "status": "missing"
            if found is None
            else ("equal" if found.hash == item.element_hash else "changed"),
            "file": item.file if found is None else found.span.file,
            "first_line": item.first_line if found is None else found.span.first_line,
        }
        compared.append(detail)
        if found is None or found.hash != item.element_hash:
            mismatches.append(detail)
    reasons = (
        (
            ExclusionReason(
                ExclusionClass.INVALID,
                mutation_code,
                {"elements": [dict(item) for item in mismatches]},
            ),
        )
        if mismatches
        else ()
    )
    return FreezeCheckResult(
        "failed" if mismatches else "passed",
        tuple(compared),
        reasons,
        compared_hash,
        frozen.signoff_id,
    )
