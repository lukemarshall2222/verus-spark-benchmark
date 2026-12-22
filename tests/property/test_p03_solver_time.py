"""Property 3: Solver time is bounded by total time.

**Validates: Requirements 13.5, 13.6, 13.12**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.times import RawTimingFile, derive_times


@given(
    z3_us=st.integers(min_value=0, max_value=10**9),
    cvc5_us=st.integers(min_value=0, max_value=10**9),
    tool_us=st.integers(min_value=0, max_value=10**9),
)
def test_solver_cpu_never_exceeds_total_cpu(z3_us: int, cvc5_us: int, tool_us: int) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 3: Solver time is bounded by total time
    total_us = z3_us + cvc5_us + tool_us
    raw = RawTimingFile(
        tool="spark",
        tool_start_us=10,
        tool_exit_us=total_us + 10,
        container_startup_us=1000,
        cgroup_usage_before_us=500,
        cgroup_usage_after_us=total_us + 500,
        cores=8,
        per_executable_cpu_us={"/usr/bin/z3": z3_us, "/usr/bin/cvc5": cvc5_us},
        solver_executables={"z3": ("/usr/bin/z3",), "cvc5": ("/usr/bin/cvc5",)},
    )

    times = derive_times(raw, "verification", {})

    assert isinstance(times.solver_cpu_ms, int)
    assert isinstance(times.total_cpu_ms, int)
    assert times.solver_cpu_ms <= times.total_cpu_ms
