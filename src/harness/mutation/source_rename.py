"""Scope- and binding-aware source identifier renaming."""

from __future__ import annotations

import hashlib
import random
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol

from harness.mutation.common import (
    MutatedSources,
    MutationNotRun,
    SourceMutationKind,
    SourceSolution,
)
from harness.parsers.protocols import ParserBinding

_IDENTIFIER = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*")


class BindingResolver(Protocol):
    def bindings(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserBinding]: ...


@dataclass(frozen=True, slots=True)
class _Edit:
    start: int
    end: int
    replacement: bytes


def _fold(tool: str, value: str) -> str:
    return value.casefold() if tool.casefold() == "spark" else value


def _file_bound_names(files: Mapping[str, bytes]) -> frozenset[str]:
    names: set[str] = set()
    for path in files:
        stem = PurePosixPath(path).stem
        names.add(stem)
        # GNAT's default child-unit filename uses '-' between package parts.
        names.update(part for part in stem.split("-") if part)
        names.add(stem.replace("-", "."))
    return frozenset(names)


def _line_offsets(content: bytes) -> tuple[int, ...]:
    offsets = [0]
    offsets.extend(index + 1 for index, byte in enumerate(content) if byte == 10)
    return tuple(offsets)


def _locate(content: bytes, binding: ParserBinding, *, ada: bool) -> tuple[int, int] | None:
    lines = _line_offsets(content)
    line_index = binding.span.first_line - 1
    if line_index >= len(lines):
        return None
    line_start = lines[line_index]
    line_end = content.find(b"\n", line_start)
    if line_end < 0:
        line_end = len(content)
    expected = binding.name.encode("utf-8")
    if binding.first_column is not None:
        start = line_start + binding.first_column - 1
        end = start + len(expected)
        observed = content[start:end]
        if (observed.lower() if ada else observed) == (expected.lower() if ada else expected):
            return start, end
        return None
    matches = []
    for match in _IDENTIFIER.finditer(content, line_start, line_end):
        observed = match.group()
        if (observed.lower() if ada else observed) == (expected.lower() if ada else expected):
            matches.append((match.start(), match.end()))
    return matches[0] if len(matches) == 1 else None


def _fresh_name(tool: str, binding_id: str, seed: int, visible: set[str]) -> str:
    prefix = "Mutant" if tool.casefold() == "spark" else "mutant"
    digest = hashlib.sha256(f"{binding_id}\0{seed}".encode()).digest()
    salt = int.from_bytes(digest[:4], "big")
    index = 0
    while True:
        candidate = f"{prefix}_{salt:08x}_{index}"
        if _fold(tool, candidate) not in visible:
            return candidate
        index += 1


def _qualified_tail(value: str) -> str:
    return re.split(r"[.:]", value)[-1]


def _renamable_groups(
    solution: SourceSolution,
    bindings: Sequence[ParserBinding],
) -> tuple[tuple[str, tuple[ParserBinding, ...]], ...]:
    groups: dict[str, list[ParserBinding]] = defaultdict(list)
    for binding in bindings:
        groups[binding.binding_id].append(binding)
    tool = solution.tool.casefold()
    immutable = {_fold(tool, value) for value in solution.immutable_names}
    file_bound = {
        _fold(tool, value)
        for value in (_file_bound_names(solution.files) | solution.file_bound_names)
    }
    result: list[tuple[str, tuple[ParserBinding, ...]]] = []
    for binding_id, occurrences in sorted(groups.items()):
        declarations = [item for item in occurrences if item.role == "declaration"]
        if len(declarations) != 1 or binding_id in solution.protected_binding_ids:
            continue
        declaration = declarations[0]
        if declaration.span.file not in solution.files or declaration.protection_reason is not None:
            continue
        folded_name = _fold(tool, declaration.name)
        folded_tail = _fold(tool, _qualified_tail(declaration.qualified_name))
        if folded_name in immutable or folded_name in file_bound or folded_tail in file_bound:
            continue
        # A local declaration is safe only when every resolver-reported occurrence
        # can be edited inside the Solution_Version boundary.
        if any(item.span.file not in solution.files for item in occurrences):
            continue
        if any(
            _locate(
                solution.files[item.span.file],
                item,
                ada=tool == "spark",
            )
            is None
            for item in occurrences
        ):
            continue
        result.append((binding_id, tuple(occurrences)))
    return tuple(result)


def mutate_rename(
    solution: SourceSolution,
    resolver: BindingResolver,
    seed: int,
) -> MutatedSources | MutationNotRun:
    """Rename one seeded local binding and all of its resolved occurrences."""

    bindings = tuple(resolver.bindings(solution.tool, solution.files))
    groups = _renamable_groups(solution, bindings)
    if not groups:
        return MutationNotRun("no renamable declaration")

    rng = random.Random(seed)
    binding_id, occurrences = groups[rng.randrange(len(groups))]
    visible = {_fold(solution.tool, item.name) for item in bindings}
    visible.update(_fold(solution.tool, item) for item in solution.immutable_names)
    declaration = next(item for item in occurrences if item.role == "declaration")
    replacement = _fresh_name(solution.tool, binding_id, seed, visible)

    edits: dict[str, list[_Edit]] = defaultdict(list)
    for occurrence in occurrences:
        content = solution.files[occurrence.span.file]
        located = _locate(content, occurrence, ada=solution.tool.casefold() == "spark")
        if located is None:  # Defensive: candidates were pre-validated above.
            return MutationNotRun("no renamable declaration")
        edits[occurrence.span.file].append(_Edit(*located, replacement.encode("utf-8")))

    mutated = dict(solution.files)
    for path, file_edits in edits.items():
        content = mutated[path]
        previous = len(content) + 1
        for edit in sorted(file_edits, key=lambda item: item.start, reverse=True):
            if edit.end > previous:
                raise ValueError(f"overlapping resolver spans in {path}")
            content = content[: edit.start] + edit.replacement + content[edit.end :]
            previous = edit.start
        mutated[path] = content
    return MutatedSources(
        mutated,
        SourceMutationKind.IDENTIFIER_RENAMING,
        seed,
        rename_map={declaration.name: replacement},
    )


def inverse_rename(
    mutant: MutatedSources, resolver: BindingResolver, tool: str
) -> Mapping[str, bytes]:
    """Apply a recorded inverse map through the mutant's resolved bindings."""

    if len(mutant.rename_map) != 1:
        raise ValueError("identifier mutant must hold exactly one rename pair")
    original, renamed = next(iter(mutant.rename_map.items()))
    solution = SourceSolution(tool, mutant.files)
    bindings = tuple(resolver.bindings(tool, mutant.files))
    matching = tuple(item for item in bindings if item.name == renamed)
    if not matching:
        raise ValueError("mutant resolver did not report the renamed binding")
    edits: dict[str, list[_Edit]] = defaultdict(list)
    for occurrence in matching:
        located = _locate(
            mutant.files[occurrence.span.file], occurrence, ada=tool.casefold() == "spark"
        )
        if located is None:
            raise ValueError("mutant resolver span cannot be located")
        edits[occurrence.span.file].append(_Edit(*located, original.encode()))
    restored = dict(solution.files)
    for path, values in edits.items():
        content = restored[path]
        for edit in sorted(values, key=lambda item: item.start, reverse=True):
            content = content[: edit.start] + edit.replacement + content[edit.end :]
        restored[path] = content
    return restored
