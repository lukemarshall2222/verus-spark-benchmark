"""Capture standalone SMT-LIB queries from incremental Verus logs."""

from __future__ import annotations

from dataclasses import dataclass

import zstandard

from harness.adapters.base import QueryFile
from harness.hashing import sha256_hex


@dataclass(frozen=True, slots=True)
class CompressedQuery:
    """A query plus its content identity and zstd storage representation."""

    query: QueryFile
    content_hash: str
    compressed: bytes


def _commands(script: bytes) -> tuple[bytes, ...]:
    """Split an SMT-LIB script into top-level commands.

    The scanner understands comments, strings, quoted symbols, and doubled
    quotes inside SMT-LIB strings. It deliberately rejects malformed logs
    rather than producing a query with silently changed semantics.
    """

    commands: list[bytes] = []
    start: int | None = None
    depth = 0
    in_string = False
    in_quoted_symbol = False
    in_comment = False
    index = 0
    while index < len(script):
        byte = script[index]
        if in_comment:
            if byte in (10, 13):
                in_comment = False
            index += 1
            continue
        if in_string:
            if byte == 34:
                if index + 1 < len(script) and script[index + 1] == 34:
                    index += 2
                    continue
                in_string = False
            index += 1
            continue
        if in_quoted_symbol:
            if byte == 92 and index + 1 < len(script):
                index += 2
                continue
            if byte == 124:
                in_quoted_symbol = False
            index += 1
            continue
        if byte == 59:
            in_comment = True
            index += 1
            continue
        if byte == 34:
            in_string = True
            index += 1
            continue
        if byte == 124:
            in_quoted_symbol = True
            index += 1
            continue
        if byte == 40:
            if depth == 0:
                start = index
            depth += 1
        elif byte == 41:
            if depth == 0:
                raise ValueError("SMT-LIB log has an unmatched closing parenthesis")
            depth -= 1
            if depth == 0:
                if start is None:
                    raise ValueError("SMT-LIB command has no start")
                commands.append(script[start : index + 1])
                start = None
        index += 1
    if in_string or in_quoted_symbol or depth != 0:
        raise ValueError("SMT-LIB log ends inside a command")
    return tuple(commands)


def _head(command: bytes) -> tuple[str, tuple[str, ...]]:
    text = command.decode("utf-8", errors="strict").strip()
    body = text[1:-1].strip()
    if not body:
        return "", ()
    parts = body.split()
    return parts[0].casefold(), tuple(parts[1:])


def _count_argument(arguments: tuple[str, ...], command: str) -> int:
    if not arguments:
        return 1
    try:
        count = int(arguments[0])
    except ValueError as error:
        raise ValueError(f"{command} count must be an integer") from error
    if count < 0:
        raise ValueError(f"{command} count must be non-negative")
    return count


def split_incremental_log(
    script: bytes,
    *,
    function: str = "unknown",
    solver: str = "z3",
) -> tuple[QueryFile, ...]:
    """Produce one standalone query for every active ``check-sat``.

    Commands inside popped frames are excluded. Earlier ``check-sat`` and
    response commands are excluded, while declarations, options, assertions,
    and commands in every currently active frame are retained.
    """

    base: list[bytes] = []
    frames: list[list[bytes]] = []
    queries: list[QueryFile] = []
    ignored_after_check = {
        "get-model",
        "get-proof",
        "get-unsat-core",
        "get-unsat-assumptions",
        "get-value",
        "get-assignment",
        "get-info",
        "get-option",
        "echo",
        "exit",
    }
    for command in _commands(script):
        head, arguments = _head(command)
        if head == "push":
            for _ in range(_count_argument(arguments, "push")):
                frames.append([])
            continue
        if head == "pop":
            count = _count_argument(arguments, "pop")
            if count > len(frames):
                raise ValueError("SMT-LIB log pops beyond the active stack")
            if count:
                del frames[-count:]
            continue
        if head == "reset":
            base.clear()
            frames.clear()
            continue
        if head == "reset-assertions":
            base = [item for item in base if _head(item)[0] != "assert"]
            frames = [[item for item in frame if _head(item)[0] != "assert"] for frame in frames]
            continue
        if head in {"check-sat", "check-sat-assuming"}:
            active = [*base]
            for frame in frames:
                active.extend(frame)
            content = b"\n".join([*active, command, b"(exit)"]) + b"\n"
            index = len(queries) + 1
            queries.append(QueryFile(f"{function}#{index}", solver, content))
            continue
        if head in ignored_after_check:
            continue
        target = frames[-1] if frames else base
        target.append(command)
    return tuple(queries)


def compress_query(query: QueryFile) -> CompressedQuery:
    """Return deterministic zstd storage bytes, hashing uncompressed content."""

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
