"""Dependency-respecting declaration reordering."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Protocol

from harness.mutation.common import (
    MutatedSources,
    MutationNotRun,
    SourceMutationKind,
    SourceSolution,
)
from harness.parsers.protocols import ParserRegion
from harness.spec.elements import SourceSpan


class Regions(Protocol):
    def regions(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserRegion]: ...


def _transitive_dependencies(region: ParserRegion) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {name: set() for name in region.declarations}
    for declaration, depends_on in region.dependencies:
        if declaration not in result or depends_on not in result:
            raise ValueError(f"region {region.region_id} has an edge outside its declarations")
        result[declaration].add(depends_on)
    changed = True
    while changed:
        changed = False
        for declaration in region.declarations:
            expanded = set(result[declaration])
            for dependency in tuple(result[declaration]):
                expanded.update(result[dependency])
            if expanded != result[declaration]:
                result[declaration] = expanded
                changed = True
    if any(name in dependencies for name, dependencies in result.items()):
        raise ValueError(f"region {region.region_id} dependency graph has a cycle")
    return result


def _second_order(region: ParserRegion, rng: random.Random) -> tuple[str, ...] | None:
    """Draw a legal non-original order, with a guaranteed adjacent-swap fallback."""

    original = region.declarations
    fixed = set(region.fixed_positions)
    closure = _transitive_dependencies(region)
    if any(item not in original for item in fixed):
        raise ValueError(f"region {region.region_id} has an unknown fixed declaration")

    # Kahn draws keep macro_rules/frozen declarations in their original slots.
    for _ in range(max(16, len(original) * 4)):
        remaining = set(original)
        order: list[str] = []
        for position in range(len(original)):
            fixed_here = original[position] if original[position] in fixed else None
            available = [
                item
                for item in original
                if item in remaining and not (closure[item] & remaining) and item not in fixed
            ]
            if fixed_here is not None:
                if closure[fixed_here] & remaining:
                    order = []
                    break
                selected = fixed_here
            else:
                # A non-fixed item cannot consume a slot belonging to a fixed item.
                if not available:
                    order = []
                    break
                selected = available[rng.randrange(len(available))]
            order.append(selected)
            remaining.remove(selected)
        candidate = tuple(order)
        if len(candidate) == len(original) and candidate != original:
            return candidate

    # Every alternate linear extension differs by at least one adjacent swap of
    # incomparable nodes. This fallback makes "no second legal order" exact.
    swappable = [
        index
        for index in range(len(original) - 1)
        if original[index] not in fixed
        and original[index + 1] not in fixed
        and original[index] not in closure[original[index + 1]]
        and original[index + 1] not in closure[original[index]]
    ]
    if not swappable:
        return None
    index = swappable[rng.randrange(len(swappable))]
    result = list(original)
    result[index], result[index + 1] = result[index + 1], result[index]
    return tuple(result)


def _line_bounds(content: bytes, span: SourceSpan) -> tuple[int, int]:
    starts = [0]
    starts.extend(index + 1 for index, byte in enumerate(content) if byte == 10)
    if span.first_line - 1 >= len(starts):
        raise ValueError(f"span starts beyond {span.file}")
    start = starts[span.first_line - 1]
    end = starts[span.last_line] if span.last_line < len(starts) else len(content)
    return start, end


def _apply_region(
    content: bytes,
    region: ParserRegion,
    order: tuple[str, ...],
) -> bytes:
    spans = region.declaration_spans
    if set(spans) != set(region.declarations):
        raise ValueError(f"region {region.region_id} lacks exact declaration spans")
    bounds = {name: _line_bounds(content, spans[name]) for name in region.declarations}
    originals = sorted(region.declarations, key=lambda name: bounds[name][0])
    if tuple(originals) != region.declarations:
        raise ValueError(f"region {region.region_id} declarations are not in source order")
    for left, right in pairwise(originals):
        if bounds[left][1] > bounds[right][0]:
            raise ValueError(f"region {region.region_id} declaration spans overlap")

    # Attach whitespace/comments between declarations to the declaration before
    # them. The replacement boundaries never escape the declarative region.
    blocks: dict[str, bytes] = {}
    for index, name in enumerate(originals):
        start = bounds[name][0]
        end = bounds[originals[index + 1]][0] if index + 1 < len(originals) else bounds[name][1]
        blocks[name] = content[start:end]
    replacement_start = bounds[originals[0]][0]
    replacement_end = bounds[originals[-1]][1]
    replacement = b"".join(blocks[name] for name in order)
    return content[:replacement_start] + replacement + content[replacement_end:]


def mutate_reorder(
    solution: SourceSolution,
    regions: Regions,
    seed: int,
) -> MutatedSources | MutationNotRun:
    """Choose and apply one legal non-original declarative-region order."""

    rng = random.Random(seed)
    candidates: list[tuple[ParserRegion, tuple[str, ...]]] = []
    for region in regions.regions(solution.tool, solution.files):
        if len(region.declarations) < 2 or not region.declaration_spans:
            continue
        second = _second_order(region, rng)
        if second is not None:
            candidates.append((region, second))
    if not candidates:
        return MutationNotRun("no second legal order")

    region, order = candidates[rng.randrange(len(candidates))]
    path = region.span.file
    if path not in solution.files:
        raise ValueError(f"region {region.region_id} lies outside the Solution_Version")
    mutated = dict(solution.files)
    mutated[path] = _apply_region(mutated[path], region, order)
    return MutatedSources(
        mutated,
        SourceMutationKind.DECLARATION_REORDERING,
        seed,
        permutation={region.region_id: order},
    )
