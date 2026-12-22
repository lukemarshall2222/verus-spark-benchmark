"""Unified-diff parsing and pre-change to post-change line mapping."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")


def _path_from_header(value: str) -> str | None:
    path = value.split("\t", 1)[0]
    if path == "/dev/null":
        return None
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


@dataclass(frozen=True, slots=True)
class HunkLineMap:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    unchanged: tuple[tuple[int, int], ...]
    deleted: frozenset[int]
    added: frozenset[int]

    @property
    def old_end(self) -> int:
        return self.old_start + self.old_count


@dataclass(frozen=True, slots=True)
class FileLineMap:
    old_file: str
    new_file: str | None
    hunks: tuple[HunkLineMap, ...]

    def map_line(self, line: int) -> int | None:
        """Map one old line, returning ``None`` for deleted/replaced lines."""

        if self.new_file is None:
            return None
        delta = 0
        for hunk in self.hunks:
            if line < hunk.old_start:
                return line + delta
            if line < hunk.old_end or (hunk.old_count == 0 and line == hunk.old_start):
                unchanged = dict(hunk.unchanged)
                return unchanged.get(line)
            delta += hunk.new_count - hunk.old_count
        return line + delta

    def pre_changed(self, line: int) -> bool:
        return any(line in hunk.deleted for hunk in self.hunks)

    def post_added(self, line: int) -> bool:
        return any(line in hunk.added for hunk in self.hunks)


@dataclass(frozen=True, slots=True)
class LineMap:
    files: tuple[FileLineMap, ...]

    def _for_old(self, file: str) -> FileLineMap | None:
        return next((item for item in self.files if item.old_file == file), None)

    def _for_new(self, file: str) -> FileLineMap | None:
        return next((item for item in self.files if item.new_file == file), None)

    def map_file(self, file: str) -> str | None:
        mapping = self._for_old(file)
        return file if mapping is None else mapping.new_file

    def map_line(self, file: str, line: int) -> int | None:
        mapping = self._for_old(file)
        return line if mapping is None else mapping.map_line(line)

    def pre_changed(self, file: str, line: int) -> bool:
        mapping = self._for_old(file)
        return mapping.pre_changed(line) if mapping is not None else False

    def post_added(self, file: str, line: int) -> bool:
        mapping = self._for_new(file)
        return mapping.post_added(line) if mapping is not None else False


def parse_patch(unified_diff: str) -> LineMap:
    """Parse a Git-style unified diff into a total unchanged-line mapping."""

    lines = unified_diff.splitlines()
    files: list[FileLineMap] = []
    index = 0
    pending_old: str | None = None
    pending_new: str | None = None
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            if pending_old is not None and pending_new is not None:
                files.append(FileLineMap(pending_old, pending_new, ()))
            parts = line.split(" ", 3)
            if len(parts) == 4:
                pending_old = _path_from_header(parts[2])
                pending_new = _path_from_header(parts[3])
            index += 1
            continue
        if line.startswith("rename from "):
            pending_old = line.removeprefix("rename from ")
            index += 1
            continue
        if line.startswith("rename to "):
            pending_new = line.removeprefix("rename to ")
            index += 1
            continue
        if not line.startswith("--- "):
            index += 1
            continue

        old_file = _path_from_header(line[4:])
        if old_file is None:
            # New files have no pre-change goals to map.
            index += 1
            continue
        index += 1
        if index >= len(lines) or not lines[index].startswith("+++ "):
            raise ValueError(f"missing new-file header after --- {old_file}")
        new_file = _path_from_header(lines[index][4:])
        index += 1
        hunks: list[HunkLineMap] = []
        while index < len(lines):
            header = _HUNK_HEADER.match(lines[index])
            if header is None:
                if lines[index].startswith(("diff --git ", "--- ")):
                    break
                index += 1
                continue
            old_start = int(header.group(1))
            old_count = int(header.group(2) or "1")
            new_start = int(header.group(3))
            new_count = int(header.group(4) or "1")
            old_line = old_start
            new_line = new_start
            unchanged: list[tuple[int, int]] = []
            deleted: set[int] = set()
            added: set[int] = set()
            index += 1
            while index < len(lines):
                body = lines[index]
                if _HUNK_HEADER.match(body) or body.startswith(("diff --git ", "--- ")):
                    break
                if body.startswith("\\ No newline at end of file"):
                    index += 1
                    continue
                if not body:
                    raise ValueError("malformed unified-diff hunk line")
                prefix = body[0]
                if prefix == " ":
                    unchanged.append((old_line, new_line))
                    old_line += 1
                    new_line += 1
                elif prefix == "-":
                    deleted.add(old_line)
                    old_line += 1
                elif prefix == "+":
                    added.add(new_line)
                    new_line += 1
                else:
                    raise ValueError(f"malformed unified-diff hunk line: {body!r}")
                index += 1
            if old_line != old_start + old_count or new_line != new_start + new_count:
                raise ValueError("unified-diff hunk body does not match its header counts")
            hunks.append(
                HunkLineMap(
                    old_start,
                    old_count,
                    new_start,
                    new_count,
                    tuple(unchanged),
                    frozenset(deleted),
                    frozenset(added),
                )
            )
        files.append(FileLineMap(old_file, new_file, tuple(hunks)))
        pending_old = None
        pending_new = None

    # A pure rename has no ---/+++ pair or hunks.
    if pending_old is not None and pending_new is not None:
        files.append(FileLineMap(pending_old, pending_new, ()))
    return LineMap(tuple(files))
