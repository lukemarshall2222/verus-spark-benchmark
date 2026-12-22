from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.effort import EffortRecordHistory, derive_effort

# Feature: spark-verus-e2e-benchmark, Property 23: Iteration count equals source-change count
# **Validates: Requirements 17.7, 17.8**


def _records(hashes: list[str]) -> EffortRecordHistory:
    records: list[dict[str, object]] = [
        {
            "record_type": "task_start_event",
            "record_id": "start",
            "created_at": 0,
            "timestamp": 0,
            "participant_id": "p",
            "task_id": "t",
            "tool": "verus",
        }
    ]
    for index, source_hash in enumerate(hashes, start=1):
        records.append(
            {
                "record_type": "invocation_record",
                "record_id": f"i{index}",
                "created_at": index,
                "start_timestamp": index,
                "participant_id": "p",
                "task_id": "t",
                "tool": "verus",
                "checked_source_hash": source_hash,
            }
        )
    commit_time = len(hashes) + 1
    records.extend(
        (
            {
                "record_type": "commit_receipt",
                "record_id": "receipt",
                "created_at": commit_time,
                "commit_time": commit_time,
                "vcs_timestamp": commit_time,
                "commit_hash": "c",
                "participant_id": "p",
                "task_id": "t",
                "tool": "verus",
            },
            {
                "record_type": "run_record",
                "record_id": "run",
                "created_at": commit_time + 1,
                "run_kind": "verification",
                "condition": "primary",
                "task_outcome": "fully_verified",
                "solution_version_commit": "c",
                "participant_id": "p",
                "task_id": "t",
                "tool": "verus",
            },
            {
                "record_type": "gate_decision",
                "record_id": "gate",
                "created_at": commit_time + 2,
                "run_record_id": "run",
                "eligible": True,
            },
        )
    )
    return EffortRecordHistory(tuple(records), 100, "metrics-v1")


@given(st.lists(st.text(min_size=1, max_size=4), max_size=50))
def test_iteration_count_is_first_invocation_plus_source_hash_changes(hashes: list[str]) -> None:
    result = derive_effort("p", "t", "verus", None, _records(hashes))
    expected = sum(index == 0 or value != hashes[index - 1] for index, value in enumerate(hashes))

    assert result.iterations == expected
    assert result.invocations_counted == len(hashes)
