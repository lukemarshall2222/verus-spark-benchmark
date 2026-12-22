"""Protocol_Gate orchestration by run kind."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue
from harness.corpus.model import AcceptedTaskVersion, EscapeHatchPolicy
from harness.gate import environment as environment_gate
from harness.gate import escape as escape_gate
from harness.gate import test_vectors
from harness.gate.decision import (
    ExclusionClass,
    ExclusionReason,
    GateInputs,
    GateStore,
    append_if_changed,
    construct_decision,
)
from harness.gate.freeze import FrozenSpecification, freeze_check
from harness.gate.incompleteness import consequences
from harness.gate.signoff import signoff_reasons
from harness.parsers.protocols import SpecElementExtractor
from harness.store.auth import AuthContext
from harness.store.errors import RecordNotFoundError


@dataclass(frozen=True, slots=True)
class NotGated:
    run_record_id: str
    reason: str = "Reproduction_Runs are not gated"


@dataclass(frozen=True, slots=True)
class GateContext:
    inputs: GateInputs
    task: AcceptedTaskVersion | None = None
    accepted_signoff: Mapping[str, object] | None = None
    frozen_specification: FrozenSpecification | None = None
    extractor: SpecElementExtractor | None = None
    test_vector_execution: Mapping[str, object] | None = None
    test_vector_gate: Mapping[str, object] | None = None
    base_run: Mapping[str, object] | None = None
    derived_records: tuple[Mapping[str, object], ...] = ()
    incompleteness_config: Mapping[str, object] | None = None
    environment: environment_gate.EnvironmentDeclaration | None = None
    escape_policy: EscapeHatchPolicy | None = None
    escape_hatch_kinds: tuple[str, ...] = ()
    deferred_test_vector_timeout_ms: int = 0


class ProtocolGate:
    """Evaluate immutable run content against one explicit input snapshot."""

    def __init__(self, store: GateStore, auth: AuthContext) -> None:
        self._store = store
        self._auth = auth

    def _run(self, run_id: str) -> Mapping[str, object]:
        content = self._store.current_content(run_id)
        return cast(Mapping[str, object], content)

    def evaluate(
        self,
        run_id: str,
        context: GateContext,
        *,
        now: int | None = None,
    ) -> Mapping[str, CanonicalValue] | NotGated | test_vectors.Deferred | None:
        run = self._run(run_id)
        if run.get("run_kind") == "reproduction":
            return NotGated(run_id)
        current_time = time.time_ns() // 1_000_000 if now is None else now
        deferred = test_vectors.should_defer(
            run,
            context.test_vector_execution,
            context.test_vector_gate,
            now=current_time,
            timeout_ms=context.deferred_test_vector_timeout_ms,
        )
        if deferred is not None:
            return deferred

        reasons: list[ExclusionReason] = []
        checks: dict[str, CanonicalValue] = {}
        incomplete = consequences(
            run,
            context.derived_records,
            context.incompleteness_config,
        )
        reasons.extend(incomplete.reasons)
        checks["incompleteness"] = {
            "markers": [dict(item) for item in incomplete.recorded_markers],
            "unavailable_metrics": list(incomplete.unavailable_metrics),
            "consequences": [reason.as_record() for reason in incomplete.reasons],
        }

        run_kind = run.get("run_kind")
        if run.get("execution_profile") == "development_confirmation":
            reasons.append(
                ExclusionReason(
                    ExclusionClass.UNSCORED,
                    "development-noncomparable",
                    {"timing_comparability": str(run.get("timing_comparability"))},
                )
            )
            activity = run.get("activity")
            allowed = {
                "fixture_acceptance",
                "parser_suite",
                "image_construction_probe",
                "confirmation_harness_development",
                "functional_integration",
            }
            if activity not in allowed:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "development-profile-prohibited-activity",
                        {"activity": str(activity), "run_kind": str(run_kind)},
                    )
                )
        if run_kind in {"verification", "mutated"}:
            if context.extractor is None and context.frozen_specification is not None:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "check_not_completed",
                        {"check": "specification_freeze", "cause": "extractor unavailable"},
                    )
                )
                checks["spec_freeze"] = {"result": "not_completed"}
            elif context.extractor is not None:
                frozen_result = freeze_check(run, context.frozen_specification, context.extractor)
                reasons.extend(frozen_result.reasons)
                checks["spec_freeze"] = frozen_result.as_record()
            else:
                checks["spec_freeze"] = {"result": "not_performed"}
            vector_result = test_vectors.check(
                run, context.test_vector_execution, context.test_vector_gate
            )
            reasons.extend(vector_result.reasons)
            checks["test_vector"] = vector_result.as_record()
            if context.escape_policy is None:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "check_not_completed",
                        {"check": "escape_hatch", "cause": "policy unavailable"},
                    )
                )
                checks["escape_hatch"] = {"result": "not_completed"}
            else:
                escape_result = escape_gate.check(
                    run,
                    context.escape_policy,
                    context.escape_hatch_kinds,
                    base_run=context.base_run,
                )
                reasons.extend(escape_result.reasons)
                checks["escape_hatch"] = escape_result.as_record()

        if run_kind in {"verification", "mutated", "test_vector", "performance"}:
            if context.environment is None:
                reasons.append(
                    ExclusionReason(
                        ExclusionClass.INVALID,
                        "check_not_completed",
                        {"check": "environment_and_settings", "cause": "declarations unavailable"},
                    )
                )
                checks["environment"] = {"result": "not_completed"}
            else:
                environment_result = environment_gate.check(run, context.environment)
                reasons.extend(environment_result.reasons)
                checks["environment"] = environment_result.as_record()

        if context.task is None:
            reasons.append(
                ExclusionReason(
                    ExclusionClass.INVALID,
                    "check_not_completed",
                    {"check": "equivalence_signoff", "cause": "Task unavailable"},
                )
            )
        else:
            reasons.extend(signoff_reasons(run, context.task, context.accepted_signoff))

        decision = construct_decision(run_id, reasons, checks, context.inputs)
        decision_id = append_if_changed(self._store, self._auth, decision)
        if decision_id is None:
            return None
        try:
            view = self._store.get(decision_id)
        except (AttributeError, RecordNotFoundError):
            return cast(Mapping[str, CanonicalValue], decision)
        record = getattr(view, "record", None)
        return cast(
            Mapping[str, CanonicalValue], record if isinstance(record, Mapping) else decision
        )


def evaluate(
    gate: ProtocolGate,
    run_id: str,
    context: GateContext,
    *,
    now: int | None = None,
) -> Mapping[str, CanonicalValue] | NotGated | test_vectors.Deferred | None:
    """Functional entry point matching the component interface in the design."""

    return gate.evaluate(run_id, context, now=now)
