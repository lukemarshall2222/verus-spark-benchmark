from __future__ import annotations

from collections.abc import Mapping
from tempfile import TemporaryDirectory

from hypothesis import given
from hypothesis import strategies as st

from harness.gate.reference import record_reference_solution
from harness.store.auth import default_principal
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 33:
# Reference_Solution_Version is the last Eligible fully verified commit
# **Validates: Requirements 26.19, 26.20**


@given(st.lists(st.tuples(st.booleans(), st.booleans()), max_size=15))
def test_reference_matches_independent_last_commit_model(states: list[tuple[bool, bool]]) -> None:
    with (
        TemporaryDirectory() as directory,
        ResultsStoreService(f"{directory}/store.sqlite3") as store,
    ):
        runner = default_principal("runner")
        gate = default_principal("protocol_gate")
        runs: list[Mapping[str, object]] = []
        expected: str | None = None
        for index, (fully_verified, eligible) in enumerate(states):
            commit = f"commit-{index}"
            run = {
                "record_type": "run_record",
                "run_kind": "verification",
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
                "condition": "primary",
                "solution_version_commit": commit,
                "commit_timestamp": index,
                "task_outcome": "fully_verified" if fully_verified else "partially_verified",
            }
            run_id = store.append(runner, run)
            stored = dict(store.get(run_id).record)
            runs.append(stored)
            store.append(
                gate,
                {
                    "record_type": "gate_decision",
                    "run_record": run_id,
                    "eligible": eligible,
                    "exclusion_reasons": []
                    if eligible
                    else [{"class": "unscored", "code": "excluded", "detail": {}}],
                },
            )
            if fully_verified and eligible:
                expected = commit
        work_period = {
            "participant_id": "p",
            "task_id": "t",
            "tool": "spark",
            "is_repair": False,
            "end_time": 100,
        }
        selected = record_reference_solution(work_period, runs, store, gate, recorded_at=101)
        assert selected.ready
        assert selected.solution_version_commit == expected
        assert selected.no_performance_runs is (expected is None)
