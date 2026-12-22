"""Track 4 KLOC calculation over formatted Starting_Code."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal


def _code_lines(tool: str, content: bytes) -> int:
    count = 0
    in_block_comment = False
    for raw in content.decode("utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if tool == "spark":
            if line.startswith("--"):
                continue
        else:
            while True:
                if in_block_comment:
                    end = line.find("*/")
                    if end < 0:
                        line = ""
                        break
                    line = line[end + 2 :].strip()
                    in_block_comment = False
                if line.startswith("/*"):
                    in_block_comment = True
                    line = line[2:].strip()
                    continue
                break
            if not line or line.startswith("//"):
                continue
        count += 1
    return count


def kloc(tool: str, formatted_files: Mapping[str, bytes]) -> Decimal:
    """Return nonblank, non-comment lines divided by one thousand."""

    return Decimal(
        sum(_code_lines(tool, content) for content in formatted_files.values())
    ) / Decimal(1000)
