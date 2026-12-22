"""Condition pairing, Track 7 tagging, and hardware supersession re-runs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.ids import uuid7
from harness.records import RunRecord, SupersessionRecord, record_to_dict
from harness.runner.execution import Clock, RecordStore, SystemClock


@dataclass(frozen=True, slots=True)
class ExpressibilityState:
    spark: str | None
    verus: str | None


def track7_single_tool(track: int, judgments: ExpressibilityState) -> bool:
    """Return the required single-Tool tag for a Track 7 run."""

    return track == 7 and not (
        judgments.spark == "expressible" and judgments.verus == "expressible"
    )


def z3_versions(config: Config, solver_versions: Mapping[str, str]) -> dict[str, CanonicalValue]:
    """Record both candidate Z3 versions and which one Z3_Only uses."""

    confirmation = config.confirmation("D", required=False).values
    verus_z3 = confirmation.get("verus_z3_version", "not available")
    gnatprove_z3 = confirmation.get(
        "gnatprove_z3_version", solver_versions.get("z3", "not available")
    )
    selected = confirmation.get("z3_only_source", "gnatprove")
    used = verus_z3 if selected == "verus" else gnatprove_z3
    return {
        "verus_z3_version": str(verus_z3),
        "gnatprove_z3_version": str(gnatprove_z3),
        "z3_only_version_used": str(used),
    }


@dataclass(frozen=True, slots=True)
class PairedConditionRequest:
    task_version: object
    solution_commit: str
    corpus_commit: str
    config_commit: str
    study_phase: str


VerificationCallback = Callable[[PairedConditionRequest, str], object]


def run_paired_z3_only(
    primary: PairedConditionRequest,
    *,
    tool: str,
    work_period_kind: str,
    run: VerificationCallback,
) -> object | None:
    """Run the one required paired condition after any SPARK Task commit run."""

    if tool != "spark" or work_period_kind != "task":
        return None
    return run(primary, "z3_only")


@dataclass(frozen=True, slots=True)
class HardwareClassApproval:
    config_commit: str
    hardware_class: Mapping[str, CanonicalValue]


@dataclass(frozen=True, slots=True)
class EligibleRun:
    run_record_id: str
    run_kind: str
    payload: Mapping[str, CanonicalValue]


HardwareRerun = Callable[[EligibleRun, HardwareClassApproval], RunRecord]


def rerun_for_hardware_change(
    previous: HardwareClassApproval,
    current: HardwareClassApproval,
    eligible_runs: Iterable[EligibleRun],
    *,
    rerun: HardwareRerun,
    store: RecordStore,
    clock: Clock | None = None,
) -> tuple[SupersessionRecord, ...]:
    """Re-run affected Eligible records and append separate supersessions."""

    if dict(previous.hardware_class) == dict(current.hardware_class):
        return ()
    active_clock = clock or SystemClock()
    records: list[SupersessionRecord] = []
    for earlier in eligible_runs:
        if earlier.run_kind not in {"verification", "mutated", "performance"}:
            continue
        replacement = rerun(earlier, current)
        now = active_clock.now_ms()
        supersession = SupersessionRecord(
            record_id=str(uuid7()),
            created_at=now,
            payload={
                "earlier_run": earlier.run_record_id,
                "new_run": replacement.record_id,
                "reason": "approved Hardware_Class changed",
                "previous_config_commit": previous.config_commit,
                "new_config_commit": current.config_commit,
            },
        )
        store.append(cast(Mapping[str, object], record_to_dict(supersession)))
        records.append(supersession)
    return tuple(records)
