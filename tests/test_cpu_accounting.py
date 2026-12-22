from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from harness.canonical import NOT_AVAILABLE
from harness.cpu.cgroup import CgroupCpuError, parse_cpu_stat, sample, write_samples
from harness.cpu.ebpf_loader import parse_accumulator_output, start_solver_cpu_attribution
from harness.cpu.model import ProcessCpuUsage, SolverCpuAttribution, attribute_processes
from harness.cpu.taskstats import AccountingUnavailable, ProcessAccountingSession
from harness.cpu.verus_z3 import (
    RusageChildrenSample,
    cross_check_verus_z3,
    sample_rusage_children,
)
from harness.metrics.times import derive_times


class FakeCgroupProbe:
    def __init__(self, content: str) -> None:
        self.content = content
        self.paths: list[Path] = []

    def read_cpu_stat(self, container_cgroup: Path) -> str:
        self.paths.append(container_cgroup)
        return self.content


class FakeSession:
    def __init__(
        self,
        source: str,
        processes: Sequence[ProcessCpuUsage] = (),
        error: str | None = None,
    ) -> None:
        self.source = source
        self.processes = tuple(processes)
        self.error = error
        self.finished = 0

    def finish(self) -> Sequence[ProcessCpuUsage]:
        self.finished += 1
        if self.error is not None:
            raise AccountingUnavailable(self.error)
        return self.processes


class FakeAccountingProbe:
    def __init__(
        self,
        source: str,
        session: ProcessAccountingSession | None = None,
        start_error: str | None = None,
    ) -> None:
        self.source = source
        self.session = session
        self.start_error = start_error
        self.paths: list[Path] = []

    def start(self, container_cgroup: Path) -> ProcessAccountingSession:
        self.paths.append(container_cgroup)
        if self.start_error is not None:
            raise AccountingUnavailable(self.start_error)
        assert self.session is not None
        return self.session


class FakeRusageProbe:
    def __init__(self, samples: Sequence[RusageChildrenSample]) -> None:
        self.samples = list(samples)

    def sample(self) -> RusageChildrenSample:
        return self.samples.pop(0)


def test_cpu_stat_parsing_and_injected_sampling_write_raw_timing() -> None:
    content = "usage_usec 123456\nuser_usec 100000\nsystem_usec 23456\n"
    probe = FakeCgroupProbe(content)
    raw: dict[str, object] = {}

    before = sample("/sys/fs/cgroup/run-1", probe)
    probe.content = content.replace("123456", "130456")
    after = sample("/sys/fs/cgroup/run-1", probe)
    write_samples(raw, before, after)

    assert parse_cpu_stat(content) == 123_456
    assert probe.paths == [Path("/sys/fs/cgroup/run-1")] * 2
    assert raw == {
        "cgroup_usage_before_us": 123_456,
        "cgroup_usage_after_us": 130_456,
        "cpu_accounting_method": "cgroup_v2",
    }


@pytest.mark.parametrize(
    "content, message",
    [
        ("user_usec 1\n", "no usage_usec"),
        ("usage_usec nope\n", "not an integer"),
        ("usage_usec -1\n", "negative"),
        ("usage_usec 1\nusage_usec 2\n", "more than one"),
    ],
)
def test_cpu_stat_rejects_ambiguous_or_invalid_usage(content: str, message: str) -> None:
    with pytest.raises(CgroupCpuError, match=message):
        parse_cpu_stat(content)


def test_accumulator_output_parses_executable_path_and_runtime() -> None:
    output = json.dumps(
        {
            "entries": [
                {"executable": "/opt/verus/z3", "cpu_ns": 2_500_999},
                {"executable": "/opt/gnat/bin/alt-ergo", "cpu_usec": 1_250},
            ]
        }
    )

    processes = parse_accumulator_output(output)
    result = attribute_processes(processes, "ebpf")

    assert processes[0].total_usec == 2_500
    assert result.per_solver_cpu_us == {"alt-ergo": 1_250, "z3": 2_500}
    assert result.source == "ebpf"


