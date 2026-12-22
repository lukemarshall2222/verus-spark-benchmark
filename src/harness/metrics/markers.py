"""Incompleteness markers recorded with immutable run metrics."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum


class MarkerKind(StrEnum):
    """The six incompleteness markers defined by the experiment protocol."""

    OUTCOME = "outcome-incomplete"
    TIMING = "timing-incomplete"
    LINE_COUNT = "line-count-incomplete"
    ESCAPE_HATCH = "escape-hatch-incomplete"
    ENVIRONMENT = "environment-incomplete"
    ARTIFACT = "artifact-incomplete"


@dataclass(frozen=True, slots=True)
class Markers:
    """Details attached to each incompleteness marker.

    An empty tuple means that the marker is absent. Artifact details are the
    missing artifact kinds; the other tuples name missing, changed, or
    unrecognized values.
    """

    outcome: tuple[str, ...] = ()
    timing: tuple[str, ...] = ()
    line_count: tuple[str, ...] = ()
    escape_hatch: tuple[str, ...] = ()
    environment: tuple[str, ...] = ()
    artifact: tuple[str, ...] = ()

    def has(self, kind: MarkerKind) -> bool:
        """Return whether *kind* is present."""

        return bool(self.details(kind))

    def details(self, kind: MarkerKind) -> tuple[str, ...]:
        """Return the details for *kind*."""

        field_name = kind.value.removesuffix("-incomplete").replace("-", "_")
        value = getattr(self, field_name)
        if not isinstance(value, tuple):  # pragma: no cover - dataclass invariant
            raise TypeError(f"invalid marker details for {kind.value}")
        return value

    def add(self, kind: MarkerKind, *details: str) -> Markers:
        """Return a copy with *details* added once, preserving order."""

        field_name = kind.value.removesuffix("-incomplete").replace("-", "_")
        current = self.details(kind)
        merged = tuple(dict.fromkeys((*current, *details)))
        return replace(self, **{field_name: merged})

    def present(self) -> tuple[MarkerKind, ...]:
        """Return all present marker kinds in protocol order."""

        return tuple(kind for kind in MarkerKind if self.has(kind))
