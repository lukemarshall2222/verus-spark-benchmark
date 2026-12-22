from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.gate.decision import ExclusionClass, ExclusionReason, GateInputs, construct_decision

# Feature: spark-verus-e2e-benchmark, Property 14: Eligibility equals absence of exclusion reasons
# **Validates: Requirements 26.2**


@given(st.lists(st.sampled_from(list(ExclusionClass)), max_size=20))
def test_eligible_exactly_when_no_exclusion_reason(classes: list[ExclusionClass]) -> None:
    reasons = [
        ExclusionReason(value, f"reason-{index}", {"index": index})
        for index, value in enumerate(classes)
    ]
    decision = construct_decision(
        "run", reasons, {}, GateInputs("corpus", "cfg", "escape", "lines")
    )
    assert decision["eligible"] is (not classes)
