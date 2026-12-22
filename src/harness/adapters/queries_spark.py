"""Collect replayable per-prover queries saved by GNATprove."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from harness.adapters.base import QueryFile
from harness.adapters.queries_verus import CompressedQuery, compress_query


@dataclass(frozen=True, slots=True)
class SparkQueryDescriptor:
    """Configured mapping from a saved path to one goal/prover invocation."""

    path_pattern: str
    proof_goal: str
    solver: str
    command: tuple[str, ...]
    limits: dict[str, int]
    query_format: str = "smtlib"


def collect_saved_queries(
    files: dict[str, bytes],
    descriptors: tuple[SparkQueryDescriptor, ...],
) -> tuple[CompressedQuery, ...]:
    """Collect files using the pinned-version path mapping from confirmation B.

    Ambiguous and missing mappings fail closed. The confirmation experiment,
    rather than filename heuristics in this module, owns the version-sensitive
    path-to-goal/prover relationship.
    """

    collected: list[CompressedQuery] = []
    matched_paths: set[str] = set()
    for descriptor in descriptors:
        matches = sorted(
            path
            for path in files
            if path not in matched_paths and fnmatchcase(path, descriptor.path_pattern)
        )
        if len(matches) != 1:
            raise ValueError(
                f"saved query pattern {descriptor.path_pattern!r} matched {len(matches)} files"
            )
        path = matches[0]
        matched_paths.add(path)
        query = QueryFile(
            f"{descriptor.proof_goal}:{descriptor.solver}",
            descriptor.solver,
            files[path],
            descriptor.query_format,
            descriptor.command,
            descriptor.limits,
        )
        collected.append(compress_query(query))
    return tuple(collected)
