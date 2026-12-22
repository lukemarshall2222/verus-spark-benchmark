from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.effort import EffortRecordHistory, derive_effort

# Feature: spark-verus-e2e-benchmark, Property 24: Active time never exceeds calendar time
# **Validates: Requirements 17.9, 17.10**


@given(
    st.lists(st.integers(min_value=0, max_value=10_000), max_size=30),
    st.integers(min_value=0, max_value=10_000),
)
def test_active_time_never_exceeds_calendar_time(raw_times: list[int], threshold: int) -> None:
    times = sorted(raw_times)
    commit_time = max(times, default=0) + 1
    records: list[dict[str, object]] = [
        {
            "record_type": "task_start_event",
            "record_id": "start",
            "created_at": 0,
            "timestamp": 0,
            "participant_id": "p",
            "task_id": "t",
            "tool": "spark",
        }
    ]
    for index, timestamp in enumerate(times):
        records.append(
            {
                "record_type": "invocation_record",
                "record_id": f"i{index}",
                "created_at": timestamp,
                "start_timestamp": timestamp,
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
                "checked_source_hash": str(index),
            }
        )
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
                "tool": "spark",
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
                "tool": "spark",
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
    history = EffortRecordHistory(tuple(records), threshold, "metrics-v1")

    result = derive_effort("p", "t", "spark", None, history)

    assert isinstance(result.active_time_ms, int)
    assert isinstance(result.calendar_time_ms, int)
    assert 0 <= result.active_time_ms <= result.calendar_time_ms