def test_taskstats_fallback_wins_when_ebpf_finishing_fails() -> None:
    ebpf_session = FakeSession("ebpf", error="map read failed")
    taskstats_session = FakeSession(
        "taskstats",
        (
            ProcessCpuUsage("/usr/bin/z3", 3_000, 500),
            ProcessCpuUsage("/usr/bin/verus", 7_000, 0),
        ),
    )
    psacct_session = FakeSession("psacct", (ProcessCpuUsage("/usr/bin/z3", 9_000, 0),))
    raw: dict[str, object] = {}

    accounting = start_solver_cpu_attribution(
        "/sys/fs/cgroup/run",
        ebpf=FakeAccountingProbe("ebpf", ebpf_session),
        taskstats=FakeAccountingProbe("taskstats", taskstats_session),
        psacct=FakeAccountingProbe("psacct", psacct_session),
    )
    result = accounting.finish(raw)

    assert result.source == "taskstats"
    assert result.per_solver_cpu_us == {"z3": 3_500}
    assert raw["solver_cpu_source"] == "taskstats"
    assert raw["per_executable_cpu_us"] == {"/usr/bin/z3": 3_500}
    assert ebpf_session.finished == taskstats_session.finished == psacct_session.finished == 1


def test_psacct_fallback_is_used_when_earlier_probes_cannot_start() -> None:
    psacct_session = FakeSession("psacct", (ProcessCpuUsage("/opt/cvc5", 4_000, 1_000),))
    accounting = start_solver_cpu_attribution(
        "/sys/fs/cgroup/run",
        ebpf=FakeAccountingProbe("ebpf", start_error="not permitted"),
        taskstats=FakeAccountingProbe("taskstats", start_error="family unavailable"),
        psacct=FakeAccountingProbe("psacct", psacct_session),
    )

    result = accounting.finish()

    assert result.source == "psacct"
    assert result.per_solver_cpu_us == {"cvc5": 5_000}


def test_unavailable_solver_attribution_marks_only_solver_cpu_incomplete() -> None:
    raw: dict[str, object] = {
        "tool": "spark",
        "tool_start_us": 0,
        "tool_exit_us": 10_000,
        "container_startup_us": 1_000,
        "cgroup_usage_before_us": 20_000,
        "cgroup_usage_after_us": 28_000,
        "cpu_accounting_method": "cgroup_v2",
        "cores": 2,
    }
    accounting = start_solver_cpu_attribution("/sys/fs/cgroup/run")

    attribution = accounting.finish(raw)
    times = derive_times(raw, "verification", {})

    assert attribution.per_executable_cpu_us is None
    assert raw["solver_cpu_source"] == "unattributable"
    assert times.wall_clock_ms == 10
    assert times.total_cpu_ms == 8
    assert times.solver_cpu_ms == NOT_AVAILABLE
    assert times.cpu_accounting_method == "cgroup_v2"
    assert times.solver_cpu_unattributable_reason is not None
    assert times.markers.timing == ("solver_cpu_ms",)


def test_verus_z3_cross_check_records_accumulator_rusage_and_reported_time() -> None:
    attribution = attribute_processes(
        (ProcessCpuUsage("/opt/verus/z3", 4_000, 1_000),), "taskstats"
    )
    probe = FakeRusageProbe((RusageChildrenSample(100, 50), RusageChildrenSample(4_100, 850)))
    before = sample_rusage_children(probe)
    after = sample_rusage_children(probe)
    raw: dict[str, object] = {}

    result = cross_check_verus_z3(
        attribution,
        rusage_before=before,
        rusage_after=after,
        verus_reported_smt_ms=6,
        direct_children_are_z3_only=True,
        raw_timing=raw,
    )

    assert result.measured_z3_cpu_us == 5_000
    assert result.source_used == "taskstats"
    assert result.rusage_children_cpu_us == 4_800
    assert result.rusage_difference_us == 200
    assert result.reported_smt_difference_us == -1_000
    assert raw["verus_z3_cross_check"] == result.timing_fields()["verus_z3_cross_check"]


def test_verus_cross_check_keeps_unattributable_source_and_ignores_mixed_children() -> None:
    result = cross_check_verus_z3(
        SolverCpuAttribution.unavailable("all probes denied"),
        rusage_before=RusageChildrenSample(0, 0),
        rusage_after=RusageChildrenSample(9_000, 0),
        verus_reported_smt_ms=9,
        direct_children_are_z3_only=False,
    )

    assert result.measured_z3_cpu_us is None
    assert result.source_used == "unattributable"
    assert result.rusage_children_cpu_us is None
    assert result.reported_smt_difference_us is None
