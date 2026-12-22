"""Pinned-image formatter adapters that operate only through pipes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol


class FormatterExec(Protocol):
    def __call__(self, image: str, argv: Sequence[str], stdin: bytes) -> bytes: ...


class _PipeFormatter:
    tool: str

    def __init__(
        self,
        image: str,
        executor: FormatterExec,
        command: Sequence[str],
    ) -> None:
        if not image:
            raise ValueError("formatter image must be non-empty")
        if not command:
            raise ValueError("formatter command must be non-empty")
        self.image = image
        self.executor = executor
        self.command = tuple(command)

    def format(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, bytes]:
        if tool.casefold() != self.tool:
            raise ValueError(f"{type(self).__name__} supports only {self.tool}, not {tool}")
        return {
            path: self.executor(self.image, (*self.command, path), content)
            for path, content in sorted(files.items())
        }


class GnatFormatter(_PipeFormatter):
    """Run configured ``gnatformat --pipe`` or ``gnatpp`` in the SPARK image."""

    tool = "spark"

    def __init__(
        self,
        image: str,
        executor: FormatterExec,
        *,
        formatter: str = "gnatformat",
        command: Sequence[str] | None = None,
    ) -> None:
        if formatter not in {"gnatformat", "gnatpp"}:
            raise ValueError(f"unsupported Ada formatter {formatter!r}")
        selected = tuple(
            command or ((formatter, "--pipe") if formatter == "gnatformat" else (formatter, "-"))
        )
        super().__init__(image, executor, selected)


class VerusFormatter(_PipeFormatter):
    """Run verusfmt in pipe mode in the pinned Verus image."""

    tool = "verus"

    def __init__(
        self,
        image: str,
        executor: FormatterExec,
        *,
        command: Sequence[str] = ("verusfmt", "--stdin"),
    ) -> None:
        super().__init__(image, executor, command)
