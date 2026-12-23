"""Shared immutable values and deterministic encodings for mutations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class MutationFamily(StrEnum):
    SOURCE = "source"
    QUERY = "query"
    SOLVER_VERSION_CHANGE = "solver_version_change"


class SourceMutationKind(StrEnum):
    IDENTIFIER_RENAMING = "identifier_renaming"
    DECLARATION_REORDERING = "declaration_reordering"


class QueryMutationKind(StrEnum):
    SYMBOL_RENAMING = "symbol_renaming"
    ASSERTION_SHUFFLING = "assertion_shuffling"
    SOLVER_SEED_CHANGE = "solver_seed_change"
    DEFAULT_SEED_RERUN = "default_seed_rerun"


@dataclass(frozen=True, slots=True)
class MutationNotRun:
    """A configured mutation that could not produce a run.

    This is deliberately a value, rather than an exception: callers must append
    a MutationNotRunRecord and must not count it as a discarded Mutated_Run.
    """

    reason: str


@dataclass(frozen=True, slots=True)
class SourceSolution:
    """Mutable solution files plus names the mutation boundary must preserve."""

    tool: str
    files: Mapping[str, bytes]
    immutable_names: frozenset[str] = field(default_factory=frozenset)
    protected_binding_ids: frozenset[str] = field(default_factory=frozenset)
    file_bound_names: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.tool.casefold() not in {"spark", "verus"}:
            raise ValueError("source mutation tool must be spark or verus")
        if not self.files:
            raise ValueError("source mutation needs at least one source file")


@dataclass(frozen=True, slots=True)
class MutatedSources:
    files: Mapping[str, bytes]
    kind: SourceMutationKind
    seed: int
    rename_map: Mapping[str, str] = field(default_factory=dict)
    permutation: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


_MAGIC = b"HARNESS-MUTATED-SOURCES\x00\x01"


def encode_files(files: Mapping[str, bytes]) -> bytes:
    """Encode named source bytes deterministically for one archive artifact."""

    output = bytearray(_MAGIC)
    output.extend(len(files).to_bytes(8, "big"))
    for path, content in sorted(files.items()):
        path_bytes = path.encode("utf-8")
        output.extend(len(path_bytes).to_bytes(8, "big"))
        output.extend(path_bytes)
        output.extend(len(content).to_bytes(8, "big"))
        output.extend(content)
    return bytes(output)


def decode_files(data: bytes) -> dict[str, bytes]:
    """Decode :func:`encode_files`, rejecting truncation and duplicate paths."""

    if not data.startswith(_MAGIC):
        raise ValueError("invalid mutated-source artifact header")
    position = len(_MAGIC)

    def take(size: int) -> bytes:
        nonlocal position
        end = position + size
        if end > len(data):
            raise ValueError("truncated mutated-source artifact")
        value = data[position:end]
        position = end
        return value

    count = int.from_bytes(take(8), "big")
    result: dict[str, bytes] = {}
    for _ in range(count):
        path_size = int.from_bytes(take(8), "big")
        try:
            path = take(path_size).decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("invalid UTF-8 source path") from error
        content_size = int.from_bytes(take(8), "big")
        if path in result:
            raise ValueError(f"duplicate mutated-source path {path!r}")
        result[path] = take(content_size)
    if position != len(data):
        raise ValueError("trailing bytes in mutated-source artifact")
    return result
