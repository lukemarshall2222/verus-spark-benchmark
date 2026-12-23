"""Formatter repeatability gate used when a Task reaches Corpus_Freeze."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from harness.parsers.protocols import Formatter


@dataclass(frozen=True, slots=True)
class FormatterFreezeFailure:
    tool: str
    file: str
    reason: str


@dataclass(frozen=True, slots=True)
class FormatterFreezeResult:
    checked_files: int
    failures: tuple[FormatterFreezeFailure, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


def formatter_freeze_check(
    files_by_tool: Mapping[str, Mapping[str, bytes]],
    formatters: Mapping[str, Formatter],
) -> FormatterFreezeResult:
    """Require repeated and second-pass formatter output to be byte-identical.

    The caller supplies every accepted Translation and every applicable fixture.
    Formatters operate through their pipe interface, so this check never edits the
    repository. A missing output or any nondeterministic/idempotence failure is
    reported per file and blocks Corpus_Freeze.
    """

    failures: list[FormatterFreezeFailure] = []
    checked = 0
    for tool, files in sorted(files_by_tool.items()):
        formatter = formatters.get(tool)
        if formatter is None:
            failures.extend(
                FormatterFreezeFailure(tool, path, "formatter is unavailable")
                for path in sorted(files)
            )
            checked += len(files)
            continue
        for path, content in sorted(files.items()):
            checked += 1
            first = formatter.format(tool, {path: content})
            repeat = formatter.format(tool, {path: content})
            first_bytes = first.get(path)
            repeat_bytes = repeat.get(path)
            if first_bytes is None or repeat_bytes is None:
                failures.append(FormatterFreezeFailure(tool, path, "formatter omitted output"))
                continue
            if first_bytes != repeat_bytes:
                failures.append(
                    FormatterFreezeFailure(tool, path, "repeat output is not byte-identical")
                )
                continue
            second = formatter.format(tool, {path: first_bytes}).get(path)
            if second is None:
                failures.append(
                    FormatterFreezeFailure(tool, path, "formatter omitted second-pass output")
                )
            elif second != first_bytes:
                failures.append(FormatterFreezeFailure(tool, path, "formatter is not idempotent"))
    return FormatterFreezeResult(checked, tuple(failures))
