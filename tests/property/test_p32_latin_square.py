"""Property 32 for novice counterbalancing."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.enrollment.balance import balance_report
from harness.enrollment.scheme import build_scheme

# Feature: spark-verus-e2e-benchmark, Property 32: Latin-square scheme assignment stays balanced
# **Validates: Requirements 25.3, 25.13**


@given(k=st.integers(min_value=1, max_value=10), enrollment_count=st.integers(0, 500))
def test_latin_square_round_robin_assignment_stays_balanced(k: int, enrollment_count: int) -> None:
    task_sets = {
        "pair": {
            "set_a": [f"a-{index}" for index in range(k)],
            "set_b": [f"b-{index}" for index in range(k)],
        }
    }
    scheme = build_scheme(task_sets, k)
    enrollments: list[dict[str, object]] = []
    for participant in range(enrollment_count):
        entry = scheme.entries[participant % len(scheme.entries)]
        enrollments.append(
            {
                "record_id": f"enrollment-{participant}",
                "arm": "Novice_Arm",
                "task_assignment": {tool: list(tasks) for tool, tasks in entry.task_assignment},
                "scheme": {
                    "version": scheme.version,
                    "entry_index": entry.entry_index,
                    "cell": entry.cell,
                    "order_index": entry.order_index,
                    "task_set_assignment": dict(entry.task_set_assignment),
                },
            }
        )

    pairs = {(entry.cell, entry.order_index) for entry in scheme.entries}
    assert len(pairs) == len(scheme.entries)
    assert all(
        {entry.cell for entry in scheme.entries[start : start + 4]} == {0, 1, 2, 3}
        for start in range(0, len(scheme.entries), 4)
    )
    report = balance_report(enrollments, scheme)
    assert report.entry_spread <= 1
    assert report.cell_spread <= 1
