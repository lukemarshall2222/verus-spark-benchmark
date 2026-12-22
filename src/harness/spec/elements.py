"""Deterministic hashes for neutral and tool-language specifications."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from harness.canonical import encode
from harness.hashing import sha256_hex


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A parser-reported source range, inclusive and one-based."""

    file: str
    first_line: int
    last_line: int

    def __post_init__(self) -> None:
        if self.first_line < 1 or self.last_line < self.first_line:
            raise ValueError("source span lines must be positive and ordered")


@dataclass(frozen=True, slots=True)
class SpecElement:
    """One parser-produced specification element."""

    qualified_name: str
    kind: str
    tokens: tuple[str, ...]
    span: SourceSpan

    def __post_init__(self) -> None:
        if not self.qualified_name or not self.kind:
            raise ValueError("qualified_name and kind must be non-empty")

    @property
    def hash(self) -> str:
        return element_hash(self.tokens)


def element_hash(tokens: Sequence[str]) -> str:
    """Hash the parser's canonical token sequence without joining ambiguity."""

    if not all(isinstance(token, str) for token in tokens):
        raise TypeError("specification tokens must be strings")
    return sha256_hex(encode(list(tokens)))


def specification_hash(elements: Iterable[SpecElement]) -> str:
    """Hash sorted ``(qualified name, kind, Element_Hash)`` entries."""

    entries = sorted(
        ([element.qualified_name, element.kind, element.hash] for element in elements),
        key=lambda entry: (entry[0], entry[1], entry[2]),
    )
    return sha256_hex(encode(entries))


def neutral_spec_hash(files: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> str:
    """Hash a neutral specification's named files with unambiguous framing.

    A single file is a plain SHA-256 content hash. Multiple files additionally bind
    each file name, preserving separate-part identity while remaining order-independent.
    """

    entries = sorted(files.items() if isinstance(files, Mapping) else files)
    if not entries:
        raise ValueError("a neutral specification must contain at least one file")
    if len(entries) == 1:
        return sha256_hex(entries[0][1])
    digest = hashlib.sha256()
    for path, content in entries:
        path_bytes = path.encode("utf-8")
        digest.update(len(path_bytes).to_bytes(8, "big"))
        digest.update(path_bytes)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()
