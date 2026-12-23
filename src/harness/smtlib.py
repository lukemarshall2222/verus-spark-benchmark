"""Dependency-free splitting of incremental SMT-LIB logs."""

from __future__ import annotations


def commands(script: bytes) -> tuple[bytes, ...]:
    """Split an SMT-LIB script into top-level commands."""

    result: list[bytes] = []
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
                result.append(script[start : index + 1])
                start = None
        index += 1
    if in_string or in_quoted_symbol or depth != 0:
        raise ValueError("SMT-LIB log ends inside a command")
    return tuple(result)


def _head(command: bytes) -> tuple[str, tuple[str, ...]]:
    text = command.decode("utf-8", errors="strict").strip()
    body = text[1:-1].strip()
    if not body:
        return "", ()
    parts = body.split()
    return parts[0].casefold(), tuple(parts[1:])


def _count(arguments: tuple[str, ...], command: str) -> int:
    if not arguments:
        return 1
    try:
        count = int(arguments[0])
    except ValueError as error:
        raise ValueError(f"{command} count must be an integer") from error
    if count < 0:
        raise ValueError(f"{command} count must be non-negative")
    return count


def split_incremental_script(script: bytes) -> tuple[bytes, ...]:
    """Produce one standalone script for each active check-sat command."""

    base: list[bytes] = []
    frames: list[list[bytes]] = []
    queries: list[bytes] = []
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
    for command in commands(script):
        head, arguments = _head(command)
        if head == "push":
            for _ in range(_count(arguments, "push")):
                frames.append([])
            continue
        if head == "pop":
            count = _count(arguments, "pop")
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
            queries.append(b"\n".join([*active, command, b"(exit)"]) + b"\n")
            continue
        if head in ignored_after_check:
            continue
        target = frames[-1] if frames else base
        target.append(command)
    return tuple(queries)
