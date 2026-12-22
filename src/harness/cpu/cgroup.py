"""cgroup-v2 total CPU sampling for timed Tool invocations."""

from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import Path
from typing import Protocol


class CgroupCpuError(RuntimeError):
    """Raised when a cgroup-v2 CPU sample cannot be read safely."""


class CgroupProbe(Protocol):
    """Injectable boundary for reading a container's ``cpu.stat`` file."""

    def read_cpu_stat(self, container_cgroup: Path) -> str: ...


class FileCgroupProbe:
    """Read cgroup-v2 accounting from the local Linux filesystem."""

    def read_cpu_stat(self, container_cgroup: Path) -> str:
        try:
            return (container_cgroup / "cpu.stat").read_text(encoding="ascii")
        except OSError as error:
            raise CgroupCpuError(
                f"could not read cgroup CPU statistics for {container_cgroup}: {error}"
            ) from error


def parse_cpu_stat(content: str) -> int:
    """Return the unique non-negative ``usage_usec`` value from ``cpu.stat``."""

    usage: int | None = None
    for line_number, line in enumerate(content.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 2:
            raise CgroupCpuError(f"invalid cpu.stat line {line_number}: {line!r}")
        if fields[0] != "usage_usec":
            continue
        if usage is not None:
            raise CgroupCpuError("cpu.stat contains more than one usage_usec field")
        try:
            usage = int(fields[1], 10)
        except ValueError as error:
            raise CgroupCpuError("cpu.stat usage_usec is not an integer") from error
        if usage < 0:
            raise CgroupCpuError("cpu.stat usage_usec is negative")
    if usage is None:
        raise CgroupCpuError("cpu.stat has no usage_usec field")
    return usage


def sample(container_cgroup: Path | str, probe: CgroupProbe | None = None) -> int:
    """Sample total user-plus-system CPU from a container cgroup.

    The Runner calls this immediately before and after the Tool invocation. The
    returned value is an integer number of microseconds suitable for archiving.
    """

    cgroup = Path(container_cgroup)
    return parse_cpu_stat((probe or FileCgroupProbe()).read_cpu_stat(cgroup))


def write_samples(
    raw_timing: MutableMapping[str, object], before_usage_usec: int, after_usage_usec: int
) -> None:
    """Write cgroup samples into the run's raw timing object."""

    for name, value in (
        ("before_usage_usec", before_usage_usec),
        ("after_usage_usec", after_usage_usec),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if after_usage_usec < before_usage_usec:
        raise CgroupCpuError("cgroup usage_usec decreased during the Tool invocation")
    raw_timing["cgroup_usage_before_us"] = before_usage_usec
    raw_timing["cgroup_usage_after_us"] = after_usage_usec
    raw_timing["cpu_accounting_method"] = "cgroup_v2"
