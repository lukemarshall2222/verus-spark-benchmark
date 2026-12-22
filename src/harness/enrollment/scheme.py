"""Balanced Latin-square counterbalancing scheme construction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from harness.canonical import encode
from harness.hashing import sha256_hex


@dataclass(frozen=True, slots=True)
class MatchedTaskSets:
    pair_id: str
    set_a: tuple[str, ...]
    set_b: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SchemeEntry:
    entry_index: int
    cell: int
    order_index: int
    tool_order: tuple[str, str]
    task_set_pair_id: str
    task_set_assignment: tuple[tuple[str, str], ...]
    task_assignment: tuple[tuple[str, tuple[str, ...]], ...]
    task_order: tuple[str, ...]

    def tasks_for(self, tool: str) -> tuple[str, ...]:
        return dict(self.task_assignment)[tool]

    def set_for(self, tool: str) -> str:
        return dict(self.task_set_assignment)[tool]


@dataclass(frozen=True, slots=True)
class CounterbalancingScheme:
    version: str
    pair: MatchedTaskSets
    orders: tuple[tuple[int, ...], ...]
    entries: tuple[SchemeEntry, ...]


class SchemeError(ValueError):
    """The matched Task sets cannot form the requested scheme."""


def _normalize_task_sets(task_sets: object) -> MatchedTaskSets:
    if isinstance(task_sets, MatchedTaskSets):
        return task_sets
    if isinstance(task_sets, Mapping):
        if "set_a" in task_sets and "set_b" in task_sets:
            pair_id = task_sets.get("pair_id", "matched-pair")
            set_a = task_sets["set_a"]
            set_b = task_sets["set_b"]
        elif len(task_sets) == 1:
            pair_id, value = next(iter(task_sets.items()))
            if isinstance(value, Mapping):
                set_a = value.get("set_a", value.get("a"))
                set_b = value.get("set_b", value.get("b"))
            elif isinstance(value, Sequence) and len(value) == 2:
                set_a, set_b = value
            else:
                raise SchemeError("matched Task-set pair must contain set_a and set_b")
        else:
            raise SchemeError("exactly one matched Task-set pair is required")
    elif (
        isinstance(task_sets, Sequence)
        and not isinstance(task_sets, (str, bytes))
        and len(task_sets) == 2
    ):
        pair_id = "matched-pair"
        set_a, set_b = task_sets
    else:
        raise SchemeError("task_sets must describe one matched pair")
    if not isinstance(pair_id, str) or not pair_id:
        raise SchemeError("Task-set pair identifier must be non-empty")
    if not isinstance(set_a, Sequence) or isinstance(set_a, (str, bytes)):
        raise SchemeError("set_a must be a Task sequence")
    if not isinstance(set_b, Sequence) or isinstance(set_b, (str, bytes)):
        raise SchemeError("set_b must be a Task sequence")
    if not all(isinstance(task, str) and task for task in (*set_a, *set_b)):
        raise SchemeError("Task identifiers must be non-empty strings")
    return MatchedTaskSets(pair_id, tuple(set_a), tuple(set_b))


def _first_balanced_order(k: int) -> tuple[int, ...]:
    order = [0]
    low = 1
    high = k - 1
    take_low = True
    while low <= high:
        order.append(low if take_low else high)
        if take_low:
            low += 1
        else:
            high -= 1
        take_low = not take_low
    return tuple(order)


def balanced_latin_orders(k: int) -> tuple[tuple[int, ...], ...]:
    """Return Williams balanced orders: k rows if even, 2k if odd."""

    if k < 1:
        raise SchemeError("k must be positive")
    first = _first_balanced_order(k)
    square = tuple(tuple((item + row) % k for item in first) for row in range(k))
    if k % 2 == 0:
        return square
    return square + tuple(tuple(reversed(row)) for row in square)


def build_scheme(task_sets: object, k: int) -> CounterbalancingScheme:
    """Cross four Tool/set cells with every balanced Latin-square order."""

    pair = _normalize_task_sets(task_sets)
    if len(pair.set_a) != k or len(pair.set_b) != k:
        raise SchemeError("both matched Task sets must contain exactly k Tasks")
    overlap = sorted(set(pair.set_a) & set(pair.set_b))
    if overlap:
        raise SchemeError(f"matched Task sets must be disjoint: {', '.join(overlap)}")
    if len(set(pair.set_a)) != k or len(set(pair.set_b)) != k:
        raise SchemeError("each matched Task set must contain each Task exactly once")

    orders = balanced_latin_orders(k)
    entries: list[SchemeEntry] = []
    for entry_index in range(4 * len(orders)):
        cell = entry_index % 4
        order_index = (entry_index // 4 + cell) % len(orders)
        tool_order = ("spark", "verus") if cell < 2 else ("verus", "spark")
        spark_set, verus_set = ("A", "B") if cell % 2 == 0 else ("B", "A")
        assignment = {"spark": spark_set, "verus": verus_set}
        ordered_sets = {
            "A": tuple(pair.set_a[index] for index in orders[order_index]),
            "B": tuple(pair.set_b[index] for index in orders[order_index]),
        }
        tasks = {
            "spark": ordered_sets[spark_set],
            "verus": ordered_sets[verus_set],
        }
        task_order = tuple(task for tool in tool_order for task in tasks[tool])
        entries.append(
            SchemeEntry(
                entry_index=entry_index,
                cell=cell,
                order_index=order_index,
                tool_order=tool_order,
                task_set_pair_id=pair.pair_id,
                task_set_assignment=tuple(sorted(assignment.items())),
                task_assignment=tuple((tool, tasks[tool]) for tool in ("spark", "verus")),
                task_order=task_order,
            )
        )
    version_payload = {
        "pair_id": pair.pair_id,
        "set_a": list(pair.set_a),
        "set_b": list(pair.set_b),
        "orders": [list(order) for order in orders],
    }
    version = f"latin-square-{sha256_hex(encode(version_payload))[:12]}"
    return CounterbalancingScheme(version, pair, orders, tuple(entries))
