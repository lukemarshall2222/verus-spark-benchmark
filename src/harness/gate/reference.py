"""Reference_Solution_Version selection and Track 6 readiness."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.corpus.model import AcceptedTaskVersion
from harness.gate.decision import EligibilityState, GateStore, eligibility
from harness.store.auth import AuthContext


class ReferenceStore(GateStore, Protocol):
    pass


@dataclass(frozen=True, slots=True)
class ReferenceSelection:
    ready: bool
    record_id: str | None
    solution_version_commit: str | None
    verification_run_id: str | None
    no_performance_runs: bool


@dataclass(frozen=True, slots=True)
class Track6Readiness:
    ready: bool
    missing_items: tuple[str, ...]

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "result": "ready" if self.ready else "not_ready_for_track_6",
            "missing_items": list(self.missing_items),
        }


def _timestamp(run: Mapping[str, object]) -> int:
    value = run.get("commit_timestamp", run.get("start_timestamp", 0))
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def record_reference_solution(
    work_period: Mapping[str, object],
    runs: Sequence[Mapping[str, object]],
    store: ReferenceStore,
    auth: AuthContext,
    *,
    recorded_at: int | None = None,
) -> ReferenceSelection:
    """Select the last Eligible fully verified Primary_Condition commit."""

    if work_period.get("is_repair") is True or work_period.get("end_time") is None:
        return ReferenceSelection(False, None, None, None, False)
    primary = [
        run
        for run in runs
        if run.get("condition") == "primary"
        and run.get("run_kind") == "verification"
        and run.get("participant_id") == work_period.get("participant_id")
        and run.get("task_id") == work_period.get("task_id")
        and run.get("tool") == work_period.get("tool")
    ]
    if any(
        eligibility(store, str(run.get("run_record_id", run.get("record_id")))).state
        is EligibilityState.NOT_GATED
        for run in primary
    ):
        return ReferenceSelection(False, None, None, None, False)
    ordered = sorted(
        primary,
        key=lambda run: (
            _timestamp(run),
            str(run.get("solution_version_commit", "")),
        ),
    )
    selected: Mapping[str, object] | None = None
    for run in ordered:
        run_id = str(run.get("run_record_id", run.get("record_id")))
        if run.get("task_outcome") == "fully_verified" and eligibility(store, run_id).eligible:
            selected = run
    selected_commit = str(selected.get("solution_version_commit")) if selected is not None else None
    selected_run_id = (
        str(selected.get("run_record_id", selected.get("record_id")))
        if selected is not None
        else None
    )
    record: dict[str, object] = {
        "record_type": "reference_solution_version",
        "participant_id": work_period.get("participant_id"),
        "task_id": work_period.get("task_id"),
        "tool": work_period.get("tool"),
        "property_level": work_period.get("property_level"),
        "solution_version_commit": selected_commit,
        "verification_run": selected_run_id,
        "recorded_at": time.time_ns() // 1_000_000 if recorded_at is None else recorded_at,
        "no_performance_runs": selected is None,
    }
    record_id = store.append(auth, record)
    return ReferenceSelection(True, record_id, selected_commit, selected_run_id, selected is None)


def track6_readiness(
    task: AcceptedTaskVersion,
    change_requests: Sequence[Mapping[str, object]],
) -> Track6Readiness:
    """List every missing Change_Request artifact instead of failing fast."""

    if not task.definition.track6_selected:
        return Track6Readiness(True, ())
    missing: list[str] = []
    if not change_requests:
        missing.append("change_request")
    for request in change_requests:
        request_id = str(request.get("identifier", request.get("cr_id", "unknown")))
        if request.get("changes_neutral_specification") is True:
            parts = request.get("changed_specification_parts", ())
            present = set(str(item) for item in parts) if isinstance(parts, Sequence) else set()
            for part in ("neutral_specification", "spark_translation", "verus_translation"):
                if part not in present:
                    missing.append(f"{request_id}:{part}")
            vectors = request.get("test_vectors", request.get("added_test_vectors", ()))
            if (
                not isinstance(vectors, Sequence)
                or isinstance(vectors, (str, bytes))
                or not vectors
            ):
                missing.append(f"{request_id}:test_vectors")
    return Track6Readiness(not missing, tuple(missing))
