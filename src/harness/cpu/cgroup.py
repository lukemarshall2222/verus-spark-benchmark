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
    raw_timing: MutableMapping[str, object],
    before_usage_usec: int,
    after_usage_usec: int,
    *,
    guest_cgroup_id: str | None = None,
    fixed_cpuset: str | None = None,
    scored: bool = False,
) -> None:
    """Write cgroup samples and scored guest provenance into raw timing."""

    for name, value in (
        ("before_usage_usec", before_usage_usec),
        ("after_usage_usec", after_usage_usec),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if after_usage_usec < before_usage_usec:
        raise CgroupCpuError("cgroup usage_usec decreased during the Tool invocation")
    if scored and (not guest_cgroup_id or not fixed_cpuset):
        raise CgroupCpuError(
            "scored CPU accounting requires a guest cgroup identity and effective fixed cpuset"
        )
    raw_timing["cgroup_usage_before_us"] = before_usage_usec
    raw_timing["cgroup_usage_after_us"] = after_usage_usec
    raw_timing["cpu_accounting_method"] = "guest_cgroup_v2" if scored else "cgroup_v2"
    if guest_cgroup_id is not None:
        raw_timing["guest_cgroup_id"] = guest_cgroup_id
    if fixed_cpuset is not None:
        raw_timing["fixed_cpuset"] = fixed_cpuset


def verify_scored_capability(
    *,
    cgroup_version: str,
    cgroup_mode: str,
    delegated_enforcement_confirmed: bool,
    effective_cpuset: str,
    declared_cpuset: str,
) -> None:
    """Fail closed when guest cgroup-v2 accounting or cpuset control is unavailable."""

    if cgroup_version != "v2":
        raise CgroupCpuError("scored CPU accounting requires guest cgroup v2")
    if cgroup_mode not in {"rootful", "delegated"}:
        raise CgroupCpuError("scored CPU accounting requires rootful or delegated cgroups")
    if cgroup_mode == "delegated" and not delegated_enforcement_confirmed:
        raise CgroupCpuError("delegated cgroup accounting and cpuset enforcement are unconfirmed")
    if not effective_cpuset or effective_cpuset != declared_cpuset:
        raise CgroupCpuError(
            f"effective cpuset {effective_cpuset!r} does not match declared {declared_cpuset!r}"
        )
