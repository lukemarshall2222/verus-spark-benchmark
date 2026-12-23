"""Capture standalone SMT-LIB queries from incremental Verus logs."""

from __future__ import annotations

from dataclasses import dataclass

from harness.adapters.base import QueryFile
from harness.hashing import sha256_hex
from harness.smtlib import split_incremental_script


@dataclass(frozen=True, slots=True)
class CompressedQuery:
    """A query plus its content identity and zstd storage representation."""

    query: QueryFile
    content_hash: str
    compressed: bytes


def split_incremental_log(
    script: bytes,
    *,
    function: str = "unknown",
    solver: str = "z3",
) -> tuple[QueryFile, ...]:
    """Produce one keyed standalone query for every active ``check-sat``."""

    return tuple(
        QueryFile(f"{function}#{index}", solver, content)
        for index, content in enumerate(split_incremental_script(script), start=1)
    )


def compress_query(query: QueryFile) -> CompressedQuery:
    """Return deterministic zstd storage bytes, hashing uncompressed content."""

    import zstandard

    return CompressedQuery(
        query,
        sha256_hex(query.content),
        zstandard.ZstdCompressor(level=3).compress(query.content),
    )


def capture_verus_queries(logs: dict[str, bytes]) -> tuple[CompressedQuery, ...]:
    """Split and compress each function-keyed Verus SMT log."""

    captured: list[CompressedQuery] = []
    for name, content in sorted(logs.items()):
        function = name.removesuffix(".smt2")
        captured.extend(
            compress_query(query) for query in split_incremental_log(content, function=function)
        )
    return tuple(captured)
