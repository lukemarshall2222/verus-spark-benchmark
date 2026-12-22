"""Parser-token scanning for escape hatches and in-source limits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from harness.metrics.markers import MarkerKind, Markers


@dataclass(frozen=True, slots=True)
class ScannedToken:
    """One non-comment, non-literal parser token."""

    text: str
    line: int
    column: int = 1
    enclosing_unit: str = ""

    def __post_init__(self) -> None:
        if self.line < 1 or self.column < 1:
            raise ValueError("token location must be positive")


@dataclass(frozen=True, slots=True)
class ItemSpan:
    """A parser item or excluded region, inclusive and one-based."""

    file: str
    first_line: int
    last_line: int
    enclosing_unit: str
    markers: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.first_line < 1 or self.last_line < self.first_line:
            raise ValueError("item span lines must be positive and ordered")


class EscapeSpanMode(StrEnum):
    NONE = "none"
    ITEM = "item"
    REGION = "region"


@dataclass(frozen=True, slots=True)
class EscapeRule:
    """A configured escape-hatch token pattern."""

    kind: str
    patterns: tuple[tuple[str, ...], ...]
    span_mode: EscapeSpanMode = EscapeSpanMode.NONE
    coverage_only: bool = False


@dataclass(frozen=True, slots=True)
class EscapeList:
    version: str
    rules: tuple[EscapeRule, ...]


@dataclass(frozen=True, slots=True)
class EscapeOccurrence:
    kind: str
    file: str
    line: int
    enclosing_unit: str
    span_first_line: int | None = None
    span_last_line: int | None = None


@dataclass(frozen=True, slots=True)
class EscapeInventory:
    occurrences: tuple[EscapeOccurrence, ...]
    counts: Mapping[str, int]
    list_version: str | None
    markers: Markers = field(default_factory=Markers)


@dataclass(frozen=True, slots=True)
class InSourceLimitRule:
    kind: str
    patterns: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class InSourceLimit:
    kind: str
    value: int
    file: str
    line: int
    exceeds_cap: bool


@dataclass(frozen=True, slots=True)
class InSourceLimitInventory:
    occurrences: tuple[InSourceLimit, ...]
    list_version: str | None
    markers: Markers = field(default_factory=Markers)


_DEFAULT_RULES: Mapping[str, EscapeRule] = {
    "pragma Assume": EscapeRule("pragma Assume", (("pragma", "assume"),)),
    "pragma Annotate GNATprove False_Positive": EscapeRule(
        "pragma Annotate GNATprove False_Positive",
        (("pragma", "annotate", "gnatprove", "false_positive"),),
    ),
    "pragma Annotate GNATprove Intentional": EscapeRule(
        "pragma Annotate GNATprove Intentional",
        (("pragma", "annotate", "gnatprove", "intentional"),),
    ),
    "SPARK_Mode Off region": EscapeRule(
        "SPARK_Mode Off region",
        (("spark_mode", "=>", "off"), ("pragma", "spark_mode", "off")),
        EscapeSpanMode.REGION,
    ),
    "unanalyzed unit": EscapeRule("unanalyzed unit", (), coverage_only=True),
    "GNATprove Skip_Proof annotation": EscapeRule(
        "GNATprove Skip_Proof annotation", (("gnatprove", "skip_proof"),)
    ),
    "GNATprove Skip_Flow_And_Proof annotation": EscapeRule(
        "GNATprove Skip_Flow_And_Proof annotation",
        (("gnatprove", "skip_flow_and_proof"),),
    ),
    "imported subprogram with contract and no body": EscapeRule(
        "imported subprogram with contract and no body", (), EscapeSpanMode.ITEM
    ),
    "assume": EscapeRule("assume", (("assume",),)),
    "admit": EscapeRule("admit", (("admit",),)),
    "verifier external_body": EscapeRule(
        "verifier external_body", (("verifier", "external_body"),), EscapeSpanMode.ITEM
    ),
    "verifier external": EscapeRule(
        "verifier external", (("verifier", "external"),), EscapeSpanMode.ITEM
    ),
    "code outside verus!": EscapeRule("code outside verus!", (), coverage_only=True),
    "assume_specification": EscapeRule("assume_specification", (("assume_specification",),)),
    "external_fn_specification": EscapeRule(
        "external_fn_specification", (("external_fn_specification",),)
    ),
    "external_type_specification": EscapeRule(
        "external_type_specification", (("external_type_specification",),)
    ),
    "exec_allows_no_decreases_clause": EscapeRule(
        "exec_allows_no_decreases_clause", (("exec_allows_no_decreases_clause",),)
    ),
}

_DEFAULT_LIMIT_RULES: Mapping[str, InSourceLimitRule] = {
    "proof timeout": InSourceLimitRule("proof timeout", (("proof_timeout",), ("timeout",))),
    "proof steps": InSourceLimitRule("proof steps", (("proof_steps",), ("steps",))),
    "verifier rlimit": InSourceLimitRule("verifier rlimit", (("verifier", "rlimit"),)),
}

_IGNORED_PUNCTUATION = frozenset({"#", "[", "]", "(", ")", "{", "}", ",", ";", ":", "::"})


def _normal(text: str) -> str:
    return text.casefold()


def _significant(tokens: Sequence[ScannedToken]) -> tuple[ScannedToken, ...]:
    return tuple(token for token in tokens if token.text not in _IGNORED_PUNCTUATION)


def _default_rule(kind: str) -> EscapeRule:
    return _DEFAULT_RULES.get(kind, EscapeRule(kind, ((_normal(kind),),)))


def _parse_escape_list(
    escape_list: EscapeList | Mapping[str, object] | Sequence[EscapeRule | str] | None,
) -> EscapeList | None:
    if escape_list is None:
        return None
    if isinstance(escape_list, EscapeList):
        return escape_list
    if isinstance(escape_list, Mapping):
        version = str(escape_list.get("version", "unknown"))
        raw_rules = escape_list.get("rules", escape_list.get("kinds"))
        if not isinstance(raw_rules, Sequence) or isinstance(raw_rules, (str, bytes)):
            return None
    else:
        version = "unknown"
        raw_rules = escape_list
    rules: list[EscapeRule] = []
    for raw in raw_rules:
        if isinstance(raw, EscapeRule):
            rules.append(raw)
        elif isinstance(raw, str):
            rules.append(_default_rule(raw))
        elif isinstance(raw, Mapping) and isinstance(raw.get("kind"), str):
            kind = str(raw["kind"])
            patterns_value = raw.get("patterns")
            if isinstance(patterns_value, Sequence) and not isinstance(
                patterns_value, (str, bytes)
            ):
                patterns = tuple(
                    tuple(str(token) for token in pattern)
                    for pattern in patterns_value
                    if isinstance(pattern, Sequence) and not isinstance(pattern, (str, bytes))
                )
            else:
                patterns = _default_rule(kind).patterns
            try:
                span_mode = EscapeSpanMode(str(raw.get("span_mode", _default_rule(kind).span_mode)))
            except ValueError:
                return None
            rules.append(
                EscapeRule(kind, patterns, span_mode, bool(raw.get("coverage_only", False)))
            )
        else:
            return None
    return EscapeList(version, tuple(rules))


def _smallest_span(
    file: str, line: int, spans: Sequence[ItemSpan], kind: str, *, require_marker: bool = False
) -> ItemSpan | None:
    candidates = [
        span
        for span in spans
        if span.file == file
        and span.first_line <= line <= span.last_line
        and (not require_marker or kind in span.markers)
    ]
    return min(candidates, key=lambda span: span.last_line - span.first_line, default=None)


def _marked_item_after(
    file: str, line: int, spans: Sequence[ItemSpan], kind: str
) -> ItemSpan | None:
    """Find the item marked by an attribute immediately before its body."""

    candidates = [
        span
        for span in spans
        if span.file == file and kind in span.markers and span.first_line >= line
    ]
    return min(candidates, key=lambda span: (span.first_line - line, span.last_line), default=None)


def _pattern_matches(tokens: Sequence[ScannedToken], start: int, pattern: Sequence[str]) -> bool:
    if start + len(pattern) > len(tokens):
        return False
    return all(
        _normal(tokens[start + offset].text) == _normal(expected)
        for offset, expected in enumerate(pattern)
    )


def scan_escape_hatches(
    token_streams: Mapping[str, Sequence[ScannedToken] | None],
    item_spans: Sequence[ItemSpan],
    escape_list: EscapeList | Mapping[str, object] | Sequence[EscapeRule | str] | None,
) -> EscapeInventory:
    """Scan parser tokens, which by contract exclude comments and literals."""

    parsed_list = _parse_escape_list(escape_list)
    if parsed_list is None:
        return EscapeInventory(
            (),
            {},
            None,
            Markers().add(MarkerKind.ESCAPE_HATCH, "unreadable:escape_hatch_list"),
        )

    markers = Markers()
    occurrences: list[EscapeOccurrence] = []
    seen: set[tuple[object, ...]] = set()

    def append(occurrence: EscapeOccurrence) -> None:
        identity = (
            occurrence.kind,
            occurrence.file,
            occurrence.line,
            occurrence.span_first_line,
            occurrence.span_last_line,
            occurrence.enclosing_unit,
        )
        if identity not in seen:
            seen.add(identity)
            occurrences.append(occurrence)

    for file, raw_tokens in token_streams.items():
        if raw_tokens is None:
            markers = markers.add(MarkerKind.ESCAPE_HATCH, f"unscanned:{file}")
            continue
        tokens = _significant(raw_tokens)
        for rule in parsed_list.rules:
            if rule.coverage_only:
                continue
            marked = [
                span for span in item_spans if span.file == file and rule.kind in span.markers
            ]
            if rule.span_mode is EscapeSpanMode.REGION or (
                rule.span_mode is EscapeSpanMode.ITEM and not rule.patterns
            ):
                for marked_span in marked:
                    append(
                        EscapeOccurrence(
                            rule.kind,
                            file,
                            marked_span.first_line,
                            marked_span.enclosing_unit,
                            marked_span.first_line,
                            marked_span.last_line,
                        )
                    )
            for pattern in rule.patterns:
                for index, token in enumerate(tokens):
                    if not _pattern_matches(tokens, index, pattern):
                        continue
                    matched_span = (
                        _smallest_span(file, token.line, item_spans, rule.kind, require_marker=True)
                        or _marked_item_after(file, token.line, item_spans, rule.kind)
                        or _smallest_span(file, token.line, item_spans, rule.kind)
                        if rule.span_mode is not EscapeSpanMode.NONE
                        else None
                    )
                    append(
                        EscapeOccurrence(
                            rule.kind,
                            file,
                            matched_span.first_line
                            if rule.span_mode is EscapeSpanMode.REGION and matched_span
                            else token.line,
                            matched_span.enclosing_unit if matched_span else token.enclosing_unit,
                            matched_span.first_line if matched_span else None,
                            matched_span.last_line if matched_span else None,
                        )
                    )

    counts = {rule.kind: 0 for rule in parsed_list.rules if not rule.coverage_only}
    for occurrence in occurrences:
        counts[occurrence.kind] = counts.get(occurrence.kind, 0) + 1
    occurrences.sort(key=lambda occurrence: (occurrence.file, occurrence.line, occurrence.kind))
    return EscapeInventory(tuple(occurrences), counts, parsed_list.version, markers)


def _parse_limit_rules(
    kinds: Mapping[str, object] | Sequence[InSourceLimitRule | str] | None,
) -> tuple[str, tuple[InSourceLimitRule, ...]] | None:
    if kinds is None:
        return None
    if isinstance(kinds, Mapping):
        version = str(kinds.get("version", "unknown"))
        raw_kinds = kinds.get("rules", kinds.get("kinds"))
        if not isinstance(raw_kinds, Sequence) or isinstance(raw_kinds, (str, bytes)):
            return None
    else:
        version = "unknown"
        raw_kinds = kinds
    rules: list[InSourceLimitRule] = []
    for raw in raw_kinds:
        if isinstance(raw, InSourceLimitRule):
            rules.append(raw)
        elif isinstance(raw, str):
            rules.append(_DEFAULT_LIMIT_RULES.get(raw, InSourceLimitRule(raw, ((_normal(raw),),))))
        else:
            return None
    return version, tuple(rules)


def scan_in_source_limits(
    token_streams: Mapping[str, Sequence[ScannedToken] | None],
    kinds: Mapping[str, object] | Sequence[InSourceLimitRule | str] | None,
    caps: Mapping[str, int],
) -> InSourceLimitInventory:
    """Record configured in-source integer limits and cap violations."""

    parsed = _parse_limit_rules(kinds)
    if parsed is None:
        return InSourceLimitInventory(
            (), None, Markers().add(MarkerKind.ESCAPE_HATCH, "unreadable:in_source_limit_list")
        )
    version, rules = parsed
    markers = Markers()
    occurrences: list[InSourceLimit] = []
    for file, raw_tokens in token_streams.items():
        if raw_tokens is None:
            markers = markers.add(MarkerKind.ESCAPE_HATCH, f"unscanned:{file}")
            continue
        tokens = _significant(raw_tokens)
        for rule in rules:
            for pattern in rule.patterns:
                for index, token in enumerate(tokens):
                    if not _pattern_matches(tokens, index, pattern):
                        continue
                    value_token = next(
                        (
                            candidate
                            for candidate in tokens[index + len(pattern) :]
                            if candidate.text.replace("_", "").isdigit()
                        ),
                        None,
                    )
                    if value_token is None:
                        markers = markers.add(
                            MarkerKind.ESCAPE_HATCH,
                            f"unreadable-value:{rule.kind}:{file}:{token.line}",
                        )
                        continue
                    value = int(value_token.text.replace("_", ""))
                    cap = caps.get(rule.kind)
                    occurrences.append(
                        InSourceLimit(
                            rule.kind,
                            value,
                            file,
                            token.line,
                            cap is not None and value > cap,
                        )
                    )
                    break
    occurrences.sort(key=lambda occurrence: (occurrence.file, occurrence.line, occurrence.kind))
    return InSourceLimitInventory(tuple(occurrences), version, markers)
