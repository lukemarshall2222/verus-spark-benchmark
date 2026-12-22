"""Verus Z3 CPU measurement and independent child-time cross-checks."""

from __future__ import annotations

import resource
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from typing import Protocol

from harness.cpu.model import SolverCpuAttribution


@dataclass(frozen=True, slots=True)
class RusageChildrenSample:
    """Integer-microsecond ``RUSAGE_CHILDREN`` observation."""

    user_usec: int
    system_usec: int

    def __post_init__(self) -> None:
        for name, value in (("user_usec", self.user_usec), ("system_usec", self.system_usec)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def total_usec(self) -> int:
        return self.user_usec + self.system_usec


class RusageChildrenProbe(Protocol):
    def sample(self) -> RusageChildrenSample: ...


class ResourceRusageChildrenProbe:
    """Read child CPU from the direct parent process using ``getrusage``."""

    def sample(self) -> RusageChildrenSample:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return RusageChildrenSample(
            int(usage.ru_utime * 1_000_000),
            int(usage.ru_stime * 1_000_000),
        )


def sample_rusage_children(
    probe: RusageChildrenProbe | None = None,
) -> RusageChildrenSample:
    """Take one injectable direct-child CPU observation."""

    return (probe or ResourceRusageChildrenProbe()).sample()


@dataclass(frozen=True, slots=True)
class VerusZ3CrossCheck:
    """Archived comparison values without fabricating a confirmation result."""

    measured_z3_cpu_us: int | None
    source_used: str
    rusage_children_cpu_us: int | None
    verus_reported_smt_ms: int | None
    rusage_difference_us: int | None
    reported_smt_difference_us: int | None

    def timing_fields(self) -> dict[str, object]:
        return {
            "verus_z3_cross_check": {
                "measured_z3_cpu_us": self.measured_z3_cpu_us,
                "source_used": self.source_used,
                "rusage_children_cpu_us": self.rusage_children_cpu_us,
                "verus_reported_smt_ms": self.verus_reported_smt_ms,
                "rusage_difference_us": self.rusage_difference_us,
                "reported_smt_difference_us": self.reported_smt_difference_us,
            }
        }


def rusage_children_delta(before: RusageChildrenSample, after: RusageChildrenSample) -> int:
    """Return child CPU consumed between two direct-parent observations."""

    delta = after.total_usec - before.total_usec
    if delta < 0:
        raise ValueError("RUSAGE_CHILDREN decreased during the Tool invocation")
    return delta


def cross_check_verus_z3(
    attribution: SolverCpuAttribution,
    *,
    rusage_before: RusageChildrenSample | None,
    rusage_after: RusageChildrenSample | None,
    verus_reported_smt_ms: int | None,
    direct_children_are_z3_only: bool,
    raw_timing: MutableMapping[str, object] | None = None,
) -> VerusZ3CrossCheck:
    """Cross-check measured Z3 CPU against two independent observations.

    The process-accounting accumulator remains authoritative. RUSAGE_CHILDREN is
    recorded only when the measured process has no non-Z3 direct children, and
    Verus's SMT time remains a separately labelled Tool-reported value. No
    agreement threshold or confirmation status is inferred here; experiment G
    records that result later on the pinned image and Hardware_Class.
    """

    if verus_reported_smt_ms is not None and (
        isinstance(verus_reported_smt_ms, bool)
        or not isinstance(verus_reported_smt_ms, int)
        or verus_reported_smt_ms < 0
    ):
        raise ValueError("Verus-reported SMT time must be non-negative integer milliseconds")
    per_solver = attribution.per_solver_cpu_us
    measured = per_solver.get("z3", 0) if per_solver is not None else None
    source = attribution.source or "unattributable"

    rusage_cpu: int | None = None
    if direct_children_are_z3_only:
        if (rusage_before is None) != (rusage_after is None):
            raise ValueError("both RUSAGE_CHILDREN samples must be present together")
        if rusage_before is not None and rusage_after is not None:
            rusage_cpu = rusage_children_delta(rusage_before, rusage_after)

    reported_us = verus_reported_smt_ms * 1000 if verus_reported_smt_ms is not None else None
    result = VerusZ3CrossCheck(
        measured,
        source,
        rusage_cpu,
        verus_reported_smt_ms,
        measured - rusage_cpu if measured is not None and rusage_cpu is not None else None,
        measured - reported_us if measured is not None and reported_us is not None else None,
    )
    if raw_timing is not None:
        raw_timing.update(result.timing_fields())
    return result


def reported_z3_time(tool_reported_solver_ms: Mapping[str, int]) -> int | None:
    """Read the separately labelled Z3 value from parsed Verus timing output."""

    value = tool_reported_solver_ms.get("z3")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Tool-reported Z3 time must be non-negative integer milliseconds")
    return value
