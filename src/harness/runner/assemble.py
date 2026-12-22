"""Single-write Run_Record assembly and termination classification."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.records import RunRecord, record_to_dict


@dataclass(frozen=True, slots=True)
class TerminationFacts:
    """Facts used to select the one protocol termination cause."""

    runner_interrupted: bool = False
    wall_clock_exceeded: bool = False
    signaled: int | None = None
    exit_status: int | None = None
    exit_class: str | None = None


def termination_cause(facts: TerminationFacts) -> str:
    """Apply the Requirement 8.3 cause priority in one total function."""

    if facts.runner_interrupted:
        return "runner_interruption"
    if facts.wall_clock_exceeded:
        return "wall_clock_limit_exceeded"
    if facts.signaled is not None or (
        facts.exit_status is not None and facts.exit_class not in {"success", "unproved"}
    ):
        return "abnormal_termination"
    return "completed"


def goal_results_state(reported_goal_count: int | None, cause: str) -> str:
    """Distinguish no results, zero reported goals, and partial results."""

    if reported_goal_count is None:
        return "no_results"
    if cause != "completed" and reported_goal_count > 0:
        return "partial"
    return "has_results"


def assemble(
    applied: Mapping[str, CanonicalValue],
    collected: Mapping[str, CanonicalValue],
    *,
    run_id: str,
    run_kind: str,
    created_at: int,
) -> RunRecord:
    """Merge applied and observed values into one immutable Run_Record.

    Conflicting values are rejected rather than silently preferring one stage.
    Artifact completeness therefore has to be decided before this function is
    called and before the record is appended.
    """

    if not run_id:
        raise ValueError("run_id must be non-empty")
    if not run_kind:
        raise ValueError("run_kind must be non-empty")
    overlap = set(applied).intersection(collected)
    conflicts = tuple(sorted(key for key in overlap if applied[key] != collected[key]))
    if conflicts:
        raise ValueError(f"applied and collected values conflict: {', '.join(conflicts)}")
    payload: dict[str, CanonicalValue] = dict(applied)
    payload.update(collected)
    return RunRecord(
        record_id=run_id,
        run_record_id=run_id,
        run_kind=run_kind,
        created_at=created_at,
        payload=payload,
    )


def append_once(store: object, record: RunRecord) -> str:
    """Append a fully assembled Run_Record through one store call."""

    append = getattr(store, "append", None)
    if not callable(append):
        raise TypeError("store must provide append(record)")
    return cast(str, append(cast(Mapping[str, object], record_to_dict(record))))
