"""Event-scoped and authenticated manual gate re-evaluation."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue
from harness.gate.evaluate import GateContext, NotGated, ProtocolGate
from harness.gate.test_vectors import Deferred
from harness.store.auth import AuthContext, Role


class ReEvaluationStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True)
class ReEvaluationError(ValueError):
    message: str

    def __str__(self) -> str:
        return self.message


ContextFactory = Callable[[str], GateContext]


def trigger_scope(
    trigger: str,
    event: Mapping[str, object],
    runs: Sequence[Mapping[str, CanonicalValue]],
) -> tuple[str, ...]:
    """Resolve exactly the run scope defined for each re-evaluation event."""

    selected: list[str] = []
    for run in runs:
        include = False
        if trigger in {"judgment_stored", "policy_changed", "signoff_accepted"}:
            include = run.get("task_id") == event.get("task_id")
        elif trigger == "approved_version":
            include = run.get("corpus_commit") == event.get("commit") or run.get(
                "config_commit"
            ) == event.get("commit")
        elif trigger == "test_vector_execution":
            include = run.get("solution_version_commit") == event.get("solution_version_commit")
        elif trigger in {"correction", "derived_record"}:
            target = event.get("references_run", event.get("target_id"))
            include = run.get("record_id") == target or run.get("run_record_id") == target
        if include:
            raw_id = run.get("run_record_id", run.get("record_id"))
            if isinstance(raw_id, str):
                selected.append(raw_id)
    return tuple(dict.fromkeys(selected))


def reevaluate(
    gate: ProtocolGate,
    run_ids: Sequence[str],
    context_factory: ContextFactory,
) -> tuple[Mapping[str, CanonicalValue], ...]:
    """Evaluate a scope, returning only newly appended Gate_Decisions."""

    decisions: list[Mapping[str, CanonicalValue]] = []
    for run_id in run_ids:
        result = gate.evaluate(run_id, context_factory(run_id))
        if isinstance(result, Mapping):
            decisions.append(result)
        elif isinstance(result, (NotGated, Deferred)):
            continue
    return tuple(decisions)


def manual_reevaluate(
    gate: ProtocolGate,
    store: ReEvaluationStore,
    auth: AuthContext,
    run_ids: Sequence[str],
    reason: str | None,
    context_factory: ContextFactory,
    *,
    timestamp: int | None = None,
) -> tuple[Mapping[str, CanonicalValue], ...]:
    """Require researcher authentication and append the command audit record."""

    if not reason or not reason.strip():
        raise ReEvaluationError("manual re-evaluation requires a reason")
    if not auth.has_role(Role.RESEARCHER):
        raise ReEvaluationError("manual re-evaluation requires the researcher role")
    store.append(
        auth,
        {
            "record_type": "re_evaluation_record",
            "researcher_name": auth.name,
            "reason": reason,
            "time": time.time_ns() // 1_000_000 if timestamp is None else timestamp,
            "run_ids": list(run_ids),
        },
    )
    return reevaluate(gate, run_ids, context_factory)
