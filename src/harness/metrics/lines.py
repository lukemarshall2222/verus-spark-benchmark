"""Formatted-source line classification with protocol precedence."""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from harness.canonical import NOT_AVAILABLE
from harness.metrics.markers import MarkerKind, Markers
from harness.spec.elements import SourceSpan


class LineCategory(StrEnum):
    """The five mutually exclusive source-line categories."""

    TRUSTED_ESCAPE_HATCH = "trusted_escape_hatch"
    PROOF_ANNOTATION = "proof_annotation"
    SPECIFICATION = "specification"
    FLOW_CONTRACT = "flow_contract"
    EXECUTABLE = "executable"


LINE_PRECEDENCE = tuple(LineCategory)


@dataclass(frozen=True, slots=True)
class SourceToken:
    """One parser token and the construct kind that directly contains it."""

    file: str
    line: int
    text: str
    construct_kind: str = "executable"

    def __post_init__(self) -> None:
        if self.line < 1:
            raise ValueError("token line must be positive")


@dataclass(frozen=True, slots=True)
class ConstructSpan:
    """A parser-reported construct span in formatted source."""

    file: str
    first_line: int
    last_line: int
    kind: str
    tokens: tuple[SourceToken, ...] = ()

    def __post_init__(self) -> None:
        if self.first_line < 1 or self.last_line < self.first_line:
            raise ValueError("construct span lines must be positive and ordered")


@dataclass(frozen=True, slots=True)
class LineClassificationRules:
    """Versioned mapping from parser construct kinds to line categories."""

    version: str
    category_by_construct: Mapping[str, LineCategory | str]
    precedence: tuple[LineCategory, ...] = LINE_PRECEDENCE
    counted_files: frozenset[str] | None = None
    excluded_files: frozenset[str] = frozenset()
    comment_kinds: frozenset[str] = frozenset({"comment"})
    in_source_limit_kinds: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class LineCounts:
    """Available line, token, and formatted-added-line counts."""

    total: int
    by_category: Mapping[LineCategory, int]
    tokens_by_category: Mapping[LineCategory, int]
    added_by_category: Mapping[LineCategory, int]
    rules_version: str
    assignments: Mapping[tuple[str, int], LineCategory] = field(default_factory=dict)
    markers: Markers = field(default_factory=Markers)


@dataclass(frozen=True, slots=True)
class LineCountsNotAvailable:
    """Unavailable line metrics with all offending source locations."""

    value: str
    rules_version: str | None
    unclassified_lines: tuple[tuple[str, int], ...]
    markers: Markers


LineCountsResult = LineCounts | LineCountsNotAvailable


def _text(value: str | bytes) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _rules(
    value: LineClassificationRules | Mapping[str, object] | None,
) -> LineClassificationRules | None:
    if value is None:
        return None
    if isinstance(value, LineClassificationRules):
        return value
    version = str(value.get("version", "unknown"))
    raw_map = value.get("category_by_construct")
    if not isinstance(raw_map, Mapping):
        return None
    category_map = {str(kind): str(category) for kind, category in raw_map.items()}
    raw_precedence = value.get("precedence", tuple(category.value for category in LINE_PRECEDENCE))
    if not isinstance(raw_precedence, Sequence) or isinstance(raw_precedence, (str, bytes)):
        return None
    try:
        precedence = tuple(LineCategory(str(category)) for category in raw_precedence)
    except ValueError:
        return None
    if set(precedence) != set(LineCategory):
        return None
    counted = value.get("counted_files")
    excluded = value.get("excluded_files", ())
    comment_kinds = value.get("comment_kinds", ("comment",))
    limits = value.get("in_source_limit_kinds", ())
    return LineClassificationRules(
        version=version,
        category_by_construct=category_map,
        precedence=precedence,
        counted_files=(
            frozenset(str(path) for path in counted)
            if isinstance(counted, Sequence) and not isinstance(counted, (str, bytes))
            else None
        ),
        excluded_files=(
            frozenset(str(path) for path in excluded)
            if isinstance(excluded, Sequence) and not isinstance(excluded, (str, bytes))
            else frozenset()
        ),
        comment_kinds=(
            frozenset(str(kind) for kind in comment_kinds)
            if isinstance(comment_kinds, Sequence) and not isinstance(comment_kinds, (str, bytes))
            else frozenset({"comment"})
        ),
        in_source_limit_kinds=(
            frozenset(str(kind) for kind in limits)
            if isinstance(limits, Sequence) and not isinstance(limits, (str, bytes))
            else frozenset()
        ),
    )


def _comment_only(line: str) -> bool:
    """Recognize formatter-produced standalone comments in Ada and Rust."""

    stripped = line.strip()
    return (
        not stripped
        or stripped.startswith("--")
        or stripped.startswith("//")
        or stripped.startswith("/*")
        or stripped.startswith("*")
        or stripped.startswith("*/")
    )


def _category(value: LineCategory | str) -> LineCategory | None:
    try:
        return LineCategory(value)
    except ValueError:
        return None


