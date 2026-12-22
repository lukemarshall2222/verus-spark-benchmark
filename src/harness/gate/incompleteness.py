"""Protocol consequences of immutable incompleteness markers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.gate.decision import ExclusionClass, ExclusionReason
from harness.metrics.markers import Markers


@dataclass(frozen=True, slots=True)
class IncompletenessResult:
    reasons: tuple[ExclusionReason, ...]
    recorded_markers: tuple[Mapping[str, CanonicalValue], ...]
    unavailable_metrics: tuple[str, ...]


def _marker_map(run: Mapping[str, object]) -> dict[str, tuple[str, ...]]:
    raw = run.get("incompleteness_markers", run.get("markers", ()))
    if isinstance(raw, Markers):
        return {kind.value: raw.details(kind) for kind in raw.present()}
    result: dict[str, tuple[str, ...]] = {}
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            name = str(key).replace("_", "-")
            if not name.endswith("-incomplete"):
                name += "-incomplete"
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                result[name] = tuple(str(item) for item in value)
            elif value:
                result[name] = (str(value),)
        return result
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, str):
                result[item] = ()
            elif isinstance(item, Mapping):
                kind = item.get("kind")
                details = item.get("details", item.get("kinds", ()))
                if isinstance(kind, str):
                    if isinstance(details, Sequence) and not isinstance(details, (str, bytes)):
                        result[kind] = tuple(str(detail) for detail in details)
                    else:
                        result[kind] = ()
    return result


def _cleared_outcome(derived_records: Sequence[Mapping[str, object]]) -> bool:
    for record in reversed(derived_records):
        markers = _marker_map(record)
        if record.get("references_run") is not None and "outcome-incomplete" not in markers:
            return True
    return False


def consequences(
    run: Mapping[str, object],
    derived_records: Sequence[Mapping[str, object]] = (),
    cfg: Mapping[str, object] | None = None,
    *,
    incomplete_checks: Mapping[str, str] | None = None,
) -> IncompletenessResult:
    """Apply the marker table without excluding partial timing or line metrics."""

    markers = _marker_map(run)
    required: set[str] = set()
    if cfg is not None:
        raw_required = cfg.get("required_artifacts", cfg.get("required_raw_artifacts", {}))
        run_kind = run.get("run_kind")
        if isinstance(raw_required, Mapping):
            by_kind = raw_required.get(run_kind, raw_required)
            if isinstance(by_kind, Mapping):
                for purpose in ("rederive", "re_derivation", "reproduction"):
                    values = by_kind.get(purpose, ())
                    if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                        required.update(str(value) for value in values)
            elif isinstance(by_kind, Sequence) and not isinstance(by_kind, (str, bytes)):
                required.update(str(value) for value in by_kind)

    reasons: list[ExclusionReason] = []
    unavailable: list[str] = []
    recorded: list[Mapping[str, CanonicalValue]] = []
    for kind in sorted(markers):
        details = markers[kind]
        recorded.append({"kind": kind, "details": list(details)})
        if kind == "outcome-incomplete" and not _cleared_outcome(derived_records):
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "outcome_incomplete",
                    {"unmapped_or_unrecognized": list(details)},
                )
            )
        elif kind == "environment-incomplete":
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "environment_incomplete",
                    {"missing_or_changed": list(details)},
                )
            )
        elif kind == "escape-hatch-incomplete":
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "escape_hatch_incomplete",
                    {"unread_unscanned_or_unknown": list(details)},
                )
            )
        elif kind == "artifact-incomplete":
            invalid = sorted(set(details) & required)
            if invalid:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "required_artifact_incomplete",
                        {"missing_artifact_kinds": cast(list[CanonicalValue], invalid)},
                    )
                )
            unavailable.extend(f"artifact:{item}" for item in details if item not in invalid)
        elif kind == "timing-incomplete":
            unavailable.extend(f"timing:{item}" for item in details or ("timing",))
        elif kind == "line-count-incomplete":
            unavailable.extend(f"line_count:{item}" for item in details or ("line_count",))

    if incomplete_checks:
        for check, cause in sorted(incomplete_checks.items()):
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "check_not_completed",
                    {"check": check, "cause": cause},
                )
            )
    return IncompletenessResult(tuple(reasons), tuple(recorded), tuple(unavailable))
