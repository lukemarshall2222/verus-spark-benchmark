from __future__ import annotations

from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, rule

from harness.canonical import encode
from harness.gate.decision import ExclusionClass, ExclusionReason, GateInputs, construct_decision

# Feature: spark-verus-e2e-benchmark, Property 12: Gate_Decision determinism
# **Validates: Requirements 26.4**


class GateDeterminismMachine(RuleBasedStateMachine):
    @initialize()
    def start(self) -> None:
        self.snapshots: list[tuple[object, object]] = []

    @rule(
        code=st.text(min_size=1, max_size=20),
        exclusion_class=st.sampled_from(list(ExclusionClass)),
        corpus=st.text(min_size=1, max_size=12),
    )
    def evaluate_twice(self, code: str, exclusion_class: ExclusionClass, corpus: str) -> None:
        reasons = [ExclusionReason(exclusion_class, code, {"value": code})]
        inputs = GateInputs(corpus, "cfg", "escape-v1", "lines-v1", ("manual",))
        first = construct_decision("run", reasons, {"check": {"result": "failed"}}, inputs)
        second = construct_decision("run", reasons, {"check": {"result": "failed"}}, inputs)
        assert encode(first) == encode(second)
        self.snapshots.append((first, second))


TestGateDeterminism = GateDeterminismMachine.TestCase
