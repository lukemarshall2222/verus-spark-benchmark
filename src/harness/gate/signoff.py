"""Equivalence_Sign_Off validation, freezing, and run exclusions."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.corpus.model import AcceptedTaskVersion
from harness.gate.decision import ExclusionClass, ExclusionReason
from harness.gate.freeze import FrozenSpecification, record_frozen_specification
from harness.ids import uuid7
from harness.store.auth import AuthContext


class SignOffStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True)
class SignOffResult:
    record_id: str
    status: str
    reasons: tuple[Mapping[str, CanonicalValue], ...]
    frozen_specification: FrozenSpecification | None


def _submitted_hashes(signoff: Mapping[str, object]) -> tuple[object, Mapping[str, object]]:
    hashes = signoff.get("specification_hashes")
    if isinstance(hashes, Mapping):
        neutral = hashes.get("neutral_specification", hashes.get("neutral"))
        translations = hashes.get("translations", {})
        return neutral, translations if isinstance(translations, Mapping) else {}
    translations = signoff.get("translation_hashes", {})
    return signoff.get("neutral_spec_hash", signoff.get("neutral_specification_hash")), (
        translations if isinstance(translations, Mapping) else {}
    )


def submit_signoff(
    signoff: Mapping[str, object],
    task: AcceptedTaskVersion,
    reviewer_registry: Mapping[str, str],
    reviewer_minimums: Mapping[str, int],
    *,
    participant_task_assignments: Mapping[str, Sequence[str]] = {},
    baseline_results: Mapping[str, Mapping[str, str]] = {},
    change_request_signoffs: Mapping[str, Mapping[str, object]] = {},
    change_requests: Sequence[Mapping[str, object]] = (),
    store: SignOffStore | None = None,
    auth: AuthContext | None = None,
    accepted_at: int | None = None,
) -> SignOffResult:
    """Validate every applicable sign-off criterion and persist any outcome."""

    rejected: list[Mapping[str, CanonicalValue]] = []
    unaccepted: list[Mapping[str, CanonicalValue]] = []
    neutral, translations = _submitted_hashes(signoff)
    if neutral != task.neutral_spec_hash:
        rejected.append(
            {
                "code": "specification_hash_mismatch",
                "part": "neutral_specification",
                "submitted": str(neutral),
                "computed": task.neutral_spec_hash,
            }
        )
    for tool, computed in sorted(task.translation_hashes.items()):
        submitted = translations.get(tool)
        if submitted != computed:
            rejected.append(
                {
                    "code": "specification_hash_mismatch",
                    "part": f"{tool}_translation",
                    "submitted": str(submitted),
                    "computed": computed,
                }
            )
    extra_tools = sorted(set(str(key) for key in translations) - set(task.translation_hashes))
    for tool in extra_tools:
        rejected.append({"code": "unexpected_translation_hash", "tool": tool})

    submitted_semantics = signoff.get("integer_semantics")
    if submitted_semantics != task.definition.integer_semantics.value:
        rejected.append(
            {
                "code": "integer_semantics_mismatch",
                "submitted": str(submitted_semantics),
                "current": task.definition.integer_semantics.value,
            }
        )
    raw_levels = signoff.get("property_levels", ())
    submitted_levels = (
        tuple(str(item) for item in raw_levels)
        if isinstance(raw_levels, Sequence) and not isinstance(raw_levels, (str, bytes))
        else ()
    )
    current_levels = tuple(level.value for level in task.definition.property_levels)
    if submitted_levels != current_levels:
        rejected.append(
            {
                "code": "property_levels_mismatch",
                "submitted": list(submitted_levels),
                "current": list(current_levels),
            }
        )

    raw_reviewers = signoff.get("reviewers", ())
    reviewers = (
        tuple(item for item in raw_reviewers if isinstance(item, Mapping))
        if isinstance(raw_reviewers, Sequence) and not isinstance(raw_reviewers, (str, bytes))
        else ()
    )
    ids_by_community: dict[str, set[str]] = {"spark": set(), "verus": set()}
    seen: set[str] = set()
    for reviewer in reviewers:
        reviewer_id = reviewer.get("reviewer_id")
        if not isinstance(reviewer_id, str):
            rejected.append({"code": "reviewer_id_missing"})
            continue
        community = reviewer_registry.get(reviewer_id)
        if community in ids_by_community:
            ids_by_community[community].add(reviewer_id)
        if reviewer_id in seen:
            rejected.append({"code": "duplicate_reviewer", "reviewer_id": reviewer_id})
        seen.add(reviewer_id)
        if task.task_id in participant_task_assignments.get(reviewer_id, ()):
            rejected.append({"code": "assigned_participant_reviewer", "reviewer_id": reviewer_id})
        agrees = reviewer.get("agreement", reviewer.get("agrees"))
        respects = reviewer.get(
            "respects_semantics_levels", reviewer.get("respects_integer_semantics_and_levels")
        )
        if agrees in {False, "dissents", "dissent", "no"}:
            unaccepted.append({"code": "reviewer_dissent", "reviewer_id": reviewer_id})
        if respects not in {True, "yes"}:
            unaccepted.append({"code": "reviewer_no_confirmation", "reviewer_id": reviewer_id})
    for community in ("spark", "verus"):
        required = max(1, reviewer_minimums.get(community, 1))
        actual = len(ids_by_community[community])
        if actual < required:
            rejected.append(
                {
                    "code": "insufficient_reviewers",
                    "community": community,
                    "recorded": actual,
                    "required": required,
                }
            )

    translation_tools = set(task.definition.translations)
    if len(translation_tools) == 1:
        missing_tool = ({"spark", "verus"} - translation_tools).pop()
        confirmation = signoff.get("single_tool_not_expressible_confirmation")
        reviewer_id = confirmation.get("reviewer_id") if isinstance(confirmation, Mapping) else None
        if not isinstance(reviewer_id, str) or reviewer_registry.get(reviewer_id) != missing_tool:
            rejected.append(
                {
                    "code": "single_tool_confirmation_missing",
                    "missing_tool": missing_tool,
                }
            )

    if task.definition.track == 4:
        for tool in translation_tools:
            raw_kloc = task.kloc.get(tool)
            try:
                kloc = float(raw_kloc) if raw_kloc is not None else -1.0
            except ValueError:
                kloc = -1.0
            if not 1.0 <= kloc <= 3.0:
                rejected.append(
                    {"code": "track4_size_out_of_range", "tool": tool, "kloc": str(raw_kloc)}
                )

    for baseline, results in baseline_results.items():
        for vector in task.definition.test_vectors:
            if results.get(vector) != "pass":
                rejected.append(
                    {
                        "code": "baseline_test_vector_not_passed",
                        "baseline": baseline,
                        "test_vector": vector,
                        "result": str(results.get(vector, "missing")),
                    }
                )
    if task.definition.unverified_baselines and not baseline_results:
        for baseline in sorted(task.definition.unverified_baselines):
            rejected.append({"code": "baseline_results_missing", "baseline": baseline})

    if task.definition.track6_selected:
        for request in change_requests:
            request_id = request.get("identifier", request.get("cr_id"))
            signed = change_request_signoffs.get(str(request_id))
            if signed is None:
                rejected.append(
                    {"code": "change_request_signoff_missing", "cr_id": str(request_id)}
                )
            elif request.get("changes_neutral_specification") is True:
                hashes = signed.get("specification_hashes")
                if not isinstance(hashes, Mapping) or not all(
                    part in hashes for part in ("neutral_specification", "spark", "verus")
                ):
                    rejected.append(
                        {"code": "change_request_hashes_missing", "cr_id": str(request_id)}
                    )

    status = (
        "unaccepted" if unaccepted and not rejected else ("rejected" if rejected else "accepted")
    )
    reasons = tuple((*rejected, *unaccepted))
    timestamp = time.time_ns() // 1_000_000 if accepted_at is None else accepted_at
    record_id = str(signoff.get("record_id", uuid7()))
    stored = dict(signoff)
    stored.update(
        {
            "record_id": record_id,
            "record_type": "equivalence_sign_off",
            "status": status,
            "reasons": [dict(item) for item in reasons],
        }
    )
    if store is not None:
        if auth is None:
            raise ValueError("auth is required when storing an Equivalence_Sign_Off")
        record_id = store.append(auth, stored)
    frozen = (
        record_frozen_specification(task, record_id, accepted_at=timestamp)
        if status == "accepted"
        else None
    )
    return SignOffResult(record_id, status, reasons, frozen)


def signoff_reasons(
    run: Mapping[str, object],
    current_task: AcceptedTaskVersion,
    accepted_signoff: Mapping[str, object] | None,
) -> tuple[ExclusionReason, ...]:
    """Return current/mismatched/change-request sign-off exclusions for a run."""

    if accepted_signoff is None:
        return (
            ExclusionReason(
                ExclusionClass.UNSCORED,
                "accepted_signoff_missing",
                {"task_id": current_task.task_id},
            ),
        )
    neutral, translations = _submitted_hashes(accepted_signoff)
    run_hashes = run.get("specification_hashes", {})
    run_neutral = (
        run_hashes.get("neutral_specification") if isinstance(run_hashes, Mapping) else None
    )
    run_translations = run_hashes.get("translations", {}) if isinstance(run_hashes, Mapping) else {}
    tool = run.get("tool")
    expected_translation = translations.get(tool) if isinstance(tool, str) else None
    recorded_translation = (
        run_translations.get(tool)
        if isinstance(run_translations, Mapping) and isinstance(tool, str)
        else None
    )
    if run_neutral not in {None, neutral} or recorded_translation not in {
        None,
        expected_translation,
    }:
        return (
            ExclusionReason(
                ExclusionClass.UNSCORED,
                "superseded_specification",
                {
                    "run_task_version": str(run.get("task_version")),
                    "signoff": str(accepted_signoff.get("record_id")),
                },
            ),
        )
    change = run.get("change_request")
    if (
        isinstance(change, Mapping)
        and change.get("changes_neutral_specification") is True
        and change.get("signoff_hashes_match") is not True
    ):
        return (
            ExclusionReason(
                ExclusionClass.UNSCORED,
                "change_request_signoff_missing",
                {"cr_id": str(change.get("cr_id"))},
            ),
        )
    return ()
