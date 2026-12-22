"""Protocol gate checks and append-only decisions."""

from harness.gate.decision import (
    Eligibility,
    EligibilityState,
    ExclusionClass,
    ExclusionReason,
    GateInputs,
    append_if_changed,
    construct_decision,
    eligibility,
    latest_gate_decision,
)
from harness.gate.evaluate import GateContext, NotGated, ProtocolGate, evaluate
from harness.gate.reference import (
    ReferenceSelection,
    Track6Readiness,
    record_reference_solution,
    track6_readiness,
)
from harness.gate.test_vectors import Deferred

__all__ = [
    "Deferred",
    "Eligibility",
    "EligibilityState",
    "ExclusionClass",
    "ExclusionReason",
    "GateContext",
    "GateInputs",
    "NotGated",
    "ProtocolGate",
    "ReferenceSelection",
    "Track6Readiness",
    "append_if_changed",
    "construct_decision",
    "eligibility",
    "evaluate",
    "latest_gate_decision",
    "record_reference_solution",
    "track6_readiness",
]
