"""Escape_Hatch policy gate."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.corpus.model import EscapeHatchPolicy
from harness.gate.decision import ExclusionClass, ExclusionReason


@dataclass(frozen=True, slots=True)
class EscapeCheck:
    result: str
    inventory_source_run: str | None
    reasons: tuple[ExclusionReason, ...]

    def as_record(self) -> dict[str, CanonicalValue]:
        return {"result": self.result, "inventory_source_run": self.inventory_source_run}


def _occurrences(run: Mapping[str, object]) -> tuple[Mapping[str, object], ...]:
    raw = run.get("escape_hatch_occurrences", ())
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    return tuple(item for item in raw if isinstance(item, Mapping))


def _line(occurrence: Mapping[str, object]) -> int:
    value = occurrence.get("line", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def check(
    run: Mapping[str, object],
    policy: EscapeHatchPolicy,
    escape_hatch_kinds: Sequence[str],
    *,
    base_run: Mapping[str, object] | None = None,
    coverage_kinds: Sequence[str] = ("unanalyzed_unit", "code_outside_verus"),
) -> EscapeCheck:
    """Apply policy to a verification inventory or a Mutated_Run's base inventory."""

    if run.get("run_kind") not in {"verification", "mutated"}:
        return EscapeCheck("not_applicable", None, ())
    source = base_run if run.get("run_kind") == "mutated" and base_run is not None else run
    source_id = source.get("run_record_id", source.get("record_id"))
    occurrences = _occurrences(source)
    counts_raw = source.get("escape_hatch_counts", {})
    counts = counts_raw if isinstance(counts_raw, Mapping) else {}
    coverage = source.get("coverage_check", {})
    coverage_not_performed = (
        isinstance(coverage, Mapping) and coverage.get("result") == "not_performed"
    )
    reasons: list[ExclusionReason] = []
    for kind in escape_hatch_kinds:
        if kind in counts:
            continue
        if coverage_not_performed and kind in coverage_kinds:
            continue
        reasons.append(
            ExclusionReason(
                ExclusionClass.INVALID,
                "escape_hatch_occurrence_record_missing",
                {"kind": kind},
            )
        )

    permitted = {item.kind: item.maximum for item in policy.permitted}
    by_kind: dict[str, list[Mapping[str, object]]] = {}
    for occurrence in occurrences:
        kind = str(occurrence.get("kind", ""))
        by_kind.setdefault(kind, []).append(occurrence)
        if policy.forbid_all or kind not in permitted:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.FLAGGED,
                    "unpermitted_escape_hatch",
                    {
                        "kind": kind,
                        "enclosing_unit": str(occurrence.get("enclosing_unit", "")),
                        "file": str(occurrence.get("file", "")),
                        "line": _line(occurrence),
                    },
                )
            )
    for kind, maximum in permitted.items():
        if maximum is None:
            continue
        raw_count = counts.get(kind, len(by_kind.get(kind, ())))
        count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0
        if count > maximum:
            locations: list[dict[str, CanonicalValue]] = []
            for occurrence in by_kind.get(kind, ()):
                locations.append(
                    {
                        "enclosing_unit": str(occurrence.get("enclosing_unit", "")),
                        "file": str(occurrence.get("file", "")),
                        "line": _line(occurrence),
                    }
                )
            reasons.append(
                ExclusionReason(
                    ExclusionClass.FLAGGED,
                    "escape_hatch_maximum_exceeded",
                    {
                        "kind": kind,
                        "maximum": maximum,
                        "recorded_count": count,
                        "occurrences": cast(list[CanonicalValue], locations),
                    },
                )
            )
    return EscapeCheck(
        "failed" if reasons else "passed",
        str(source_id) if source_id is not None else None,
        tuple(reasons),
    )
