"""Enrollment-close counterbalancing balance report."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from harness.enrollment.scheme import CounterbalancingScheme


@dataclass(frozen=True, slots=True)
class PositionCount:
    task_set: str
    tool: str
    task: str
    position: int
    novices: int


@dataclass(frozen=True, slots=True)
class BalanceReport:
    scheme_version: str
    per_entry_counts: tuple[int, ...]
    entry_spread: int
    per_cell_counts: tuple[int, int, int, int]
    cell_spread: int
    orders_used: tuple[int, ...]
    position_counts: tuple[PositionCount, ...]


def _current(enrollments: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    superseded = {
        record["supersedes"] for record in enrollments if isinstance(record.get("supersedes"), str)
    }
    return tuple(record for record in enrollments if record.get("record_id") not in superseded)


def balance_report(
    enrollments: Sequence[Mapping[str, Any]], scheme: CounterbalancingScheme
) -> BalanceReport:
    """Count current novice assignments by entry, cell, order, and Task position."""

    entry_counts = [0] * len(scheme.entries)
    cell_counts = [0, 0, 0, 0]
    orders: set[int] = set()
    positions: Counter[tuple[str, str, str, int]] = Counter()
    for enrollment in _current(enrollments):
        if enrollment.get("arm") != "Novice_Arm":
            continue
        scheme_record = enrollment.get("scheme")
        if not isinstance(scheme_record, Mapping) or scheme_record.get("version") != scheme.version:
            continue
        entry_index = scheme_record.get("entry_index")
        cell = scheme_record.get("cell")
        order_index = scheme_record.get("order_index")
        if not isinstance(entry_index, int) or not 0 <= entry_index < len(entry_counts):
            continue
        if not isinstance(cell, int) or not 0 <= cell < 4:
            continue
        entry_counts[entry_index] += 1
        cell_counts[cell] += 1
        if isinstance(order_index, int):
            orders.add(order_index)
        set_assignment = scheme_record.get("task_set_assignment")
        task_assignment = enrollment.get("task_assignment")
        if not isinstance(set_assignment, Mapping) or not isinstance(task_assignment, Mapping):
            continue
        for tool in ("spark", "verus"):
            task_set = set_assignment.get(tool)
            tasks = task_assignment.get(tool)
            if not isinstance(task_set, str) or not isinstance(tasks, list):
                continue
            for position, task in enumerate(tasks, start=1):
                if isinstance(task, str):
                    positions[(task_set, tool, task, position)] += 1

    position_counts = tuple(
        PositionCount(task_set, tool, task, position, count)
        for (task_set, tool, task, position), count in sorted(positions.items())
    )
    return BalanceReport(
        scheme_version=scheme.version,
        per_entry_counts=tuple(entry_counts),
        entry_spread=max(entry_counts) - min(entry_counts),
        per_cell_counts=(cell_counts[0], cell_counts[1], cell_counts[2], cell_counts[3]),
        cell_spread=max(cell_counts) - min(cell_counts),
        orders_used=tuple(sorted(orders)),
        position_counts=position_counts,
    )