def _added_line_numbers(before: str, after: str) -> frozenset[int]:
    """Return one-based destination lines introduced by a formatted diff."""

    matcher = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False)
    added: set[int] = set()
    for tag, _old_start, _old_end, new_start, new_end in matcher.get_opcodes():
        if tag in {"insert", "replace"}:
            added.update(range(new_start + 1, new_end + 1))
    return frozenset(added)


def _lexical_token_count(line: str) -> int:
    """Fallback count used only when parser tokens were not supplied."""

    return len(re.findall(r"[A-Za-z_][A-Za-z_0-9]*|\d+|[^\s\w]", line))


def classify_lines(
    formatted_files: Mapping[str, str | bytes],
    construct_spans: Iterable[ConstructSpan],
    escape_spans: Iterable[SourceSpan],
    rules: LineClassificationRules | Mapping[str, object] | None,
    *,
    starting_files: Mapping[str, str | bytes] | None = None,
) -> LineCountsResult:
    """Classify already-formatted counted files, assigning every line once.

    Parser-reported constructs determine categories. Escape spans override every
    construct, while In_Source_Limits are forced to proof annotation. The
    optional ``starting_files`` must also already be formatted.
    """

    parsed_rules = _rules(rules)
    if parsed_rules is None:
        markers = Markers().add(MarkerKind.LINE_COUNT, "missing line classification rules")
        return LineCountsNotAvailable(NOT_AVAILABLE, None, (), markers)

    spans = tuple(construct_spans)
    escape = tuple(escape_spans)
    files = {
        path: _text(content)
        for path, content in formatted_files.items()
        if path not in parsed_rules.excluded_files
        and (parsed_rules.counted_files is None or path in parsed_rules.counted_files)
    }
    span_categories: dict[tuple[str, int], set[LineCategory]] = {}
    comment_lines: set[tuple[str, int]] = set()
    parser_tokens: dict[tuple[str, int], list[SourceToken]] = {}

    for span in spans:
        if span.file not in files:
            continue
        if span.kind in parsed_rules.comment_kinds:
            comment_lines.update(
                (span.file, line) for line in range(span.first_line, span.last_line + 1)
            )
            continue
        category = (
            LineCategory.PROOF_ANNOTATION
            if span.kind in parsed_rules.in_source_limit_kinds
            else _category(parsed_rules.category_by_construct.get(span.kind, ""))
        )
        if category is not None:
            for line in range(span.first_line, span.last_line + 1):
                span_categories.setdefault((span.file, line), set()).add(category)
        for token in span.tokens:
            parser_tokens.setdefault((token.file, token.line), []).append(token)

    assignments: dict[tuple[str, int], LineCategory] = {}
    unclassified: list[tuple[str, int]] = []
    by_category = {category: 0 for category in LineCategory}
    tokens_by_category = {category: 0 for category in LineCategory}
    added_by_category = {category: 0 for category in LineCategory}
    starting = starting_files or {}
    added_lines = {
        path: (
            _added_line_numbers(_text(starting[path]), content) if path in starting else frozenset()
        )
        for path, content in files.items()
    }

    def in_escape(path: str, line: int) -> bool:
        return any(
            span.file == path and span.first_line <= line <= span.last_line for span in escape
        )

    for path in sorted(files):
        for line_number, line_text in enumerate(files[path].splitlines(), start=1):
            key = (path, line_number)
            if _comment_only(line_text) or key in comment_lines:
                continue
            categories = set(span_categories.get(key, ()))
            if in_escape(path, line_number):
                category = LineCategory.TRUSTED_ESCAPE_HATCH
            else:
                category = next(
                    (candidate for candidate in parsed_rules.precedence if candidate in categories),
                    None,
                )
            if category is None:
                unclassified.append(key)
                continue
            assignments[key] = category
            by_category[category] += 1
            if line_number in added_lines[path]:
                added_by_category[category] += 1

            tokens = parser_tokens.get(key)
            if tokens:
                for token in tokens:
                    token_category = (
                        LineCategory.TRUSTED_ESCAPE_HATCH
                        if in_escape(path, token.line)
                        else _category(
                            parsed_rules.category_by_construct.get(token.construct_kind, "")
                        )
                    )
                    tokens_by_category[token_category or category] += 1
            else:
                tokens_by_category[category] += _lexical_token_count(line_text)

    if unclassified:
        details = tuple(f"{path}:{line}" for path, line in unclassified)
        markers = Markers().add(MarkerKind.LINE_COUNT, *details)
        return LineCountsNotAvailable(
            NOT_AVAILABLE, parsed_rules.version, tuple(unclassified), markers
        )

    total = len(assignments)
    if sum(by_category.values()) != total:  # pragma: no cover - construction invariant
        raise AssertionError("line category counts do not sum to total")
    return LineCounts(
        total,
        by_category,
        tokens_by_category,
        added_by_category,
        parsed_rules.version,
        assignments,
    )
