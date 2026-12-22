"""Structural interfaces for parser and formatter helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.spec.elements import SourceSpan, SpecElement


@dataclass(frozen=True, slots=True)
class ParseError(Exception):
    """A source-local parser failure safe to report during acceptance."""

    file: str
    message: str

    def __str__(self) -> str:
        return f"{self.file}: {self.message}"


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
    def units(self, tool: str, files: Mapping[str, bytes]) -> Sequence[str]: ...


class CallGraphExtractor(Protocol):
    def call_graph(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, Sequence[str]]: ...


class TokenScanner(Protocol):
    def tokens(self, tool: str, file: str, content: bytes) -> Sequence[str]: ...


class ConstructSpans(Protocol):
    def spans(
        self, tool: str, files: Mapping[str, bytes]
    ) -> Mapping[str, Sequence[SourceSpan]]: ...


class Resolver(Protocol):
    def resolve(self, tool: str, files: Mapping[str, bytes], name: str) -> str: ...
