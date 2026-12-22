"""Applicable Expressibility_Judgment selection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast


class JudgmentStore(Protocol):
    def query(
        self, *, record_type: str | None = None, references: str | None = None
    ) -> Sequence[Mapping[str, Any]]: ...


class JudgmentTask(Protocol):
    task_id: str
    neutral_spec_hash: str


@dataclass(frozen=True, slots=True)
class ApplicableJudgment:
    record_id: str
    task_id: str
    neutral_spec_hash: str
    tool: str
    classification: str
    rationale: str
    omitted_clauses: tuple[str, ...] = ()


def _community(
    record: Mapping[str, Any],
    reviewer: Mapping[str, Any],
    registry: Mapping[str, str] | None,
    store: object,
) -> str | None:
    value = reviewer.get("tool_community")
    if isinstance(value, str):
        return value.lower()
    reviewer_id = reviewer.get("reviewer_id")
    if isinstance(reviewer_id, str) and registry is not None:
        result = registry.get(reviewer_id)
        return result.lower() if result else None
    lookup = getattr(store, "reviewer_community", None)
    if callable(lookup) and isinstance(reviewer_id, str):
        result = lookup(reviewer_id)
        return result.lower() if isinstance(result, str) else None
    communities = record.get("reviewer_communities")
    if isinstance(communities, Mapping) and isinstance(reviewer_id, str):
        result = communities.get(reviewer_id)
        return result.lower() if isinstance(result, str) else None
    return None


def applicable_judgment(
    task: JudgmentTask,
    tool: str,
    store: JudgmentStore,
    *,
    reviewer_registry: Mapping[str, str] | None = None,
) -> ApplicableJudgment | None:
    """Return the newest valid judgment for the Task's current neutral hash."""

    task_id = task.task_id
    neutral_hash = task.neutral_spec_hash
    for record in reversed(tuple(store.query(record_type="expressibility_judgment"))):
        if (
            record.get("task_id") != task_id
            or record.get("tool") != tool
            or record.get("neutral_spec_hash") != neutral_hash
        ):
            continue
        classification = record.get("classification")
        reviewers = record.get("reviewers")
        if classification not in {
            "expressible",
            "partial",
            "partially_expressible",
            "partially expressible",
            "not_expressible",
            "not expressible",
        } or not isinstance(reviewers, list):
            continue
        agreeing = [
            item
            for item in reviewers
            if isinstance(item, Mapping)
            and item.get("classification") == classification
            and isinstance(item.get("reviewer_id"), str)
        ]
        ids = {cast(str, item["reviewer_id"]) for item in agreeing}
        if len(ids) < 2:
            continue
        if not any(
            _community(record, item, reviewer_registry, store) == tool.lower() for item in agreeing
        ):
            continue
        record_id = record.get("record_id")
        if not isinstance(record_id, str):
            continue
        normalized = {
            "partially_expressible": "partial",
            "partially expressible": "partial",
            "not expressible": "not_expressible",
        }.get(cast(str, classification), cast(str, classification))
        return ApplicableJudgment(
            record_id=record_id,
            task_id=task_id,
            neutral_spec_hash=neutral_hash,
            tool=tool,
            classification=normalized,
            rationale=cast(str, record.get("rationale", "")),
            omitted_clauses=tuple(cast(list[str], record.get("omitted_clauses", []))),
        )
    return None


def require_track7_judgments(
    task: JudgmentTask, store: JudgmentStore, *, reviewer_registry: Mapping[str, str] | None = None
) -> dict[str, ApplicableJudgment | None]:
    return {
        tool: applicable_judgment(task, tool, store, reviewer_registry=reviewer_registry)
        for tool in ("spark", "verus")
    }
