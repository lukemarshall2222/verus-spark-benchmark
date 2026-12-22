"""Validated Expressibility_Judgment intake."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, cast

from harness.canonical import CanonicalValue
from harness.corpus.validate import FieldError
from harness.manual.validate import ManualValidationError, validate_manual
from harness.store.auth import AuthContext


class ManualStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...

    def query(
        self, *, record_type: str | None = None, references: str | None = None
    ) -> Sequence[Mapping[str, CanonicalValue]]: ...


_CLASSIFICATIONS = {
    "expressible": "expressible",
    "partial": "partial",
    "partially_expressible": "partial",
    "partially expressible": "partial",
    "not_expressible": "not_expressible",
    "not expressible": "not_expressible",
}


def _community(registry: object, reviewer_id: str) -> str | None:
    if isinstance(registry, Mapping):
        value = registry.get(reviewer_id)
    else:
        lookup = getattr(registry, "community", None) or getattr(registry, "get", None)
        value = lookup(reviewer_id) if callable(lookup) else None
    return value.lower() if isinstance(value, str) else None


def _latest_matching(
    store: ManualStore, task_id: object, neutral_hash: object, tool: object
) -> Mapping[str, CanonicalValue] | None:
    for existing in reversed(tuple(store.query(record_type="expressibility_judgment"))):
        if (
            existing.get("task_id") == task_id
            and existing.get("neutral_spec_hash") == neutral_hash
            and existing.get("tool") == tool
        ):
            return existing
    return None


def submit_judgment(
    judgment: Mapping[str, object],
    field_defs: Mapping[str, Any],
    registry: object,
    corpus: object,
    store: ManualStore,
    auth: AuthContext,
) -> str:
    """Validate and atomically append one Expressibility_Judgment."""

    submission = dict(judgment)
    submission.setdefault("record_type", "expressibility_judgment")
    errors = validate_manual(submission, field_defs, registry, corpus)
    raw_classification = submission.get("classification")
    classification = (
        _CLASSIFICATIONS.get(raw_classification) if isinstance(raw_classification, str) else None
    )
    tool = submission.get("tool")
    reviewers = submission.get("reviewers")
    if classification is None:
        errors.append(FieldError("classification", "unknown expressibility classification"))
    if not isinstance(reviewers, list) or len(reviewers) != 2:
        errors.append(
            FieldError("reviewers", "exactly two reviewer entries are required", reviewers)
        )
    else:
        reviewer_ids: list[str] = []
        for index, reviewer in enumerate(reviewers):
            if not isinstance(reviewer, Mapping):
                continue
            reviewer_id = reviewer.get("reviewer_id")
            reviewer_classification = reviewer.get("classification")
            if isinstance(reviewer_id, str):
                reviewer_ids.append(reviewer_id)
            normalized_reviewer = (
                _CLASSIFICATIONS.get(reviewer_classification)
                if isinstance(reviewer_classification, str)
                else None
            )
            if normalized_reviewer != classification:
                errors.append(
                    FieldError(
                        f"reviewers.{index}.classification",
                        "reviewer classification must equal the judgment classification",
                        reviewer_classification,
                    )
                )
        if len(set(reviewer_ids)) != 2:
            errors.append(FieldError("reviewers", "reviewer IDs must be distinct", reviewer_ids))
        if isinstance(tool, str) and not any(
            _community(registry, reviewer_id) == tool for reviewer_id in reviewer_ids
        ):
            errors.append(
                FieldError(
                    "reviewers",
                    f"at least one reviewer must belong to the {tool} Tool_Community",
                )
            )

    neutral_hash = submission.get("neutral_spec_hash", submission.get("neutral_specification_hash"))
    latest = _latest_matching(store, submission.get("task_id"), neutral_hash, tool)
    if latest is not None and submission.get("replaces") != latest.get("record_id"):
        errors.append(
            FieldError(
                "replaces",
                "must reference the most recently stored judgment",
                latest.get("record_id"),
            )
        )
    if errors:
        raise ManualValidationError(tuple(errors))

    version = cast(str, field_defs["version"])
    stored = dict(submission)
    stored["classification"] = cast(str, classification)
    stored["neutral_spec_hash"] = neutral_hash
    stored.pop("neutral_specification_hash", None)
    stored["field_definition_version"] = version
    normalized_reviewers: list[dict[str, object]] = []
    assert isinstance(reviewers, list)
    for reviewer in reviewers:
        assert isinstance(reviewer, Mapping)
        normalized_reviewers.append(
            {
                **reviewer,
                "classification": _CLASSIFICATIONS[cast(str, reviewer["classification"])],
            }
        )
    stored["reviewers"] = normalized_reviewers
    return store.append(auth, stored)
