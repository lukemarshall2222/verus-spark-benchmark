"""Structural interfaces and value objects for parser helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from harness.spec.elements import SourceSpan, SpecElement


@dataclass(slots=True)
class ParseError(Exception):
    """A source-local parser failure safe to report during acceptance."""

    file: str
    message: str
    element: str | None = None

    def __str__(self) -> str:
        subject = f" [{self.element}]" if self.element is not None else ""
        return f"{self.file}{subject}: {self.message}"


@dataclass(frozen=True, slots=True)
class ParserUnit:
    """One parser-reported executable unit."""

    qualified_name: str
    kind: str
    span: SourceSpan
    compilation_unit: str
    inside_verus: bool | None = None


@dataclass(frozen=True, slots=True)
class ParserConstruct:
    """One source construct used by line classification and scanning."""

    kind: str
    span: SourceSpan
    enclosing_unit: str
    markers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParserBinding:
    """A declaration or reference and its stable declaration identity.

    Mutation helpers require the one-based first column to make a binding-aware
    edit. Older helpers may omit it; the mutation engine then accepts only an
    unambiguous identifier occurrence on that source line.
    """

    binding_id: str
    name: str
    role: str
    span: SourceSpan
    qualified_name: str
    first_column: int | None = None
    last_column: int | None = None
    protection_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ParserRegion:
    """A declarative region and its declaration dependency edges."""

    region_id: str
    span: SourceSpan
    declarations: tuple[str, ...]
    dependencies: tuple[tuple[str, str], ...]
    fixed_positions: tuple[str, ...] = ()
    declaration_spans: Mapping[str, SourceSpan] = field(default_factory=dict)


class SpecElementExtractor(Protocol):
    def extract(
        self,
        tool: str,
        files: Mapping[str, bytes],
        *,
        include_frame_conditions: bool,
    ) -> Sequence[SpecElement]: ...


class Formatter(Protocol):
    def format(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, bytes]: ...


class UnitLister(Protocol):
    def units(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserUnit]: ...


class CallGraphExtractor(Protocol):
    def call_graph(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, Sequence[str]]: ...


class TokenScanner(Protocol):
    def tokens(self, tool: str, file: str, content: bytes) -> Sequence[str]: ...


class ConstructSpans(Protocol):
    def spans(
        self, tool: str, files: Mapping[str, bytes]
    ) -> Mapping[str, Sequence[ParserConstruct]]: ...


class Resolver(Protocol):
    def resolve(self, tool: str, files: Mapping[str, bytes], name: str) -> str: ...


class RegionExtractor(Protocol):
    def regions(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserRegion]: ...
