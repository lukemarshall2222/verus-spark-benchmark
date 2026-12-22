from __future__ import annotations

from tempfile import TemporaryDirectory

from hypothesis import given
from hypothesis import strategies as st

from harness.gate.decision import (
    ExclusionClass,
    ExclusionReason,
    GateInputs,
    append_if_changed,
    construct_decision,
)
from harness.store.auth import default_principal
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 13: Gate_Decision idempotence
# **Validates: Requirements 26.10**


@given(st.lists(st.text(min_size=1, max_size=12), max_size=6, unique=True))
def test_unchanged_decision_is_not_appended(codes: list[str]) -> None:
    with (
        TemporaryDirectory() as directory,
        ResultsStoreService(f"{directory}/store.sqlite3") as store,
    ):
        runner = default_principal("runner")
        gate = default_principal("protocol_gate")
        run_id = store.append(runner, {"record_type": "run_record", "run_kind": "test_vector"})
        reasons = [ExclusionReason(ExclusionClass.INVALID, code, {"code": code}) for code in codes]
        decision = construct_decision(
            run_id, reasons, {}, GateInputs("corpus", "cfg", "escape", "lines")
        )
        assert append_if_changed(store, gate, decision) is not None
        assert append_if_changed(store, gate, decision) is None
        assert len(store.query(record_type="gate_decision")) == 1
