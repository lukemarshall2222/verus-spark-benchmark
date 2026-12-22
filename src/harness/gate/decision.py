"""Immutable Gate_Decision construction and eligibility views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, cast

from harness.canonical import CanonicalValue, encode
from harness.store.auth import AuthContext


class ExclusionClass(StrEnum):
    INVALID = "invalid"
    UNSCORED = "unscored"
    FLAGGED = "flagged"


@dataclass(frozen=True, slots=True)
class ExclusionReason:
    exclusion_class: ExclusionClass
    code: str
    detail: Mapping[str, CanonicalValue]

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "class": self.exclusion_class.value,
            "code": self.code,
            "detail": dict(self.detail),
        }


@dataclass(frozen=True, slots=True)
class GateInputs:
    corpus_version: str
    config_commit: str
    escape_hatch_list_version: str
    line_rules_version: str
    manual_record_ids: tuple[str, ...] = ()
    correction_record_ids: tuple[str, ...] = ()
    derived_record_ids: tuple[str, ...] = ()

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "corpus_version": self.corpus_version,
            "config_commit": self.config_commit,
            "escape_hatch_list_version": self.escape_hatch_list_version,
            "line_rules_version": self.line_rules_version,
            "manual_record_ids": list(self.manual_record_ids),
            "correction_record_ids": list(self.correction_record_ids),
            "derived_record_ids": list(self.derived_record_ids),
        }


class EligibilityState(StrEnum):
    ELIGIBLE = "eligible"
    EXCLUDED = "excluded"
    NOT_GATED = "not_gated"


@dataclass(frozen=True, slots=True)
class Eligibility:
    state: EligibilityState
    decision_id: str | None = None
    reasons: tuple[Mapping[str, CanonicalValue], ...] = ()

    @property
    def eligible(self) -> bool:
        return self.state is EligibilityState.ELIGIBLE


class GateStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...

    def query(
        self, *, record_type: str | None = None, references: str | None = None
    ) -> Sequence[Mapping[str, CanonicalValue]]: ...

    def current_content(self, record_id: str) -> Mapping[str, CanonicalValue]: ...

    def get(self, record_id: str) -> object: ...


def _reason_key(reason: ExclusionReason) -> tuple[str, str, bytes]:
    return reason.exclusion_class.value, reason.code, encode(dict(reason.detail))


def normalize_reasons(reasons: Sequence[ExclusionReason]) -> tuple[ExclusionReason, ...]:
    """Return deterministic, duplicate-free reasons independent of check order."""

    unique: dict[tuple[str, str, bytes], ExclusionReason] = {}
    for reason in reasons:
        unique[_reason_key(reason)] = reason
    return tuple(unique[key] for key in sorted(unique))


def construct_decision(
    run_record_id: str,
    reasons: Sequence[ExclusionReason],
    checks: Mapping[str, CanonicalValue],
    inputs: GateInputs,
) -> dict[str, object]:
    """Build the semantic content of a Gate_Decision deterministically."""

    normalized = normalize_reasons(reasons)
    return {
        "record_type": "gate_decision",
        "run_record": run_record_id,
        "eligible": not normalized,
        "exclusion_reasons": [reason.as_record() for reason in normalized],
        "checks": dict(checks),
        "inputs": inputs.as_record(),
    }


def latest_gate_decision(
    store: GateStore, run_record_id: str
) -> Mapping[str, CanonicalValue] | None:
    """Return the newest Gate_Decision referencing a Run_Record."""

    decisions = store.query(record_type="gate_decision", references=run_record_id)
    matching = tuple(item for item in decisions if item.get("run_record") == run_record_id)
    return matching[-1] if matching else None


def eligibility(store: GateStore, run_record_id: str) -> Eligibility:
    """Read eligibility only from the newest Gate_Decision."""

    decision = latest_gate_decision(store, run_record_id)
    if decision is None:
        return Eligibility(EligibilityState.NOT_GATED)
    decision_id = decision.get("record_id")
    raw_reasons = decision.get("exclusion_reasons", [])
    reasons = (
        tuple(
            cast(Mapping[str, CanonicalValue], item)
            for item in raw_reasons
            if isinstance(item, Mapping)
        )
        if isinstance(raw_reasons, list)
        else ()
    )
    if decision.get("eligible") is True and not reasons:
        return Eligibility(
            EligibilityState.ELIGIBLE,
            cast(str | None, decision_id),
            reasons,
        )
    return Eligibility(EligibilityState.EXCLUDED, cast(str | None, decision_id), reasons)


def _semantic_content(record: Mapping[str, object]) -> dict[str, object]:
    return {
        "eligible": record.get("eligible"),
        "exclusion_reasons": record.get("exclusion_reasons", []),
    }


def append_if_changed(
    store: GateStore,
    auth: AuthContext,
    decision: Mapping[str, object],
) -> str | None:
    """Append only when status, reasons, or reason classes changed."""

    run_id = decision.get("run_record")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Gate_Decision requires a run_record identifier")
    latest = latest_gate_decision(store, run_id)
    if latest is not None and encode(_semantic_content(latest)) == encode(
        _semantic_content(decision)
    ):
        return None
    return store.append(auth, decision)
