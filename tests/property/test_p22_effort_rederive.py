from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

import harness.metrics.effort as effort_module
from harness.metrics.effort import EffortRecordHistory, derive_effort

# Feature: spark-verus-e2e-benchmark, Property 22: Effort_Proxy re-derivation from records only
# **Validates: Requirements 17.1, 40.2**


class _FailOnCall:
    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"external adapter access attempted: {name}")

    def __call__(self, *args: object, **kwargs: object) -> object:
        del args, kwargs
        raise AssertionError("external adapter call attempted")


def _history(hashes: list[str], times: list[int], eligible: bool) -> EffortRecordHistory:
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
    for index, (source_hash, timestamp) in enumerate(zip(hashes, times, strict=True)):
        records.append(
            {
                "record_type": "invocation_record",
                "record_id": f"i{index}",
                "created_at": timestamp,
                "start_timestamp": timestamp,
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
                "checked_source_hash": source_hash,
            }
        )
    commit_time = max(times, default=0) + 1
    records.extend(
        (
            {
                "record_type": "commit_receipt",
                "record_id": "commit-record",
                "created_at": commit_time,
                "commit_time": commit_time,
                "vcs_timestamp": commit_time - 1,
                "commit_hash": "commit",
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
                "solution_version_commit": "commit",
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
            },
            {
                "record_type": "gate_decision",
                "record_id": "gate",
                "created_at": commit_time + 2,
                "run_record_id": "run",
                "eligible": eligible,
            },
        )
    )
    return EffortRecordHistory(tuple(records), 10, "metrics-v1")


@given(
    st.lists(st.sampled_from(["a", "b", "c"]), max_size=20),
    st.booleans(),
)
def test_effort_rederivation_uses_only_the_record_snapshot(
    hashes: list[str], eligible: bool
) -> None:
    times = list(range(1, len(hashes) + 1))
    history = _history(hashes, times, eligible)
    effort_module.TOOL_ADAPTER = _FailOnCall()

    first = derive_effort("p", "t", "spark", None, history)
    second = derive_effort("p", "t", "spark", None, history)

    assert first == second
