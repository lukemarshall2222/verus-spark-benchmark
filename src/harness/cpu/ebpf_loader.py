"""Lifecycle and output parsing for cgroup-scoped Solver CPU accounting."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from harness.cpu.model import ProcessCpuUsage, SolverCpuAttribution, attribute_processes
from harness.cpu.taskstats import (
    AccountingUnavailable,
    ProcessAccountingProbe,
    ProcessAccountingSession,
    parse_process_accounting,
)

BPF_SOURCE = Path(__file__).with_name("ebpf") / "solver_cpu.bpf.c"


class EbpfAccountingProbe:
    """Attach the packaged eBPF program through an injected host loader.

    Production measurement hosts provide a privileged libbpf loader callable.
    The callable receives the BPF source and cgroup path and returns an active
    session. A host that cannot load the program raises ``AccountingUnavailable``
    so taskstats and psacct can be tried without changing total cgroup timing.
    """

    source = "ebpf"

    def __init__(
        self,
        attach: Callable[[Path, Path], ProcessAccountingSession],
        source_path: Path = BPF_SOURCE,
    ) -> None:
        self._attach = attach
        self._source_path = source_path

    def start(self, container_cgroup: Path) -> ProcessAccountingSession:
        if not self._source_path.is_file():
            raise AccountingUnavailable(f"eBPF source is missing: {self._source_path}")
        try:
            return self._attach(self._source_path, container_cgroup)
        except AccountingUnavailable:
            raise
        except Exception as error:
            raise AccountingUnavailable(f"eBPF attach failed: {error}") from error


def _non_negative_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"eBPF accumulator field {field} must be a non-negative integer")
    return value


def parse_accumulator_output(data: bytes | str | object) -> tuple[ProcessCpuUsage, ...]:
    """Parse the eBPF loader's canonical JSON accumulator output.

    The preferred form is ``{"entries": [{"executable": ..., "cpu_ns": ...}]}``.
    ``per_executable_cpu_us`` is also accepted because it is the exact shape
    archived in raw timing files.
    """

    decoded: object = json.loads(data) if isinstance(data, (bytes, str)) else data
    if isinstance(decoded, Mapping) and "per_executable_cpu_us" in decoded:
        values = decoded["per_executable_cpu_us"]
        if not isinstance(values, Mapping):
            raise ValueError("per_executable_cpu_us must be an object")
        records = []
        for executable, cpu_usec in values.items():
            if not isinstance(executable, str) or not executable:
                raise ValueError("eBPF executable keys must be non-empty strings")
            records.append(
                ProcessCpuUsage(
                    executable,
                    _non_negative_int(cpu_usec, "cpu_usec"),
                    0,
                )
            )
        return tuple(records)
    if isinstance(decoded, Mapping) and "entries" in decoded:
        entries = decoded["entries"]
        if not isinstance(entries, Sequence) or isinstance(entries, (bytes, str)):
            raise ValueError("eBPF entries must be an array")
        normalized: list[dict[str, object]] = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise ValueError("each eBPF accumulator entry must be an object")
            executable = entry.get("executable")
            if not isinstance(executable, str) or not executable:
                raise ValueError("eBPF executable must be a non-empty string")
            if "cpu_ns" in entry:
                cpu_usec = _non_negative_int(entry["cpu_ns"], "cpu_ns") // 1000
            else:
                cpu_usec = _non_negative_int(entry.get("cpu_usec"), "cpu_usec")
            normalized.append({"executable": executable, "cpu_usec": cpu_usec})
        return parse_process_accounting({"processes": normalized})
    return parse_process_accounting(decoded)


@dataclass(slots=True)
class SolverCpuSession:
    """All accounting probes that successfully attached before a Tool run."""

    sessions: tuple[ProcessAccountingSession, ...]
    startup_errors: tuple[str, ...] = ()
    _finished: bool = False

    def finish(self, raw_timing: MutableMapping[str, object] | None = None) -> SolverCpuAttribution:
        """Select eBPF, then taskstats, then psacct, and archive the result."""

        if self._finished:
            raise RuntimeError("Solver CPU session already finished")
        self._finished = True
        results: dict[str, Sequence[ProcessCpuUsage]] = {}
        errors = list(self.startup_errors)
        for session in self.sessions:
            try:
                results[session.source] = session.finish()
            except AccountingUnavailable as error:
                errors.append(f"{session.source}: {error}")
        attribution: SolverCpuAttribution | None = None
        for source in ("ebpf", "taskstats", "psacct"):
            if source in results:
                attribution = attribute_processes(results[source], source)
                break
        if attribution is None:
            reason = "; ".join(errors) or "eBPF, taskstats, and psacct are unavailable"
            attribution = SolverCpuAttribution.unavailable(reason)
        if raw_timing is not None:
            raw_timing.update(attribution.timing_fields())
        return attribution


def start_solver_cpu_attribution(
    container_cgroup: Path | str,
    *,
    ebpf: ProcessAccountingProbe | None = None,
    taskstats: ProcessAccountingProbe | None = None,
    psacct: ProcessAccountingProbe | None = None,
) -> SolverCpuSession:
    """Start every available accounting probe before the Tool invocation.

    Starting fallback listeners at the same boundary permits a taskstats result
    when eBPF attaches but later fails to read its map. Probe output remains
    cgroup-scoped; no host-wide process totals are accepted here.
    """

    cgroup = Path(container_cgroup)
    sessions: list[ProcessAccountingSession] = []
    errors: list[str] = []
    for expected_source, probe in (
        ("ebpf", ebpf),
        ("taskstats", taskstats),
        ("psacct", psacct),
    ):
        if probe is None:
            errors.append(f"{expected_source}: not configured")
            continue
        if probe.source != expected_source:
            raise ValueError(f"{expected_source} probe reports unexpected source {probe.source!r}")
        try:
            session = probe.start(cgroup)
        except AccountingUnavailable as error:
            errors.append(f"{expected_source}: {error}")
            continue
        if session.source != expected_source:
            raise ValueError(
                f"{expected_source} session reports unexpected source {session.source!r}"
            )
        sessions.append(session)
    return SolverCpuSession(tuple(sessions), tuple(errors))
