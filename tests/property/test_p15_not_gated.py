from __future__ import annotations

from tempfile import TemporaryDirectory

from hypothesis import given
from hypothesis import strategies as st

from harness.gate.decision import EligibilityState, eligibility
from harness.store.auth import default_principal
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 15: Not_Gated is never Eligible
# **Validates: Requirements 26.7, 37.5**


@given(st.lists(st.booleans(), max_size=20))
def test_latest_gate_decision_always_controls_eligibility(statuses: list[bool]) -> None:
    with (
        TemporaryDirectory() as directory,
        ResultsStoreService(f"{directory}/store.sqlite3") as store,
    ):
        run_id = store.append(
            default_principal("runner"),
            {"record_type": "run_record", "run_kind": "test_vector"},
        )
        gate = default_principal("protocol_gate")
        assert eligibility(store, run_id).state is EligibilityState.NOT_GATED
        assert not eligibility(store, run_id).eligible
        for index, status in enumerate(statuses):
            reasons = [] if status else [{"class": "invalid", "code": f"r-{index}", "detail": {}}]
            store.append(
                gate,
                {
                    "record_type": "gate_decision",
                    "run_record": run_id,
                    "eligible": status,
                    "exclusion_reasons": reasons,
                },
            )
            assert eligibility(store, run_id).eligible is status
